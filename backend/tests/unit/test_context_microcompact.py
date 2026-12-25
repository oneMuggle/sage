"""上下文微压缩单元测试 — backend/core/legacy/context_microcompact.py

覆盖:
- 白名单命中 / 未命中（非 tool 角色、白名单外工具、已清空条目均不动）
- 保留区：最近 KEEP_RECENT_TOOL_GROUPS 组工具结果原样保留
- 省量下限：预计节省 < MIN_TOKEN_SAVINGS 时不动手，两个返回值相等
- 结构不变量：条数 / 顺序 / role / tool_call_id 不变，assistant(tool_calls)
  ↔ tool 配对完整
- 阈值边界：恰好等于下限时动手
"""

from __future__ import annotations

from typing import Any, Dict, List

import pytest

from backend.core.legacy.context_microcompact import (
    CLEARED_SENTINEL,
    KEEP_RECENT_TOOL_GROUPS,
    MICROCOMPACTABLE_TOOLS,
    estimate_savings,
    micro_compact,
)

pytestmark = pytest.mark.unit

# 单条内容足够大，让任何一条都能远超 MIN_TOKEN_SAVINGS
_BULK = "文" * 2000


def _tool_msg(name: str, content: str, call_id: str) -> Dict[str, Any]:
    return {"role": "tool", "name": name, "content": content, "tool_call_id": call_id}


def _many_old_results(count: int) -> List[Dict[str, Any]]:
    """造 count 条白名单工具结果，供调用方自行追加"近期"条目验证保留区。"""
    return [_tool_msg("read_file", _BULK, f"call_{i}") for i in range(count)]


# ---- 白名单 ------------------------------------------------------------------


def test_clears_whitelisted_old_tool_result():
    messages = _many_old_results(6) + [_tool_msg("read_file", _BULK, "recent")]
    micro_compact(messages)
    assert messages[0]["content"] == CLEARED_SENTINEL


@pytest.mark.parametrize("name", sorted(MICROCOMPACTABLE_TOOLS))
def test_every_whitelisted_tool_is_compactable(name):
    messages = _many_old_results(6) + [_tool_msg(name, _BULK, "recent")]
    micro_compact(messages)
    assert messages[0]["content"] == CLEARED_SENTINEL


def test_non_whitelisted_tool_is_untouched():
    """白名单外的工具结果即使很早、很大也不清空。"""
    early = [_tool_msg("office_read", _BULK, f"office_{i}") for i in range(4)]
    messages = early + _many_old_results(6) + [_tool_msg("read_file", _BULK, "recent")]
    micro_compact(messages)
    assert all(msg["content"] == _BULK for msg in early)
    assert messages[4]["content"] == CLEARED_SENTINEL, "白名单内的旧结果仍应被清空"


def test_non_tool_roles_are_untouched():
    messages = [{"role": "user", "content": _BULK} for _ in range(7)]
    before, after = micro_compact(messages)
    assert all(msg["content"] == _BULK for msg in messages)
    assert before == after


def test_already_cleared_entry_is_not_reprocessed():
    """已清空的条目不再计入候选——窗口被填满后再压缩不得再改动任何条目。"""
    messages = _many_old_results(KEEP_RECENT_TOOL_GROUPS * 2)
    micro_compact(messages)
    snapshot = [dict(msg) for msg in messages]

    micro_compact(messages)
    assert messages == snapshot, "重复压缩不得再改动任何条目"
    assert all(msg["content"] == CLEARED_SENTINEL for msg in messages[:KEEP_RECENT_TOOL_GROUPS])


def test_missing_name_field_is_treated_as_not_whitelisted():
    """既无 name 又反查不到 tool_call_id 的 tool 消息保守跳过。"""
    messages = [{"role": "tool", "content": _BULK, "tool_call_id": f"c{i}"} for i in range(6)]
    messages.append(_tool_msg("read_file", _BULK, "recent"))
    micro_compact(messages)
    assert messages[0]["content"] == _BULK


def test_name_is_resolved_from_paired_assistant_tool_calls():
    """run_loop 写入的 tool 消息不带 name，靠 id 从 assistant.tool_calls 反查。"""

    def _pair(call_id: str, tool_name: str) -> List[Dict[str, Any]]:
        return [
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {"id": call_id, "type": "function", "function": {"name": tool_name}}
                ],
            },
            {"role": "tool", "tool_call_id": call_id, "content": _BULK},
        ]

    messages: List[Dict[str, Any]] = []
    for i in range(6):
        messages.extend(_pair(f"call_{i}", "read_file"))
    messages.extend(_pair("recent", "read_file"))

    micro_compact(messages)
    assert messages[1]["content"] == CLEARED_SENTINEL, "早期配对结果应被清空"
    assert messages[-1]["content"] == _BULK, "最近一条原样保留"


# ---- 保留区 ------------------------------------------------------------------


def test_keeps_recent_tool_results_intact():
    messages = _many_old_results(KEEP_RECENT_TOOL_GROUPS + 4)
    messages.append(_tool_msg("read_file", _BULK, "recent"))
    micro_compact(messages)

    split = len(messages) - KEEP_RECENT_TOOL_GROUPS
    assert all(msg["content"] == _BULK for msg in messages[split:]), "最近 N 条必须原样保留"
    assert all(
        msg["content"] == CLEARED_SENTINEL for msg in messages[:split]
    ), "更早的必须已清空"


def test_fewer_than_keep_recent_leaves_everything_untouched():
    messages = _many_old_results(KEEP_RECENT_TOOL_GROUPS)
    before, after = micro_compact(messages)
    assert all(msg["content"] == _BULK for msg in messages)
    assert before == after


# ---- P1-2 组语义 ------------------------------------------------------------


def _parallel_group(
    call_ids: List[str], tool_name: str = "read_file"
) -> List[Dict[str, Any]]:
    """构造一个「一次 assistant 发起多个并行工具调用」的组。

    组内结构：1 条 assistant(tool_calls=[N 个]) + N 条 tool 结果。
    组内所有 tool 结果属于同一轮，必须同生共死。
    """
    assistant: Dict[str, Any] = {
        "role": "assistant",
        "content": "",
        "tool_calls": [
            {"id": cid, "type": "function", "function": {"name": tool_name}}
            for cid in call_ids
        ],
    }
    results = [
        {"role": "tool", "tool_call_id": cid, "content": _BULK} for cid in call_ids
    ]
    return [assistant] + results


def test_parallel_tool_results_in_one_block_are_protected_together():
    """一个 assistant 块里的多个并行工具结果算**一组**，整组保留或整组清除。

    这是 P1-2 的核心语义：按条保留会把同一轮并行调用劈成两半——
    一半被清一半留着，模型看到的是"半截工具输出"，比全清或全留都糟。
    """
    groups = [_parallel_group([f"g{i}_a", f"g{i}_b"]) for i in range(6)]
    messages: List[Dict[str, Any]] = [msg for group in groups for msg in group]

    micro_compact(messages)

    # 最老的一组（g0）两条都应被清空
    assert messages[1]["content"] == CLEARED_SENTINEL
    assert messages[2]["content"] == CLEARED_SENTINEL
    # 其余 5 组（KEEP_RECENT_TOOL_GROUPS 组）全部原样保留
    kept = [m for m in messages[3:] if m["role"] == "tool"]
    assert kept, "保护区内应有工具结果"
    assert all(msg["content"] == _BULK for msg in kept)


def test_parallel_group_is_never_split():
    """任何一组内部不允许出现"部分清空、部分保留"的割裂状态。"""
    groups = [_parallel_group([f"g{i}_a", f"g{i}_b"]) for i in range(8)]
    messages: List[Dict[str, Any]] = [msg for group in groups for msg in group]

    micro_compact(messages)

    for index, _group in enumerate(groups):
        results = messages[index * 3 + 1 : index * 3 + 3]
        states = {msg["content"] for msg in results}
        assert len(states) == 1, f"第 {index} 组被割裂：{states}"


def test_single_group_with_many_parallel_calls_is_fully_protected():
    """只有一组时（组数 < KEEP_RECENT_TOOL_GROUPS），整组都保留。"""
    messages = _parallel_group(["a", "b", "c", "d"])

    micro_compact(messages)

    assert all(msg["content"] == _BULK for msg in messages[1:])


def test_orphan_tool_messages_fall_back_to_single_item_groups():
    """没有 assistant 前驱的孤立 tool 消息每条自成一组（退化保护）。"""
    messages: List[Dict[str, Any]] = [
        _tool_msg("read_file", _BULK, f"orphan_{i}")
        for i in range(KEEP_RECENT_TOOL_GROUPS + 3)
    ]

    micro_compact(messages)

    # 最早的 3 条（各自成一组，落在保留区之外）被清空
    assert all(msg["content"] == CLEARED_SENTINEL for msg in messages[:3])
    # 最近 KEEP_RECENT_TOOL_GROUPS 条保留
    assert all(msg["content"] == _BULK for msg in messages[3:])


# ---- 省量下限 ----------------------------------------------------------------


def test_small_savings_below_floor_leaves_history_untouched():
    """整体省量都不到 MIN_TOKEN_SAVINGS 时不动手。"""
    messages = [_tool_msg("read_file", "短", f"c{i}") for i in range(6)]
    before, after = micro_compact(messages)
    assert all(msg["content"] == "短" for msg in messages)
    assert before == after
    assert estimate_savings(messages) == 0


def test_zero_threshold_forces_action():
    messages = _many_old_results(6) + [_tool_msg("read_file", _BULK, "recent")]
    before, after = micro_compact(messages, min_token_savings=0)
    assert messages[0]["content"] == CLEARED_SENTINEL
    assert after < before


def test_exact_threshold_is_applied():
    """恰好等于下限：采用 >= 语义，动手。"""
    messages = _many_old_results(6) + [_tool_msg("read_file", _BULK, "recent")]
    exact = estimate_savings(messages)
    before, after = micro_compact(messages, min_token_savings=exact)
    assert after < before


def test_empty_messages_is_noop():
    assert micro_compact([]) == (0, 0)


# ---- 结构不变量 --------------------------------------------------------------


def test_structure_invariants_hold_after_compaction():
    """条数 / 顺序 / role / tool_call_id 全部不变，tool 配对不断。"""
    messages: List[Dict[str, Any]] = [
        {"role": "user", "content": "帮我看看这个文件"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": "call_0", "type": "function", "function": {"name": "read_file"}},
                {"id": "call_1", "type": "function", "function": {"name": "read_file"}},
            ],
        },
        _tool_msg("read_file", _BULK, "call_0"),
        _tool_msg("read_file", _BULK, "call_1"),
        {"role": "assistant", "content": "文件内容如上"},
        _tool_msg("read_file", _BULK, "call_2"),
    ]
    before_ids = [msg.get("tool_call_id") for msg in messages]
    before_roles = [msg["role"] for msg in messages]

    micro_compact(messages)

    assert len(messages) == 6
    assert [msg["role"] for msg in messages] == before_roles
    assert [msg.get("tool_call_id") for msg in messages] == before_ids
    assert [call["id"] for call in messages[1]["tool_calls"]] == ["call_0", "call_1"]


def test_estimate_savings_does_not_mutate():
    messages = _many_old_results(6) + [_tool_msg("read_file", _BULK, "recent")]
    snapshot = [dict(msg) for msg in messages]
    estimate_savings(messages)
    assert messages == snapshot


# ---- P2: stale-read 淘汰（Trident supersede） --------------------------------


def _assistant_call(call_id: str, name: str, arguments: str = "{}") -> Dict[str, Any]:
    return {
        "role": "assistant",
        "content": "",
        "tool_calls": [
            {
                "id": call_id,
                "type": "function",
                "function": {"name": name, "arguments": arguments},
            }
        ],
    }


def _tool_result(call_id: str, content: Any) -> Dict[str, Any]:
    return {"role": "tool", "tool_call_id": call_id, "content": content}


def test_stale_read_result_superseded_by_later_write():
    """read → write → read：第一次读取结果已过期，即使位于最近组也要淘汰。"""
    from backend.core.legacy.context_microcompact import SUPERSEDED_SENTINEL

    msgs: List[Dict[str, Any]] = [
        {"role": "user", "content": "改文件"},
        _assistant_call("r1", "read_file", '{"path": "a.py"}'),
        _tool_result("r1", "旧内容" + "x" * 400),
        _assistant_call("w1", "edit_file", '{"path": "a.py"}'),
        _tool_result("w1", "done"),
        _assistant_call("r2", "read_file", '{"path": "a.py"}'),
        _tool_result("r2", "新内容" + "y" * 400),
    ]

    micro_compact(msgs)
    assert msgs[2]["content"] == SUPERSEDED_SENTINEL
    assert "新内容" in msgs[6]["content"]


def test_read_result_kept_when_file_not_rewritten():
    msgs: List[Dict[str, Any]] = [
        {"role": "user", "content": "看文件"},
        _assistant_call("r1", "read_file", '{"path": "a.py"}'),
        _tool_result("r1", "内容" + "x" * 400),
    ]

    micro_compact(msgs)
    assert "内容" in msgs[2]["content"]


def test_stale_read_protects_media_and_errors():
    media = [{"type": "image", "source": {"data": "..."}}]
    msgs: List[Dict[str, Any]] = [
        {"role": "user", "content": "媒体"},
        _assistant_call("r1", "read_file", '{"path": "a.png"}'),
        {"role": "tool", "tool_call_id": "r1", "content": media},
        _assistant_call("w1", "edit_file", '{"path": "a.png"}'),
        _tool_result("w1", "done"),
    ]

    micro_compact(msgs)
    assert msgs[2]["content"] is media  # 媒体块原样保留


# ---- P2: 重复工具结果去重（显式开关，默认关闭） -----------------------------


def _duplicate_case():
    return [
        {"role": "user", "content": "查两次"},
        _assistant_call("r1", "read_file", '{"path": "a.py"}'),
        _tool_result("r1", "同内容" + "x" * 400),
        _assistant_call("r2", "read_file", '{"path": "a.py"}'),
        _tool_result("r2", "同内容" + "x" * 400),
    ]


def test_duplicate_dedupe_off_by_default(monkeypatch):
    monkeypatch.delenv("SAGE_MICROCOMPACT_DEDUPE", raising=False)
    msgs = _duplicate_case()
    micro_compact(msgs)
    assert "同内容" in msgs[2]["content"]  # 默认不折叠（最近组保护）


def test_duplicate_dedupe_enabled_folds_oldest(monkeypatch):
    monkeypatch.delenv("SAGE_MICROCOMPACT_DEDUPE", raising=False)
    from backend.core.legacy.context_microcompact import DEDUPED_SENTINEL

    msgs = _duplicate_case()
    micro_compact(msgs, dedupe_duplicates=True)
    assert msgs[2]["content"] == DEDUPED_SENTINEL
    assert "同内容" in msgs[4]["content"]


def test_duplicate_dedupe_env_enables(monkeypatch):
    monkeypatch.setenv("SAGE_MICROCOMPACT_DEDUPE", "1")
    from backend.core.legacy.context_microcompact import DEDUPED_SENTINEL

    msgs = _duplicate_case()
    micro_compact(msgs)
    assert msgs[2]["content"] == DEDUPED_SENTINEL


def test_duplicate_dedupe_protects_media_and_errors():
    media = [{"type": "image", "source": {"data": "..."}}]
    msgs: List[Dict[str, Any]] = [
        {"role": "user", "content": "媒体"},
        _assistant_call("r1", "read_file", '{"path": "a.png"}'),
        {"role": "tool", "tool_call_id": "r1", "content": media},
        _assistant_call("r2", "read_file", '{"path": "a.png"}'),
        {"role": "tool", "tool_call_id": "r2", "content": media},
    ]
    micro_compact(msgs, dedupe_duplicates=True)
    assert msgs[2]["content"] is media
    assert msgs[4]["content"] is media
<<<<<<< HEAD
=======


# ---- M4 (2026-12-25): 清空前 spill ----


def test_generic_clear_with_session_spills_and_links_locator(monkeypatch, tmp_path):
    """给 session_id 时：清空前原文落 SpillStore，哨兵带 spill:// 指针可读回。"""
    from backend.chat.spill import SpillStore
    from backend.core.legacy.context_microcompact import CLEARED_SENTINEL_PREFIX

    monkeypatch.setenv("SAGE_USER_DATA_DIR", str(tmp_path))
    messages = _many_old_results(6) + [_tool_msg("read_file", _BULK, "recent")]
    micro_compact(messages, session_id="sess-spill-1")

    content = messages[0]["content"]
    assert content.startswith(CLEARED_SENTINEL_PREFIX)
    assert "spill://" in content
    assert "read_spill" in content
    locator = content.split("spill://", 1)[1].split("（", 1)[0]
    page = SpillStore().load("spill://" + locator)
    assert page.content.startswith("文文文")
    assert len(page.content) == len(_BULK)


def test_spilled_sentinel_is_not_reprocessed(monkeypatch, tmp_path):
    """带指针哨兵按前缀判定已清空 —— 二次压缩不重复清/不重复 spill。"""
    monkeypatch.setenv("SAGE_USER_DATA_DIR", str(tmp_path))
    messages = _many_old_results(KEEP_RECENT_TOOL_GROUPS * 2)
    micro_compact(messages, session_id="sess-spill-2")
    snapshot = [dict(msg) for msg in messages]

    micro_compact(messages, session_id="sess-spill-2")
    assert messages == snapshot


def test_without_session_still_writes_bare_sentinel():
    """无 session_id（默认）→ 与历史行为逐字节一致：裸 CLEARED_SENTINEL。"""
    messages = _many_old_results(6) + [_tool_msg("read_file", _BULK, "recent")]
    micro_compact(messages)
    assert messages[0]["content"] == CLEARED_SENTINEL
>>>>>>> origin/main
