"""失败分类与恢复方案（2026-12-04 M14；2026-12-09 P1-2 扩展恢复账本）。

纯函数、无 IO。对齐 ZCode ``failure + recoveryActions`` 语义：失败不直接
终局，先给用户/上层一组可执行动作；动作文案用于前端 chips。

P1-2（2026-12-09）参照 claw-code recovery recipe 补充三件事（不改旧键）：
- ``retriable`` / ``escalation``：可重试性与升级策略；
- ``recovery_plan``：有序步骤 + 自动尝试配额 + 尝试状态
  （not_attempted / attempted / exhausted），用于展示与失败账本；
- 新场景 ``rate_limit``（429/限流，可重试）与 ``provider_quota``
  （配额/余额不足，不可重试，建议人工介入）。

调用方：``backend/orchestration/chat_dispatcher.py`` 的
``_emit_task_status`` / ``_publish_task_lifecycle`` / ``_record_plan_failure``。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Optional, Tuple

STATE_NOT_ATTEMPTED = "not_attempted"
STATE_ATTEMPTED = "attempted"
STATE_EXHAUSTED = "exhausted"


@dataclass(frozen=True)
class _Rule:
    """一条失败场景规则。"""

    scenario: str
    needles: Tuple[str, ...]
    actions: Tuple[Tuple[str, str], ...]
    retriable: bool
    escalation: str  # human | abort | continue


#: 规则顺序即优先级（既有场景关键词与顺序保持不变，新场景追加在后）。
_RULES: Tuple[_Rule, ...] = (
    _Rule(
        "timeout",
        ("timeout", "timed out", "超时"),
        (("retry", "重试该任务"), ("skip", "跳过该任务")),
        retriable=True,
        escalation="human",
    ),
    _Rule(
        "permission",
        ("permission", "denied", "权限", "审批"),
        (("request_approval", "人工审批后继续"), ("skip", "跳过该任务")),
        retriable=False,
        escalation="human",
    ),
    _Rule(
        "budget",
        ("budget", "预算", "token limit", "cost limit"),
        (("reduce_scope", "缩小任务范围"), ("cancel", "取消其余任务")),
        retriable=False,
        escalation="abort",
    ),
    _Rule(
        "blocked_by_failed",
        ("blocked_by_failed",),
        (("retry_upstream", "先重跑上游任务"), ("skip", "跳过该任务")),
        retriable=False,
        escalation="human",
    ),
    _Rule(
        "context_overflow",
        ("context length", "context window", "上下文过长", "overflow"),
        (("retry_with_compaction", "压缩上下文后重试"), ("cancel", "取消其余任务")),
        retriable=True,
        escalation="abort",
    ),
    _Rule(
        "acceptance",
        ("acceptance", "验收", "check failed", "verdict"),
        (("retry", "重试该任务"), ("skip", "跳过该任务")),
        retriable=True,
        escalation="human",
    ),
    _Rule(
        "rate_limit",
        (
            "http 429",
            "status 429",
            "status code 429",
            "error 429",
            "429 too many",
            "rate limit",
            "rate_limit",
            "too many requests",
            "overloaded",
            # 限流式 quota 措辞（Google/Azure 的 per-minute 配额）：
            # 先于 provider_quota 命中 → 视为可重试的限流，而非硬配额。
            "quota exceeded",
        ),
        (("retry", "限流退避后重试"), ("skip", "跳过该任务")),
        retriable=True,
        escalation="continue",
    ),
    _Rule(
        "provider_quota",
        (
            "insufficient_quota",
            "insufficient quota",
            "余额不足",
            "额度不足",
            "hard limit",
            "billing",
        ),
        (("request_approval", "检查配额/额度后继续"), ("skip", "跳过该任务")),
        retriable=False,
        escalation="human",
    ),
)

_UNKNOWN_ACTIONS: Tuple[Tuple[str, str], ...] = (
    ("retry", "重试该任务"),
    ("skip", "跳过该任务"),
    ("cancel", "取消其余任务"),
)


def _derive_state(
    retriable: bool, attempt_count: int, max_attempts: Optional[int]
) -> str:
    """尝试状态：不可重试场景只看是否尝试过；可重试看配额是否耗尽。

    ``max_attempts == 0`` 视为「无自动重试预算」：未尝试即 not_attempted
    （而不是从未尝试就报 exhausted）。
    """
    attempted = attempt_count > 0
    if not retriable:
        return STATE_ATTEMPTED if attempted else STATE_NOT_ATTEMPTED
    if max_attempts is not None and max_attempts > 0 and attempt_count >= max_attempts:
        return STATE_EXHAUSTED
    return STATE_ATTEMPTED if attempted else STATE_NOT_ATTEMPTED


def classify_failure(
    error: Optional[str],
    *,
    attempt_count: int = 0,
    max_attempts: Optional[int] = None,
) -> Dict[str, Any]:
    """错误文本 → 失败分类 + 恢复动作 + 恢复方案（未知归 unknown）。

    ``attempt_count``：已发生的自动尝试次数（chat 侧为 ``retry_count``）；
    ``max_attempts``：自动尝试配额（``OrchSettings.max_retries``），None 表示
    未知（状态只按是否尝试过推导）。

    注意：``recovery_plan.auto_attempts_allowed`` 是 recipe 的**建议值**，
    不约束实际重试环 —— 实际重试由 ``RecoveryPolicy(on_failure="retry",
    max_retries=...)`` 驱动（对所有失败无条件重试）。账本同时记录
    ``attempt_count`` 供审计与展示。
    """
    text = (error or "").lower()
    matched: Optional[_Rule] = None
    for rule in _RULES:
        if any(needle.lower() in text for needle in rule.needles):
            matched = rule
            break

    if matched is None:
        scenario = "unknown"
        actions = _UNKNOWN_ACTIONS
        retriable = True
        escalation = "human"
    else:
        scenario = matched.scenario
        actions = matched.actions
        retriable = matched.retriable
        escalation = matched.escalation

    attempt_count = max(0, int(attempt_count or 0))
    state = _derive_state(retriable, attempt_count, max_attempts)
    steps = [{"action": action, "label": label} for action, label in actions]
    return {
        "failure_class": scenario,
        "recovery_actions": steps,
        "retriable": retriable,
        "escalation": escalation,
        "recovery_plan": {
            "scenario": scenario,
            "steps": steps,
            "auto_attempts_allowed": max_attempts if retriable else 0,
            "attempt_count": attempt_count,
            "max_attempts": max_attempts,
            "state": state,
            "escalation": escalation,
        },
    }


__all__ = [
    "STATE_ATTEMPTED",
    "STATE_EXHAUSTED",
    "STATE_NOT_ATTEMPTED",
    "classify_failure",
]
