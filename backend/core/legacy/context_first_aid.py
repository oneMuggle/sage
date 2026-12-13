"""上下文急救压缩（RT2，round7 运行时韧性）。

run_loop 迭代之间历史只增不减，唯一防膨胀是工具结果字符帽——当请求仍
超出模型上下文窗口（LLM 返回 400/413 overflow）时，此前唯一出路是整个
run 直接 FAILED。本模块提供**就地机械压缩**作为急救手段：

- ``estimate_messages_tokens``：委托全仓统一口径
  ``backend.chat.token_estimator``（校准后的中英混合估算），与
  WorkingMemory / ContextPipeline 保持同一口径。
- ``first_aid_compact``：就地截断早期消息内容，**绝不增删消息**——保持
  assistant(tool_calls) ↔ tool 配对完整，压缩后的列表仍能通过任何
  OpenAI 兼容 API 的消息结构校验。
- ``run_ctx_budget_tokens``：迭代边界高水位预算（事前预防）。优先级为
  env ``SAGE_RUN_CTX_BUDGET_TOKENS``（0 = 关闭）> :func:`effective_budget_tokens`
  按模型实际窗口派生 > 固定默认常量（仅在窗口未知时兜底）。

与 LLM 摘要压缩（``backend.chat.compaction``，run 前对持久化历史执行）
的分工：本模块只服务 run_loop 内存列表的确定性急救——不调 LLM、不落盘、
失败面为零；信息损失通过截断标记对模型透明。
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Tuple

from backend.chat.context_budget_model import (
    BUFFER_TOKENS,  # noqa: F401 — re-export（agent.py 引用）
    DEFAULT_RUN_CTX_BUDGET_TOKENS,  # noqa: F401 — re-export（测试引用）
    ENV_RUN_CTX_BUDGET,  # noqa: F401 — re-export（测试引用）
    MAX_OUTPUT_RESERVE,  # noqa: F401 — re-export（兼容旧导入路径）
    derive_run_budget,
    resolve_run_budget,
)
from backend.chat.token_estimator import estimate_tokens as _estimate_tokens

logger = logging.getLogger(__name__)

# 预算常量与公式统一由 ``backend.chat.context_budget_model`` 提供（P1-5）；
# 上方的 re-export 保持既有导入路径（agent.py / 测试）不变。

#: 急救压缩时保持原样的最近消息条数（当前迭代正在对话的"活跃区"）
DEFAULT_KEEP_RECENT = 6

#: P1-B: 急救保留条数阶梯（常规 → 激进 → 极限）。attempt 从 1 起；
#: 最后一档只保护最后一条消息（1），不再往下激进——再激进就与溢出恢复重叠。
FIRST_AID_KEEP_RECENT_LADDER = (6, 2, 1)


def first_aid_keep_recent(attempt: int) -> int:
    """第 ``attempt`` 次急救的保留条数；超出阶梯取最后一档。"""
    if attempt <= 0:
        return FIRST_AID_KEEP_RECENT_LADDER[0]
    index = min(attempt - 1, len(FIRST_AID_KEEP_RECENT_LADDER) - 1)
    return FIRST_AID_KEEP_RECENT_LADDER[index]

#: 早期 tool 消息保留的头部长度（工具结果对后续迭代的价值随距离衰减）
_TOOL_CAP_CHARS = 400

#: 早期 assistant/user 长内容的截断参数（>800 字符才截）
_PROSE_THRESHOLD_CHARS = 800
_PROSE_HEAD_CHARS = 400
_PROSE_TAIL_CHARS = 100

_TOOL_TRUNCATION_MARK = "\n[已压缩：早期工具结果]"
_PROSE_TRUNCATION_MARK = "\n[已压缩：早期内容]"


def _estimate_text_tokens(text: str) -> int:
    """单段文本 token 估算（委托全仓统一口径）。

    ``backend.chat.token_estimator`` 是零依赖叶子模块（不 import 任何
    ``backend.*`` 内部模块），故不构成 core → chat 跨层耦合。
    """
    return _estimate_tokens(text)


def estimate_messages_tokens(messages: List[Dict[str, Any]]) -> int:
    """估算发给 LLM 的消息列表总 token（role + content）。"""
    total = 0
    for msg in messages:
        if not isinstance(msg, dict):
            continue
        total += _estimate_text_tokens(str(msg.get("role") or ""))
        total += _estimate_text_tokens(str(msg.get("content") or ""))
    return total


def effective_budget_tokens(
    context_window: Optional[int] = None,
    max_output_tokens: Optional[int] = None,
) -> int:
    """按模型实际窗口派生 run 级高水位预算。

    模型的 context window 由 **input 与 output 共享**，所以能装进历史的
    上限要先扣掉本轮输出预留，再扣掉固定缓冲，并与窗口 90% 比例上限取小
    （大窗口修正，见 ``context_budget_model.derive_run_budget``）::

        min(window - output_reserve(max_tokens) - 13k, window * 0.90)

    ``output_reserve`` 为 ``min(max_tokens, 21k)``；``max_tokens`` 超过
    21k+13k 组合余量时按实际值预留（最多扣到 ``window − 13k``），保证
    ``阈值 + max_tokens ≤ 窗口``。

    对标 ZCode ``compact/policy.ts`` 的 ``getEffectiveContextWindowSize()``。

    窗口未知（模型目录缺失、endpoint 未解析）时返回 ``0`` 表示"无法派生"，
    由 :func:`run_ctx_budget_tokens` 回退到默认常量——**绝不因窗口未知就
    关闭压缩**。
    """
    return derive_run_budget(context_window, max_output_tokens)


def run_ctx_budget_tokens(
    context_window: Optional[int] = None,
    max_output_tokens: Optional[int] = None,
    overhead_tokens: int = 0,
) -> int:
    """读取 run 级高水位预算。优先级：env 覆盖 > 窗口派生 > 默认常量。

    返回 0 表示关闭预防性压缩。窗口参数缺省时退化为旧行为（固定 100k 常量），
    调用方无需改造即可继续工作。

    ``overhead_tokens``（v7 P0-3）：随每个请求发送但不属于消息历史的固定
    开销（典型为工具 schema）。窗口与历史共享同一预算，必须先从预算中
    扣除，否则工具越多压缩触发越晚。扣除后 <=0 时 floor 到 1 —— 预算被
    固定开销吃光说明上下文几乎必然超限，应保持"始终压缩"；返回 0 仅表示
    显式关闭（env=0），二者不可混淆，否则工具多的 agent 会静默失去预防性
    压缩（v7 CI 回归：env=1/900 的强制压缩用例被 schema 开销扣成 0 后失效）。
    """
    budget, _disabled = resolve_run_budget(
        context_window,
        max_output_tokens,
        overhead_tokens=overhead_tokens,
    )
    return budget


def _truncate_prose(content: str) -> str:
    """截断早期 assistant/user 长内容：保头尾 + 标记。"""
    return (
        content[:_PROSE_HEAD_CHARS]
        + _PROSE_TRUNCATION_MARK
        + (content[-_PROSE_TAIL_CHARS:] if _PROSE_TAIL_CHARS else "")
    )


def _compact_entry(msg: Dict[str, Any]) -> bool:
    """就地压缩单条消息；返回是否发生了截断。"""
    role = str(msg.get("role") or "")
    # P2-E: 多模态 part 列表不参与机械截断 —— ``str(list)`` 会把图片块
    # 变成 Python repr 字符串并写回，破坏请求结构（既有隐患）。
    raw_content = msg.get("content")
    if not isinstance(raw_content, str) or not raw_content:
        return False
    content = raw_content
    if role == "tool":
        if len(content) <= _TOOL_CAP_CHARS:
            return False
        msg["content"] = content[:_TOOL_CAP_CHARS] + _TOOL_TRUNCATION_MARK
        return True
    if role in ("assistant", "user"):
        if len(content) <= _PROSE_THRESHOLD_CHARS:
            return False
        msg["content"] = _truncate_prose(content)
        return True
    return False


def first_aid_compact(
    messages: List[Dict[str, Any]],
    keep_recent: int = DEFAULT_KEEP_RECENT,
) -> Tuple[int, int]:
    """就地机械压缩消息列表，返回 (估算 token 压缩前, 压缩后)。

    规则（确定性，无 LLM 参与）：
    - 消息条数不变、顺序不变、role 不变——assistant(tool_calls) ↔ tool
      配对完整保留，tool_call_id 原样；
    - 末尾 ``keep_recent`` 条原样保留（活跃对话区）；
    - 更早的消息：tool 内容截到头 ``_TOOL_CAP_CHARS`` 字符 + 标记；
      assistant/user 超长内容保头尾 + 标记；
    - 其他角色（system 等）不动。

    绝不抛错：单条消息处理失败（非法结构等）跳过该条继续。
    """
    if not messages:
        return (0, 0)
    before = estimate_messages_tokens(messages)
    protected_start = max(0, len(messages) - max(0, keep_recent))
    truncated_count = 0
    for index, msg in enumerate(messages):
        if index >= protected_start:
            continue
        if not isinstance(msg, dict):
            continue
        try:
            if _compact_entry(msg):
                truncated_count += 1
        except Exception as exc:  # noqa: BLE001 — 急救路径绝不因单条消息失败
            logger.debug("急救压缩跳过第 %d 条消息: %s", index, exc)
    after = estimate_messages_tokens(messages)
    if truncated_count:
        logger.info(
            "上下文急救压缩：截断 %d 条早期消息，估算 token %d → %d",
            truncated_count,
            before,
            after,
        )
    return (before, after)
