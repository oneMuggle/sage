"""上下文管理 v5 单元测试（M1–M5）。

覆盖：

- **M1** 增量摘要：``build_compaction_prompt`` 的 ``<previous-summary>`` 分支、
  ``compact_messages`` / ``compact_messages_with_prefix`` 的 ``previous_summary``
  透传与自动检测；
- **M2** 扁平化合并防通胀：``extract_previous_summary`` 抽取旧摘要、
  剥离文件操作标签块，prefix 路径改用增量指令；
- **M3** Rapid Refill 防护：``CompactionGuard`` 的冷却期、连续压缩计数、
  滑动窗口过期与 ``reset``；
- **M4** 压缩后健康验证：``post_compaction_validate`` 的空列表 / 首条角色 /
  孤立 tool 消息三项检查，以及压缩结果本身的配对完整性；
- **M5** 文件操作元数据追踪：``extract_file_operations`` 从 tool_calls
  提取读/改路径、``format_file_operations`` 渲染标签块、压缩结果末尾附标签。

``compact_messages`` 的 P1-3 校验（摘要必须比被替换内容小）要求被摘要段
有足够长度，测试统一用 ``_long_messages`` 构造长文本。
"""

from __future__ import annotations

import json
from typing import Any, Dict, List
from unittest.mock import AsyncMock, MagicMock

import pytest

from backend.chat.compaction import (
    COMPACTION_INSTRUCTION_INCREMENTAL_ZH,
    COMPACTION_INSTRUCTION_ZH,
    CONTINUATION_PREFIX,
    CompactionError,
    build_compaction_prompt,
    compact_messages,
    compact_messages_with_prefix,
    extract_previous_summary,
)
from backend.chat.compaction_guard import CompactionGuard
from backend.chat.compaction_support import (
    FileOperations,
    HealthProbe,
    extract_file_operations,
    format_file_operations,
    post_compaction_validate,
)

# ── helpers ─────────────────────────────────────────────────────────────────


def _long_messages(n: int) -> List[Dict[str, Any]]:
    """构造 n 条足够长的 user/assistant 交替消息（供 P1-3 校验通过）。"""
    body = "上下文内容" * 40
    return [
        {"role": "user" if i % 2 == 0 else "assistant", "content": f"{body}-{i}"}
        for i in range(n)
    ]


def _tool_call_msg(
    call_id: str, name: str, arguments: Dict[str, Any]
) -> Dict[str, Any]:
    """构造一条带单个 tool_call 的 assistant 消息。"""
    return {
        "role": "assistant",
        "content": "",
        "tool_calls": [
            {
                "id": call_id,
                "type": "function",
                "function": {
                    "name": name,
                    "arguments": json.dumps(arguments, ensure_ascii=False),
                },
            }
        ],
    }


def _make_llm_client(response_content: str = "摘要内容") -> MagicMock:
    """构造带 ``chat`` 方法的 mock LLM client。"""
    client = MagicMock()
    response = MagicMock()
    response.content = response_content
    client.chat = AsyncMock(return_value=response)
    return client


async def _digest(prompt: str) -> str:
    """``compact_messages`` 用的假 LLM 回调。"""
    return "新摘要"


# ── M1: 增量摘要 ────────────────────────────────────────────────────────────


def test_build_prompt_without_previous_summary_uses_system_prefix():
    prompt = build_compaction_prompt(_long_messages(4))
    assert "<previous-summary>" not in prompt
    assert "摘要:" in prompt


def test_build_prompt_with_previous_summary_embeds_previous():
    prompt = build_compaction_prompt(_long_messages(4), previous_summary="旧摘要正文")
    assert "<previous-summary>" in prompt
    assert "旧摘要正文" in prompt
    assert "增量更新" in prompt


@pytest.mark.asyncio()
async def test_compact_messages_passes_previous_summary_to_llm():
    captured: Dict[str, str] = {}

    async def _llm(prompt: str) -> str:
        captured["prompt"] = prompt
        return "新摘要"

    await compact_messages(
        _long_messages(14), _llm, keep_recent=6, previous_summary="旧摘要"
    )

    assert "<previous-summary>" in captured["prompt"]
    assert "旧摘要" in captured["prompt"]


@pytest.mark.asyncio()
async def test_compact_messages_auto_detects_previous_summary():
    """被摘要前缀里已有续接摘要时自动走增量路径。"""
    captured: Dict[str, str] = {}

    async def _llm(prompt: str) -> str:
        captured["prompt"] = prompt
        return "新摘要"

    messages = _long_messages(14)
    messages[0] = {"role": "assistant", "content": f"{CONTINUATION_PREFIX}\n第一轮摘要"}
    await compact_messages(messages, _llm, keep_recent=6)

    assert "<previous-summary>" in captured["prompt"]
    assert "第一轮摘要" in captured["prompt"]


@pytest.mark.asyncio()
async def test_compact_messages_with_prefix_uses_incremental_instruction():
    client = _make_llm_client("新摘要")
    messages = _long_messages(14)
    messages[0] = {"role": "assistant", "content": f"{CONTINUATION_PREFIX}\n第一轮摘要"}
    await compact_messages_with_prefix(messages, client, keep_recent=6)

    # P1-A 起审计可能追加一次纠错调用；压缩请求本身是首次调用。
    last = client.chat.call_args_list[0][0][0][-1]["content"]
    assert last == COMPACTION_INSTRUCTION_INCREMENTAL_ZH
    assert last != COMPACTION_INSTRUCTION_ZH


@pytest.mark.asyncio()
async def test_compact_messages_with_prefix_uses_plain_instruction_without_summary():
    client = _make_llm_client("新摘要")
    await compact_messages_with_prefix(_long_messages(14), client, keep_recent=6)

    first_call = client.chat.call_args_list[0][0][0]
    assert first_call[-1]["content"] == COMPACTION_INSTRUCTION_ZH


# ── M2: 扁平化摘要合并防通胀 ────────────────────────────────────────────────


def test_extract_previous_summary_returns_body():
    messages = [
        {"role": "user", "content": "问题"},
        {"role": "assistant", "content": f"{CONTINUATION_PREFIX}\n摘要正文"},
    ]
    assert extract_previous_summary(messages) == "摘要正文"


def test_extract_previous_summary_returns_none_without_marker():
    assert extract_previous_summary([{"role": "user", "content": "问题"}]) is None


def test_extract_previous_summary_strips_file_ops_block():
    """文件操作标签块是机器可读元数据，不能当成旧摘要素材嵌套。"""
    messages = [
        {
            "role": "assistant",
            "content": (
                f"{CONTINUATION_PREFIX}\n摘要正文\n\n<read-files>\na.py\n</read-files>"
            ),
        }
    ]
    assert extract_previous_summary(messages) == "摘要正文"


@pytest.mark.asyncio()
async def test_removed_count_semantics_unchanged_by_incremental_path():
    """增量路径不得改变 removed_count —— DB 落盘层用它做前缀定位。"""
    messages = _long_messages(14)
    messages[0] = {"role": "assistant", "content": f"{CONTINUATION_PREFIX}\n第一轮摘要"}

    _, removed_count = await compact_messages(messages, _digest, keep_recent=6)
    assert removed_count == 8
    assert messages[removed_count] is messages[8]


# ── M3: Rapid Refill 防护 ───────────────────────────────────────────────────


def test_guard_skips_within_cooldown():
    guard = CompactionGuard(cooldown_seconds=30.0)
    guard.record(now=1000.0)
    assert guard.should_skip(now=1010.0) is not None
    assert guard.should_skip(now=1040.0) is None


def test_guard_first_compaction_not_skipped():
    guard = CompactionGuard(cooldown_seconds=30.0)
    assert guard.should_skip(now=1000.0) is None


def test_guard_detects_looping_after_threshold():
    guard = CompactionGuard(max_recent_compactions=3, window_seconds=300.0)
    for i in range(3):
        guard.record(now=1000.0 + i)
    assert guard.is_looping(now=1003.0) is False
    guard.record(now=1004.0)
    assert guard.is_looping(now=1005.0) is True


def test_guard_window_expires_old_entries():
    guard = CompactionGuard(max_recent_compactions=2, window_seconds=10.0)
    guard.record(now=1000.0)
    guard.record(now=1001.0)
    assert guard.is_looping(now=1100.0) is False


def test_guard_rapid_refill_reflects_cooldown():
    guard = CompactionGuard(cooldown_seconds=30.0)
    assert guard.rapid_refill(now=1000.0) is False
    guard.record(now=1000.0)
    assert guard.rapid_refill(now=1005.0) is True
    assert guard.rapid_refill(now=1100.0) is False


def test_guard_reset_clears_state():
    guard = CompactionGuard()
    guard.record(now=1000.0)
    guard.reset()
    assert guard.should_skip(now=1001.0) is None
    assert guard.is_looping(now=1002.0) is False


@pytest.mark.asyncio()
async def test_pipeline_skips_llm_layer_within_cooldown():
    """冷却期内跳过 LLM 摘要层，前面的结构层照跑。"""
    from backend.chat.context_pipeline import ContextPipeline

    guard = CompactionGuard(cooldown_seconds=30.0)
    guard.record()

    llm = AsyncMock(return_value="摘要")
    pipeline = ContextPipeline(
        context_window=32_000,
        budget_tokens=1,
        threshold_ratio=0.5,
        compaction_guard=guard,
    )
    await pipeline.prepare_async(
        _long_messages(20), llm, preserve_structure=True
    )
    llm.assert_not_awaited()


# ── M4: 压缩后健康验证 ──────────────────────────────────────────────────────


def test_validate_empty_messages_unhealthy():
    probe = post_compaction_validate([])
    assert probe.healthy is False
    assert "为空" in probe.reason


def test_validate_first_role_must_be_system_or_assistant():
    probe = post_compaction_validate([{"role": "user", "content": "问题"}])
    assert probe.healthy is False
    assert "角色异常" in probe.reason


def test_validate_healthy_system_first():
    probe = post_compaction_validate(
        [
            {"role": "system", "content": "系统"},
            {"role": "assistant", "content": "回答"},
        ]
    )
    assert probe.healthy is True
    assert probe.reason == "ok"


def test_validate_detects_orphan_tool_result():
    probe = post_compaction_validate(
        [
            {"role": "assistant", "content": "摘要"},
            {"role": "tool", "tool_call_id": "call-1", "content": "结果"},
        ]
    )
    assert probe.healthy is False
    assert "孤立" in probe.reason


def test_validate_accepts_paired_tool_result():
    probe = post_compaction_validate(
        [
            _tool_call_msg("call-1", "read_file", {"path": "a.py"}),
            {"role": "tool", "tool_call_id": "call-1", "content": "结果"},
        ]
    )
    assert probe.healthy is True


def test_validate_accepts_pending_tool_call_without_result():
    """assistant 已发起调用、结果未回 —— 正常中间态，不算异常。"""
    probe = post_compaction_validate(
        [_tool_call_msg("call-1", "read_file", {"path": "a.py"})]
    )
    assert probe.healthy is True


@pytest.mark.asyncio()
async def test_compact_result_has_no_orphan_tool_messages():
    """切割点落在工具往返中间时，压缩结果不得出现孤立 tool 消息。"""
    messages: List[Dict[str, Any]] = [
        {"role": "user", "content": "问题一" + "x" * 200},
        _tool_call_msg("call-1", "read_file", {"path": "a.py"}),
        {"role": "tool", "tool_call_id": "call-1", "content": "内容" + "y" * 200},
        {"role": "user", "content": "问题二" + "x" * 200},
        _tool_call_msg("call-2", "read_file", {"path": "b.py"}),
        {"role": "tool", "tool_call_id": "call-2", "content": "内容" + "y" * 200},
        {"role": "user", "content": "问题三" + "x" * 200},
    ]

    new_messages, removed_count = await compact_messages(
        messages, _digest, keep_recent=2
    )

    probe = post_compaction_validate(new_messages)
    assert probe.healthy is True, probe.reason
    # 朴素切点 5 会把 call-2 的 assistant 留在被摘要段、tool 留在保留段，
    # find_balanced_cut 把切点回退到 4 —— removed_count 语义仍是"前缀长度"
    assert removed_count == 4
    assert messages[removed_count] is messages[4]


@pytest.mark.asyncio()
async def test_compact_raises_when_kept_region_has_orphan(monkeypatch):
    """健康验证不通过时整体放弃压缩，绝不返回半成品。"""
    import backend.chat.compaction as compaction_mod

    monkeypatch.setattr(
        compaction_mod,
        "find_balanced_cut",
        lambda messages, min_keep_from: min_keep_from,
    )

    messages: List[Dict[str, Any]] = [
        {"role": "user", "content": "问题一" + "x" * 200},
        _tool_call_msg("call-1", "read_file", {"path": "a.py"}),
        {"role": "tool", "tool_call_id": "call-1", "content": "内容" + "y" * 200},
        {"role": "user", "content": "问题二" + "x" * 200},
        _tool_call_msg("call-2", "read_file", {"path": "b.py"}),
        {"role": "tool", "tool_call_id": "call-2", "content": "内容" + "y" * 200},
        # P1 锚点会保留最近 assistant 调用，因此用"从未发出过的调用 id"
        # 制造真正的孤儿结果，继续验证健康门禁。
        {"role": "tool", "tool_call_id": "call-orphan", "content": "孤儿结果" + "y" * 200},
    ]

    with pytest.raises(CompactionError, match="健康验证失败"):
        await compact_messages(messages, _digest, keep_recent=2)


def test_health_probe_dataclass_defaults():
    probe = HealthProbe(healthy=True)
    assert probe.reason == ""


# ── M5: 文件操作元数据追踪 ──────────────────────────────────────────────────


def test_extract_read_and_modified_files():
    messages = [
        _tool_call_msg("c1", "read_file", {"path": "src/a.py"}),
        _tool_call_msg("c2", "write_file", {"path": "src/b.py"}),
        _tool_call_msg("c3", "edit_file", {"path": "src/c.py"}),
    ]
    ops = extract_file_operations(messages)
    assert ops.read_files == ("src/a.py",)
    assert ops.modified_files == ("src/b.py", "src/c.py")


def test_extract_dedupes_preserving_order():
    messages = [
        _tool_call_msg("c1", "read_file", {"path": "src/a.py"}),
        _tool_call_msg("c2", "read_file", {"path": "src/a.py"}),
        _tool_call_msg("c3", "read_file", {"path": "src/b.py"}),
    ]
    ops = extract_file_operations(messages)
    assert ops.read_files == ("src/a.py", "src/b.py")


def test_extract_handles_apply_patch_patches_list():
    messages = [
        _tool_call_msg(
            "c1",
            "apply_patch",
            {"patches": [{"file_path": "src/x.py"}, {"file_path": "src/y.py"}]},
        )
    ]
    ops = extract_file_operations(messages)
    assert ops.modified_files == ("src/x.py", "src/y.py")


def test_extract_tolerates_broken_arguments():
    """参数不是合法 JSON 时跳过，不能因格式异常抛错。"""
    messages = [
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "c1",
                    "type": "function",
                    "function": {"name": "read_file", "arguments": "{not json"},
                }
            ],
        }
    ]
    ops = extract_file_operations(messages)
    assert ops.read_files == ()
    assert ops.modified_files == ()


def test_extract_ignores_non_file_tools():
    messages = [_tool_call_msg("c1", "web_fetch", {"url": "https://example.com"})]
    ops = extract_file_operations(messages)
    assert ops == FileOperations()


def test_format_file_operations_renders_tags():
    ops = FileOperations(read_files=("src/a.py",), modified_files=("src/b.py",))
    text = format_file_operations(ops)
    assert "<read-files>" in text
    assert "src/a.py" in text
    assert "<modified-files>" in text
    assert "src/b.py" in text


def test_format_file_operations_empty_returns_blank():
    assert format_file_operations(FileOperations()) == ""


def test_format_file_operations_adds_re_read_hint_for_read_files():
    """P0: 读文件清单后提醒模型重读（原文已被摘要，可能过期）。"""
    text = format_file_operations(FileOperations(read_files=("src/a.py",)))
    assert "<read-files>" in text
    assert "src/a.py" in text
    assert "继续编辑前请重新读取核实" in text


def test_format_file_operations_modified_only_has_no_re_read_hint():
    text = format_file_operations(FileOperations(modified_files=("src/b.py",)))
    assert "<modified-files>" in text
    assert "继续编辑前请重新读取核实" not in text


@pytest.mark.asyncio()
async def test_compact_appends_file_ops_tags():
    messages: List[Dict[str, Any]] = [
        _tool_call_msg("c1", "read_file", {"path": "src/a.py"}),
        _tool_call_msg("c2", "write_file", {"path": "src/b.py"}),
        {"role": "tool", "tool_call_id": "c1", "content": "内容" + "z" * 300},
        {"role": "tool", "tool_call_id": "c2", "content": "内容" + "z" * 300},
    ] + _long_messages(10)

    new_messages, _ = await compact_messages(messages, _digest, keep_recent=4)
    content = new_messages[0]["content"]
    assert "<read-files>" in content
    assert "src/a.py" in content
    assert "<modified-files>" in content
    assert "src/b.py" in content


# ── 边界：压缩参数校验保持不变 ──────────────────────────────────────────────


@pytest.mark.asyncio()
async def test_compact_still_rejects_when_nothing_to_compact():
    with pytest.raises(CompactionError, match="nothing to compact"):
        await compact_messages(_long_messages(3), _digest, keep_recent=6)


@pytest.mark.asyncio()
async def test_compact_still_rejects_empty_digest():
    async def _llm(prompt: str) -> str:
        return "   "

    with pytest.raises(CompactionError, match="空摘要"):
        await compact_messages(_long_messages(14), _llm, keep_recent=6)


@pytest.mark.asyncio()
async def test_compact_still_rejects_oversized_summary():
    async def _llm(prompt: str) -> str:
        return "很长" * 5000

    with pytest.raises(CompactionError, match="不比被替换内容小"):
        await compact_messages(_long_messages(14), _llm, keep_recent=6)
