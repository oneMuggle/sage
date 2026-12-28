# ruff: noqa: UP006, UP007, UP035 — release/win7 Python 3.8 兼容
"""目标已确认定义指纹（v56，`approved_digest`）。

从 domain 移出（domain 层禁 import json）：以 canonical JSON 的 sha256
覆盖名称/描述/契约/检查点定义/门禁/预算/时窗/触发模式/条件/fresh_context。
轮次推进不改这些字段，digest 在目标运行期间恒定；用户编辑任一字段即变化
（计划漂移护栏的基线）。
"""

from __future__ import annotations

import hashlib
import json

from backend.domain.autonomous_goals import Goal


def compute_approved_digest(goal: Goal) -> str:
    """已确认目标定义的稳定指纹（v56）。

    覆盖：名称/描述/契约/检查点定义（不含 verified 状态）/质量门禁/预算/
    时窗/触发模式/条件/fresh_context。轮次推进不改这些字段，因此目标运行
    期间 digest 恒定；用户编辑任一字段即变化（P1 计划漂移护栏的基线）。
    """
    payload = {
        "name": goal.name,
        "description": goal.description,
        "contract": goal.contract.to_dict() if goal.contract else None,
        "checkpoints": [
            {
                "type": c.type.value,
                "description": c.description,
                "verification_command": c.verification_command,
                "file_path": c.file_path,
                "expected_pattern": c.expected_pattern,
                "weight": c.weight,
            }
            for c in goal.checkpoints
        ],
        "quality_gates": goal.quality_gates,
        "budget": goal.budget.to_dict(),
        "time_window": goal.time_window.to_dict(),
        "trigger_mode": goal.trigger_mode.value,
        "execution_conditions": [c.to_dict() for c in goal.execution_conditions],
        "fresh_context": bool(goal.fresh_context),
    }
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]
