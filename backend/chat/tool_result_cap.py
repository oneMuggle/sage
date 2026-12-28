"""工具结果字符帽 + Spill 持久化（v7 P0-2 模块 + P0 生产接线）。

v7 引入本模块但未接入 run_loop；P0 在 agent 的 cap 闭包中接线，并修复
spill 调用签名（此前的 ``save(tool_name=...)`` 不被 SpillStore 接受，
异常被静默吞掉，spill 实际从未生效）。

行为：

1. **字符帽**：超过上限时保留 head 70% + tail 30%，中间替换为省略标记
2. **Spill**：截断前把完整原文写入 SpillStore，模型可用 ``read_spill``
   回读；写盘失败降级为纯截断（不伪造 locator）
3. **跳过列表**：``read_spill`` 自身结果不 cap（防止无限递归）
"""

from __future__ import annotations

import logging
import os
from typing import Optional, Tuple

from backend.chat.spill import SpillStore

logger = logging.getLogger(__name__)

#: 默认工具结果字符帽（50 KiB）。P3-T3（2026-12-28）：自 100 KiB 下调，
#: 对齐 hermes 50k / opencode 50 KiB 口径；超限仍按 head70/tail30 截断并把
#: 完整原文 spill 落盘（``read_spill`` 可回读，不丢数据）。这是 cap 的
#: **唯一默认来源**：run_loop 的 env 读取默认值也引用此常量，避免两处
#: 默认值漂移。env 可覆盖（``SAGE_TOOL_RESULT_CAP_CHARS``）。
DEFAULT_TOOL_RESULT_CAP_CHARS = 51_200

#: env 覆盖键
ENV_TOOL_RESULT_CAP_CHARS = "SAGE_TOOL_RESULT_CAP_CHARS"

#: run 级工具结果累计预算默认值（512 KiB 字符）。P1-B 起在窗口已知时
#: 按窗口派生（见 :func:`resolve_tool_result_run_budget_chars`）。
DEFAULT_TOOL_RESULT_RUN_BUDGET_CHARS = 512_000
#: run 级预算 env 覆盖键（0 保留"全部截断"旧语义）
ENV_TOOL_RESULT_RUN_BUDGET_CHARS = "SAGE_TOOL_RESULT_RUN_BUDGET_CHARS"
#: P1-B: 累计工具结果 ≤ 窗口 token 的 50%，按 3.5 chars/token 粗换算。
_RUN_BUDGET_WINDOW_TOKEN_RATIO = 0.5
_CHARS_PER_TOKEN_FOR_BUDGET = 3.5

#: 跳过 cap 的工具名（防止 read_spill 结果被 cap 导致无限递归）
SKIP_SPILL_TOOLS = frozenset({"read_spill"})

#: 省略标记
_CAP_SENTINEL = "\n[工具结果已缩减：保留头部与尾部]\n"


def _resolve_max_chars(max_chars: Optional[int] = None) -> int:
    """解析最终的 max_chars：参数 > env > 默认。"""
    if max_chars is not None:
        return max(0, int(max_chars))
    raw = os.environ.get(ENV_TOOL_RESULT_CAP_CHARS, "").strip()
    if raw:
        try:
            value = int(raw)
            if value > 0:
                return value
        except ValueError:
            pass
    return DEFAULT_TOOL_RESULT_CAP_CHARS


def resolve_tool_result_run_budget_chars(
    context_window: Optional[int] = None,
) -> int:
    """解析 run 级工具结果累计预算（字符，P1-B）。

    优先级：env 显式覆盖（0 保留"全部截断"旧语义）> 窗口派生
    ``min(512k, window*0.5*3.5)`` > 默认 512k（窗口未知）。
    """
    raw = os.environ.get(ENV_TOOL_RESULT_RUN_BUDGET_CHARS, "").strip()
    if raw:
        try:
            value = int(raw)
            if value >= 0:
                return value
        except ValueError:
            pass
    if context_window is not None and context_window > 0:
        derived = int(
            context_window
            * _RUN_BUDGET_WINDOW_TOKEN_RATIO
            * _CHARS_PER_TOKEN_FOR_BUDGET
        )
        return max(1, min(DEFAULT_TOOL_RESULT_RUN_BUDGET_CHARS, derived))
    return DEFAULT_TOOL_RESULT_RUN_BUDGET_CHARS


def cap_tool_result_for_context(
    content: str,
    max_chars: Optional[int] = None,
    *,
    remaining_budget: Optional[int] = None,
    tool_name: Optional[str] = None,
    spill_store: Optional[SpillStore] = None,
    session_id: Optional[str] = None,
) -> Tuple[str, int]:
    """对工具结果做字符帽 + 可选 spill 持久化。

    Args:
        content: 原始工具结果文本
        max_chars: 字符上限（None 时读 env 或默认）
        remaining_budget: run 级剩余预算（给定时间接作为上限的一部分）
        tool_name: 工具名（用于跳过列表判定与 spill 文件名）
        spill_store: SpillStore 实例（可选，None 时只做截断不 spill）
        session_id: 会话 ID（spill 关联用）

    Returns:
        ``(处理后文本, 本次内联注入的字符数)``。
    """
    if not isinstance(content, str):
        return content, 0

    # 跳过列表：read_spill 自身结果不 cap
    if tool_name and tool_name in SKIP_SPILL_TOOLS:
        return content, len(content)

    limit = _resolve_max_chars(max_chars)
    if remaining_budget is not None:
        limit = min(limit, max(0, int(remaining_budget)))
    total_len = len(content)

    if total_len <= limit:
        return content, total_len

    # Spill：截断前保存完整原文，供 read_spill 回读
    spilled_ref = None
    if spill_store is not None and session_id:
        try:
            spilled_ref = spill_store.save(
                session_id, content, suggested_name=tool_name or "unknown"
            )
        except OSError as exc:
            logger.warning("工具结果 spill 写入失败（降级为纯截断）: %s", exc)

    if limit <= 0:
        notice = (
            f"[已截断] 工具结果超出 run 内上下文预算, "
            f"原始长度 {total_len} 字符, 本次未注入上下文。"
        )
        if spilled_ref is not None:
            notice += spilled_ref.to_notice()
        return notice, 0

    # 计算 head/tail 分配：head 占 70%，tail 占 30%
    head_chars = int(limit * 0.7)
    tail_chars = limit - head_chars
    head = content[:head_chars]
    tail = content[-tail_chars:] if tail_chars > 0 else ""

    parts = [head, _CAP_SENTINEL]
    if spilled_ref is not None:
        parts.append(spilled_ref.to_notice())
    else:
        parts.append(f"（省略 {total_len - limit} 字符）")
    parts.append("\n")
    if tail:
        parts.append(tail)

    return "".join(parts), limit


__all__ = [
    "DEFAULT_TOOL_RESULT_CAP_CHARS",
    "DEFAULT_TOOL_RESULT_RUN_BUDGET_CHARS",
    "ENV_TOOL_RESULT_CAP_CHARS",
    "ENV_TOOL_RESULT_RUN_BUDGET_CHARS",
    "SKIP_SPILL_TOOLS",
    "cap_tool_result_for_context",
    "resolve_tool_result_run_budget_chars",
]
