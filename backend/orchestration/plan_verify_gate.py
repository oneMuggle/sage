"""计划级确定性验证门禁（P1-6，2026-12-11）。

对标 minimax-code ``thread-goal`` 的「确定性 gate 先于 LLM judge」：

- 任务终态可决定性判负时直接产出 FAIL 验证记录（不调 LLM reviewer，
  省 token 且结论稳定）；
- **只短路 FAIL** —— PASS / PARTIAL 永远由 reviewer 裁决，确定性 gate
  不得自动放行（避免"没检查就宣布通过"）；
- evidence 硬上限（≤3 条、单条 ≤200 字符、总 ≤600 字符）与
  ``review.build_plan_verification`` 共用同一套裁剪。
"""
from __future__ import annotations

import time
from typing import Any, Dict, Iterable, List, Optional

#: evidence brief 硬上限 —— 与前端渲染口径一致（三条短句足够定位问题）。
MAX_EVIDENCE_ITEMS = 3
MAX_EVIDENCE_ITEM_CHARS = 200
MAX_EVIDENCE_TOTAL_CHARS = 600

#: 确定性判负的任务终态。（skipped 不算硬失败：既可能来自用户单步"跳过此步"
#: （这步不必要），也可能来自级联 skip —— 后者的上游 failed 本身会命中
#: tasks_failed，无需重复计数；单独 skipped 交 reviewer 裁决。）
FAILURE_STATUSES = frozenset({"failed", "cancelled"})


def cap_evidence(
    items: Iterable[Any],
    max_items: int = MAX_EVIDENCE_ITEMS,
    max_item_chars: int = MAX_EVIDENCE_ITEM_CHARS,
    max_total_chars: int = MAX_EVIDENCE_TOTAL_CHARS,
) -> List[str]:
    """evidence 硬上限：去空 → 逐条截断 → 总数/总长封顶（保序）。"""
    capped: List[str] = []
    total = 0
    for item in items:
        text = str(item or "").strip()
        if not text:
            continue
        if len(text) > max_item_chars:
            text = text[: max_item_chars - 1] + "…"
        if total + len(text) > max_total_chars:
            break
        capped.append(text)
        total += len(text)
        if len(capped) >= max_items:
            break
    return capped


def _field(state: Any, name: str) -> Any:
    """兼容 ChatTaskState 对象与裸 dict（测试/回放载荷）。"""
    if isinstance(state, dict):
        return state.get(name)
    return getattr(state, name, None)


def deterministic_plan_verdict(
    states: Iterable[Any], now_ms: Optional[int] = None
) -> Optional[Dict[str, Any]]:
    """任务终态 → 确定性 FAIL 验证记录；无法确定性判定返回 None。

    规则（有序）：
    1. 存在 failed / cancelled 任务 → FAIL（reason=tasks_failed，evidence
       前 3 条 ``[tid] status: error``；skipped 不硬判负，交 reviewer）；
    2. 全部任务 done 且全部产出为空白 → FAIL（reason=no_deliverables）；
    3. 其余 → None（交 reviewer 裁决 PASS / PARTIAL / FAIL）。

    返回形状与 ``review.build_plan_verification`` 对齐（额外 ``gate`` 键）：
    ``status/reason/verdict/assertion_count/failed_count/
    not_checked_count/evidence/at/gate``。``at`` 为 Unix 毫秒。
    """
    items = [state for state in states if state is not None]
    if not items:
        return None
    at = int(now_ms if now_ms is not None else time.time() * 1000)

    failures = [
        state
        for state in items
        if str(_field(state, "status") or "") in FAILURE_STATUSES
    ]
    if failures:
        evidence: List[str] = []
        for state in failures:
            task_id = str(_field(state, "task_id") or "?")
            status = str(_field(state, "status") or "failed")
            error = str(_field(state, "error") or "").strip()
            evidence.append(
                f"[{task_id}] {status}: {error}" if error else f"[{task_id}] {status}"
            )
        return {
            "status": "FAIL",
            "reason": "tasks_failed",
            "verdict": "fail",
            "assertion_count": 0,
            "failed_count": len(failures),
            "not_checked_count": 0,
            "evidence": cap_evidence(evidence),
            "at": at,
            "gate": "deterministic",
        }

    statuses = [str(_field(state, "status") or "") for state in items]
    if all(status == "done" for status in statuses):
        outputs = [str(_field(state, "output") or "").strip() for state in items]
        if not any(outputs):
            return {
                "status": "FAIL",
                "reason": "no_deliverables",
                "verdict": "fail",
                "assertion_count": 0,
                "failed_count": 0,
                "not_checked_count": 0,
                "evidence": cap_evidence(["全部任务产出为空（无有效交付物）"]),
                "at": at,
                "gate": "deterministic",
            }
    return None


def build_deterministic_block(verdict: Dict[str, Any]) -> str:
    """确定性门禁 → 聚合尾块（与 reviewer block 同位置被 conductor 消费）。"""
    reason = str(verdict.get("reason") or "")
    if reason == "tasks_failed":
        instruction = (
            "存在失败/取消的子任务，计划未完成。请修复失败任务（可调整"
            "goal/角色、用 retry_of 重派或补充新任务），或在最终汇总中明确"
            "说明无法完成的部分与原因。"
        )
    else:
        instruction = (
            "全部子任务产出为空，无可核验的交付物。请重新执行未产出结果的任务，"
            "或在最终汇总中说明原因。"
        )
    evidence = verdict.get("evidence") or []
    evidence_lines = "\n".join(f"- {item}" for item in evidence)
    return (
        "\n\n## 复核结果（确定性门禁）\n\n"
        f"- verdict: fail（{reason}）\n"
        + (f"- evidence:\n{evidence_lines}\n" if evidence_lines else "")
        + f"- {instruction}"
    )
