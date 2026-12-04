"""工具结果字符帽 + spill 持久化（v7 P0-2）。

当工具返回超大结果（如 ``Read`` 大文件、``Bash`` 长输出）时，直接塞入消息
列表会挤占上下文窗口。本模块在既有 ``cap_result_for_context`` 基础上提供：

1. **字符帽**：超大工具结果截为 head + tail + 省略标记，与原口径一致
2. **Spill 接线**（可选）：截掉的中间段写入 ``SpillStore``（已有但此前未接线），
   注入 ``[spill ref]`` 通知，模型后续可用 ``read_spill`` 工具按需读取
3. **跳过列表**：``read_spill`` 自身结果不 cap（否则无限递归）

对标 opencode ``ToolOutput.save``、openclaw spill-details、hermes ``spillover/``。
"""

from __future__ import annotations

import logging
import os
from typing import Optional, Tuple

logger = logging.getLogger(__name__)

#: 默认工具结果字符帽。50k 字符 ≈ 14k token，足够保留大多数工具输出的
#: 头尾关键信息，同时避免单条结果独占上下文。env 可覆盖。
DEFAULT_TOOL_RESULT_CAP_CHARS = 50_000

#: env 覆盖键
ENV_TOOL_RESULT_CAP_CHARS = "SAGE_TOOL_RESULT_CAP_CHARS"

#: 跳过 cap 的工具名（防止 read_spill 结果被 cap 导致无限递归）
SKIP_SPILL_TOOLS = frozenset({"read_spill"})

#: 省略标记
_CAP_SENTINEL = "\n[工具结果已缩减：仅保留头部与尾部]\n"


def _resolve_max_chars(max_chars: Optional[int]) -> int:
    """解析最终的 max_chars：参数 > env > 默认。"""
    if max_chars is not None:
        return max(1, int(max_chars))
    raw = os.environ.get(ENV_TOOL_RESULT_CAP_CHARS, "").strip()
    if raw:
        try:
            value = int(raw)
            if value > 0:
                return value
        except ValueError:
            pass
    return DEFAULT_TOOL_RESULT_CAP_CHARS


def cap_tool_result_for_context(
    content: str,
    max_chars: Optional[int] = None,
    *,
    tool_name: Optional[str] = None,
    spill_store=None,
    session_id: Optional[str] = None,
) -> Tuple[str, int]:
    """对工具结果做字符帽 + 可选 spill 持久化。

    Args:
        content: 原始工具结果文本
        max_chars: 字符上限（None 时读 env 或默认）
        tool_name: 工具名（用于跳过列表判定）
        spill_store: SpillStore 实例（可选，None 时只做截断不 spill）
        session_id: 会话 ID（spill 关联用）

    Returns:
        (处理后文本, 节省的字符数)
    """
    if not isinstance(content, str):
        return content, 0

    # 跳过列表：read_spill 自身结果不 cap
    if tool_name and tool_name in SKIP_SPILL_TOOLS:
        return content, 0

    limit = _resolve_max_chars(max_chars)
    total_len = len(content)

    if total_len <= limit:
        return content, 0

    # 计算 head/tail 分配：head 占 70%，tail 占 30%
    head_chars = int(limit * 0.7)
    tail_chars = limit - head_chars
    omitted = total_len - head_chars - tail_chars

    head = content[:head_chars]
    tail = content[-tail_chars:] if tail_chars > 0 else ""

    # 可选 spill：把中间段持久化
    spilled_ref = None
    if spill_store is not None and session_id and omitted > 0:
        middle = content[head_chars: total_len - tail_chars]
        try:
            ref = spill_store.save(
                session_id=session_id,
                tool_name=tool_name or "unknown",
                content=middle,
            )
            spilled_ref = ref
        except Exception as exc:
            logger.warning("spill 持久化失败，降级为纯截断: %s", exc)

    # 组装结果
    parts = [head, _CAP_SENTINEL]
    if spilled_ref is not None:
        parts.append(spilled_ref.to_notice())
    else:
        parts.append(f"（省略 {omitted} 字符）")
    parts.append("\n")
    if tail:
        parts.append(tail)

    result = "".join(parts)
    saved = total_len - len(result)
    return result, max(0, saved)
