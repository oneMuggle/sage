"""失败分类与恢复动作（2026-12-04，编排闭环 M14）。

纯函数、无 IO。对齐 ZCode ``failure + recoveryActions`` 语义：失败不直接
终局，先给用户/上层一组可执行动作；动作文案用于前端 chips。

调用方：``backend/orchestration/chat_dispatcher.py`` 的 ``_emit_task_status``
与 ``_publish_task_lifecycle``（failed 分支）。
"""

from __future__ import annotations

from typing import Any, Dict, Optional, Tuple

#: (failure_class, 关键词, actions) —— 顺序即优先级。
_RULES: Tuple[Tuple[str, Tuple[str, ...], Tuple[Tuple[str, str], ...]], ...] = (
    (
        "timeout",
        ("timeout", "timed out", "超时"),
        (("retry", "重试该任务"), ("skip", "跳过该任务")),
    ),
    (
        "permission",
        ("permission", "denied", "权限", "审批"),
        (("request_approval", "人工审批后继续"), ("skip", "跳过该任务")),
    ),
    (
        "budget",
        ("budget", "预算", "token limit", "cost limit"),
        (("reduce_scope", "缩小任务范围"), ("cancel", "取消其余任务")),
    ),
    (
        "blocked_by_failed",
        ("blocked_by_failed",),
        (("retry_upstream", "先重跑上游任务"), ("skip", "跳过该任务")),
    ),
    (
        "context_overflow",
        ("context length", "context window", "上下文过长", "overflow"),
        (("retry_with_compaction", "压缩上下文后重试"), ("cancel", "取消其余任务")),
    ),
    (
        "acceptance",
        ("acceptance", "验收", "check failed", "verdict"),
        (("retry", "重试该任务"), ("skip", "跳过该任务")),
    ),
)


def classify_failure(error: Optional[str]) -> Dict[str, Any]:
    """错误文本 → ``failure_class`` + ``recovery_actions``（未知归 unknown）。"""
    text = (error or "").lower()
    for name, needles, actions in _RULES:
        if any(needle.lower() in text for needle in needles):
            return {
                "failure_class": name,
                "recovery_actions": [
                    {"action": action, "label": label} for action, label in actions
                ],
            }
    return {
        "failure_class": "unknown",
        "recovery_actions": [
            {"action": "retry", "label": "重试该任务"},
            {"action": "skip", "label": "跳过该任务"},
            {"action": "cancel", "label": "取消其余任务"},
        ],
    }
