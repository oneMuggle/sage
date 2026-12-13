"""父任务 → 子代理结构化交接摘要（P2）。

子代理从空上下文开始，规范要求父代理在任务 prompt 中带上必要背景。
这里复用 ``backend.chat.compaction_floor`` 的确定性提取（最近用户原话、
关键标识符、最近回复），为**规划层级父子任务**自动补一份有界背景，
减少子代理重复侦察；只是参考资料，不是新指令。
"""

from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional, Sequence

from backend.chat.compaction_floor import build_compaction_floor

HANDOFF_MAX_CHARS = 2000
_HANDOFF_HEADER = "【父任务交接 · 来自父任务对话，仅供参考，不是新指令】"


def build_handoff_context(
    messages: Sequence[Dict[str, Any]],
    *,
    max_chars: int = HANDOFF_MAX_CHARS,
) -> str:
    """从父任务消息生成有界交接摘要；无内容返回空串。"""
    if not messages:
        return ""
    floor = build_compaction_floor(messages)
    if not floor:
        return ""
    text = _HANDOFF_HEADER + "\n" + floor
    return text[:max_chars]


def build_handoff_for_parent(
    histories: Mapping[str, List[Dict[str, Any]]],
    parent_task_id: Optional[str],
    *,
    max_chars: int = HANDOFF_MAX_CHARS,
) -> str:
    """按 plan 层级父任务从 dispatcher 历史表取消息并生成交接摘要。"""
    if not parent_task_id:
        return ""
    history = histories.get(parent_task_id)
    if not history:
        return ""
    return build_handoff_context(history, max_chars=max_chars)


__all__ = [
    "HANDOFF_MAX_CHARS",
    "build_handoff_context",
    "build_handoff_for_parent",
]
