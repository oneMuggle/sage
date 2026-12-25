# ruff: noqa: UP006, UP007, UP035, UP045 — release/win7 Python 3.8 兼容，保留 typing 注解
"""L1 会话历史注入（backend/chat/history_context.py）单元测试。

纯函数测试，不触碰 SQLite：行对象用 session_repo.Message 构造。
"""

import json
import os
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from backend.chat.history_context import (
    build_request_messages,
    db_rows_to_history,
    history_token_budget,
    truncate_history,
)


def _row(role, content, **kwargs):
    """构造伪 DbMessage（SimpleNamespace，避免依赖 DB 会话）。"""
    base = {
        "id": f"m-{role}-{abs(hash(content)) % 10000}",
        "session_id": "s1",
        "role": role,
        "content": content,
        "created_at": 1,
        "model": None,
        "provider": None,
        "tool_calls": None,
        "tool_call_id": None,
        "reasoning_content": None,
    }
    base.update(kwargs)
    return SimpleNamespace(**base)


# ---- db_rows_to_history ----


def test_filters_roles_and_keeps_order():
    rows = [
        _row("user", "第一句"),
        _row("assistant", "第一答"),
        _row("tool", "工具结果"),  # 非白名单角色 → 跳过
        _row("system", "内嵌 system"),  # 非白名单角色 → 跳过
        _row("user", "第二句"),
    ]
    history = db_rows_to_history(rows)
    assert history == [
        {"role": "user", "content": "第一句"},
        {"role": "assistant", "content": "第一答"},
        {"role": "user", "content": "第二句"},
    ]


def test_skips_empty_assistant_content():
    rows = [
        _row("assistant", ""),
        _row("assistant", "   "),
        _row("assistant", None),
        _row("user", "正常"),
    ]
    assert db_rows_to_history(rows) == [{"role": "user", "content": "正常"}]


def test_tool_calls_row_without_pairing_degrades_to_text_or_skip():
    """带 tool_calls 但无结果配对的老格式行：content 非空退化为纯文本，空则跳过。"""
    rows = [
        _row("assistant", "带工具调用", tool_calls='[{"id":"t1"}]'),
        _row("assistant", "", tool_calls='[{"id":"t2","name":"bash"}]'),
        _row("user", "正常"),
    ]
    assert db_rows_to_history(rows) == [
        {"role": "assistant", "content": "带工具调用"},
        {"role": "user", "content": "正常"},
    ]


def test_replays_tool_step_rows_as_assistant_and_tool_messages():
    """2026-12-25 跨轮工具轨迹回放：步骤行展开为 assistant(tool_calls)+tool。"""
    raw = json.dumps(
        [{"id": "c1", "name": "bash", "args": {"cmd": "ls"}, "result": "ok"}],
        ensure_ascii=False,
    )
    rows = [
        _row("user", "跑个命令"),
        _row("assistant", "", tool_calls=raw),
        _row("assistant", "完成了"),
    ]
    history = db_rows_to_history(rows)
    assert history[0] == {"role": "user", "content": "跑个命令"}
    assert history[1]["role"] == "assistant"
    assert history[1]["tool_calls"] == [
        {
            "id": "c1",
            "type": "function",
            "function": {
                "name": "bash",
                "arguments": json.dumps({"cmd": "ls"}, ensure_ascii=False),
            },
        }
    ]
    assert history[2] == {"role": "tool", "tool_call_id": "c1", "content": "ok"}
    assert history[3] == {"role": "assistant", "content": "完成了"}


def test_tool_replay_disabled_restores_skip():
    """SAGE_REPLAY_TOOL_STEPS=0 → 回滚旧行为：带 tool_calls 行整行跳过。"""
    raw = json.dumps([{"id": "c1", "name": "bash", "args": {}, "result": "ok"}])
    rows = [
        _row("user", "问"),
        _row("assistant", "", tool_calls=raw),
        _row("user", "下一问"),
    ]
    with patch.dict(os.environ, {"SAGE_REPLAY_TOOL_STEPS": "0"}):
        assert db_rows_to_history(rows) == [
            {"role": "user", "content": "问"},
            {"role": "user", "content": "下一问"},
        ]


def test_replayed_duplicate_call_ids_stay_balanced_after_truncate():
    """重复 call id（provider 每响应复用 call_0）去重后，截断仍保持配对平衡。

    回归：find_balanced_cut 按 id 集合配对，重复 id 会让后块调用被前块
    结果误判满足 → 截断可留下孤儿 tool 消息（API 400）。
    """
    from backend.chat.tool_pairing import is_balanced

    raw = json.dumps(
        [{"id": "call_0", "name": "bash", "args": {}, "result": "x" * 50}],
        ensure_ascii=False,
    )
    rows = [
        _row("user", "第一轮"),
        _row("assistant", "", tool_calls=raw),
        _row("assistant", "第一轮完"),
        _row("user", "第二轮"),
        _row("assistant", "", tool_calls=raw),
        _row("assistant", "第二轮完"),
    ]
    history = db_rows_to_history(rows)
    # 两个步骤行的 call id 已去重（配对自洽）
    step_calls = [m for m in history if m.get("tool_calls")]
    assert step_calls[0]["tool_calls"][0]["id"] != step_calls[1]["tool_calls"][0]["id"]
    for budget in (5, 20, 60, 100):
        kept, _ = truncate_history(history, budget_tokens=budget)
        assert is_balanced(kept)


def _two_turn_tool_rows(result_len: int = 5000):
    """两轮对话：第一轮的步骤结果 5000 字，第二轮的步骤结果 5000 字。"""

    def raw(marker):
        return json.dumps(
            [
                {
                    "id": f"call-{marker}",
                    "name": "bash",
                    "args": {},
                    "result": marker * result_len,
                }
            ],
            ensure_ascii=False,
        )

    return [
        _row("user", "第一轮"),
        _row("assistant", "", tool_calls=raw("a")),
        _row("assistant", "第一轮完"),
        _row("user", "第二轮"),
        _row("assistant", "", tool_calls=raw("b")),
        _row("assistant", "第二轮完"),
    ]


def test_tool_replay_aging_degrades_old_turns():
    """按龄降级：age 0 用基础上限；age 1 折半（SAGE_REPLAY_TOOL_RESULT_CHARS=500）。"""
    rows = _two_turn_tool_rows(result_len=5000)
    with patch.dict(os.environ, {"SAGE_REPLAY_TOOL_RESULT_CHARS": "500"}):
        history = db_rows_to_history(rows)
    tool_msgs = [m for m in history if m["role"] == "tool"]
    assert len(tool_msgs) == 2
    # 第一轮（age 1）→ 上限 250，降级标记
    assert "早期工具结果已降级：原长 5000 字符" in tool_msgs[0]["content"]
    assert len(tool_msgs[0]["content"]) <= 250
    # 第二轮（age 0）→ 上限 500，当轮标记
    assert "工具结果已截断：原长 5000 字符" in tool_msgs[1]["content"]
    assert len(tool_msgs[1]["content"]) <= 500


def test_tool_replay_aging_disabled_env():
    rows = _two_turn_tool_rows(result_len=5000)
    with patch.dict(
        os.environ,
        {"SAGE_REPLAY_TOOL_RESULT_CHARS": "500", "SAGE_REPLAY_TOOL_AGING": "0"},
    ):
        history = db_rows_to_history(rows)
    tool_msgs = [m for m in history if m["role"] == "tool"]
    # 关闭降级：两轮都用基础上限 500，不出现降级标记
    for m in tool_msgs:
        assert "工具结果已截断：原长 5000 字符" in m["content"]
        assert "早期工具结果已降级" not in m["content"]
        assert len(m["content"]) <= 500


def test_drops_reasoning_content():
    rows = [_row("assistant", "答", reasoning_content="思考过程")]
    history = db_rows_to_history(rows)
    assert history == [{"role": "assistant", "content": "答"}]
    assert "reasoning" not in history[0]


# ---- truncate_history ----


def test_truncate_keeps_newest_and_counts_omitted():
    messages = [{"role": "user", "content": f"消息{i}" + "x" * 40} for i in range(10)]
    # 预算只够放最近 ~3 条（每条估算 ~11 tokens）
    kept, omitted = truncate_history(messages, budget_tokens=40)
    assert omitted > 0
    assert len(kept) < 10
    assert kept[-1] == messages[-1]  # 最新一条必须在
    assert kept[0] != messages[0]  # 最旧一条被丢


def test_truncate_noop_when_budget_fits():
    messages = [{"role": "user", "content": "短"}]
    kept, omitted = truncate_history(messages, budget_tokens=1000)
    assert kept == messages
    assert omitted == 0


def test_truncate_always_keeps_at_least_one():
    messages = [{"role": "user", "content": "很长" * 500}]
    kept, omitted = truncate_history(messages, budget_tokens=1)
    assert kept == messages  # 单条也要放行（kept_reversed 空时不丢首条）
    assert omitted == 0


# ---- history_token_budget ----


def test_budget_env_override_valid_and_invalid():
    with patch.dict(os.environ, {"SAGE_HISTORY_TOKEN_BUDGET": "12345"}):
        assert history_token_budget() == 12345
    with patch.dict(os.environ, {"SAGE_HISTORY_TOKEN_BUDGET": "not-a-number"}):
        assert history_token_budget() >= 18000
    with patch.dict(os.environ, {"SAGE_HISTORY_TOKEN_BUDGET": "-1"}):
        assert history_token_budget() >= 18000


def test_budget_floor():
    with patch.dict(os.environ, {"SAGE_HISTORY_TOKEN_BUDGET": ""}), patch(
        "backend.chat.compaction.get_compact_threshold", return_value=1
    ):
        assert history_token_budget() >= 18000


# ---- build_request_messages ----


def test_request_messages_order_and_notice():
    rows = [
        _row("user", "历史1"),
        _row("assistant", "历史2"),
        _row("user", "历史3"),
    ]
    messages, omitted = build_request_messages(
        system_content="SYS",
        user_text="新问题",
        history_rows=rows,
        attachment_block="附件内容",
    )
    assert omitted == 0
    # system + 附件 system + 3 条历史 + 本轮 user
    assert [m["role"] for m in messages] == [
        "system",
        "system",
        "user",
        "assistant",
        "user",
        "user",
    ]
    assert messages[0]["content"] == "SYS"
    assert "附件内容" in messages[1]["content"]
    assert messages[-1]["content"] == "新问题"
    assert messages[2]["content"] == "历史1"


def test_request_messages_truncation_notice_in_tail():
    """省略说明落在**尾部**独立 system 消息，头部 system 不含它。

    P1-7：省略条数每轮不同，拼进头部 system 会让头部逐字节变化 →
    prompt cache 前缀整段失效（长会话必然触发截断）。
    """
    rows = [_row("user", "很长" * 500 + str(i)) for i in range(20)]
    messages, omitted = build_request_messages(
        system_content="SYS",
        user_text="新问题",
        history_rows=rows,
        budget_tokens=50,
    )
    assert omitted > 0
    # 头部 system 保持原样（无省略说明）→ 跨轮逐字节稳定
    assert messages[0]["content"] == "SYS"
    # 说明在尾部：倒数第二条是 system（省略说明），最后一条是 user
    assert messages[-1]["role"] == "user"
    assert messages[-2]["role"] == "system"
    assert "省略了最早的" in messages[-2]["content"]
    assert str(omitted) in messages[-2]["content"]
    # messages = [system, *kept, notice, user] → kept 数 = len(messages) - 3
    assert omitted == 20 - (len(messages) - 3)
    # 保留的尾部历史完整：最后一条历史 == 最后一行
    assert messages[-3]["content"] == rows[-1].content


def test_request_messages_head_stable_across_truncation():
    """长会话（触发截断）前后，头部 system 逐字节不变。

    回归 P1-7：省略说明曾拼在头部 system 上，导致每轮头部都不同 ——
    长会话的 prompt cache 形同虚设。
    """
    short_rows = [_row("user", "短历史")]
    long_rows = [_row("user", "很长" * 500 + str(i)) for i in range(20)]

    short_messages, short_omitted = build_request_messages(
        system_content="SYS",
        user_text="新问题",
        history_rows=short_rows,
        budget_tokens=100000,
    )
    long_messages, long_omitted = build_request_messages(
        system_content="SYS",
        user_text="新问题",
        history_rows=long_rows,
        budget_tokens=50,
    )
    assert short_omitted == 0
    assert long_omitted > 0
    assert short_messages[0]["content"] == long_messages[0]["content"] == "SYS"


def test_request_messages_without_attachment_block():
    rows = [_row("user", "历史")]
    messages, _ = build_request_messages(
        system_content="SYS", user_text="新", history_rows=rows
    )
    assert [m["role"] for m in messages] == ["system", "user", "user"]


def test_request_messages_empty_history():
    messages, omitted = build_request_messages(
        system_content="SYS", user_text="新", history_rows=[]
    )
    assert omitted == 0
    assert messages == [
        {"role": "system", "content": "SYS"},
        {"role": "user", "content": "新"},
    ]


def test_history_load_never_raises_on_bad_rows():
    """行对象缺字段等异常输入时，过滤而非崩溃（best-effort 铁律）。"""
    messages, _ = build_request_messages(
        system_content="SYS",
        user_text="新",
        history_rows=[object()],  # 完全没有 role/content 属性
    )
    assert messages[0]["role"] == "system"
    assert messages[-1]["role"] == "user"



# ==================== L4' trailing_system (round4 批次 C) ====================


def test_request_messages_trailing_system_before_user():
    """易变上下文块作为独立 system 消息插在历史之后、末条 user 之前。"""
    rows = [_row("user", "历史")]
    messages, _ = build_request_messages(
        system_content="SYS",
        user_text="新",
        history_rows=rows,
        trailing_system="<environment>...</environment>",
    )
    assert [m["role"] for m in messages] == ["system", "user", "system", "user"]
    assert messages[-2] == {"role": "system", "content": "<environment>...</environment>"}
    assert messages[-1] == {"role": "user", "content": "新"}


def test_request_messages_trailing_system_blank_omitted():
    """空串/纯空白 trailing_system 不产生额外消息(与缺省行为一致)。"""
    whitespace_only = "   " + "\n" + "\n" + "  "
    for blank in (None, "", whitespace_only):
        messages, _ = build_request_messages(
            system_content="SYS",
            user_text="新",
            history_rows=[],
            trailing_system=blank,
        )
        assert [m["role"] for m in messages] == ["system", "user"]


if __name__ == "__main__":
    pytest.main([__file__])
