"""``review`` — P0-2 验证环（Wave 3 B1 提取）。

ChatDispatcher._run_review 与 API lane（B2）共用：对聚合结果跑 reviewer
子 agent，产出 ReviewReport + verdict/assertion_count/block。不改变
ChatDispatcher 原有行为（reviewer 失败 → 由调用方捕获降级）。
"""
from __future__ import annotations

import logging
import re
import time
from typing import Any, Callable, Dict, List, Optional

from backend.orchestration.executor import LaneExecutor
from backend.orchestration.models import Lane, Task
from backend.orchestration.report_schema import Assertion, AssertionType
from backend.orchestration.subagent_runner import SubagentRunner, run_lane_with_retry

logger = logging.getLogger(__name__)


def parse_assertions(raw: str) -> List[Assertion]:
    """解析 reviewer 输出的 assertion 行 → ``List[Assertion]``（见原 dispatcher 文档）。"""
    pattern = re.compile(
        r"^\[(FACT|HYPOTHESIS|NEGATIVE_EVIDENCE)\]\s*(.+?)"
        r"(?:\s*\(confidence:\s*([0-9.]+)\))?\s*$"
    )
    assertions: List[Assertion] = []
    for line in raw.splitlines():
        m = pattern.match(line.strip())
        if not m:
            continue
        try:
            atype = AssertionType(m.group(1).lower())
        except ValueError:
            continue
        try:
            confidence = float(m.group(3)) if m.group(3) else 0.0
        except ValueError:
            confidence = 0.0
        confidence = max(0.0, min(1.0, confidence))
        try:
            assertions.append(Assertion(type=atype, statement=m.group(2), confidence=confidence))
        except ValueError:
            continue
    return assertions


def build_review_block(verdict: str, count: int, note: str = "") -> str:
    note_line = f"- 备注：{note}\n" if note else ""
    instruction = (
        "存在关键 NEGATIVE_EVIDENCE 或无可解析 assertion，请修复后再给出最终汇总。"
        if verdict == "fail"
        else "全部断言通过，可给出最终汇总。"
    )
    return (
        "\n\n## 复核结果（reviewer）\n\n"
        f"- verdict: {verdict}（{count} 条 assertion）\n{note_line}"
        f"- {instruction}"
    )


def compute_verdict(assertions: List[Assertion]) -> str:
    """assertion 列表 → verdict（A4 事件透出与 run_review 共用，不改语义）。"""
    if len(assertions) == 0:
        return "fail"
    return (
        "fail"
        if any(
            a.type == AssertionType.NEGATIVE_EVIDENCE and a.confidence >= 0.7
            for a in assertions
        )
        else "pass"
    )


#: Round 4 (2026-09-19): 验收区块存在时附带给 reviewer 的裁决指令——
#: 把"验收未通过且未解决"映射进既有 NEGATIVE_EVIDENCE ≥0.7 → fail 规则。
ACCEPTANCE_REVIEW_NOTE = (
    "以上为本轮各子任务的自动验收检查结果（advisory）。若存在未通过项"
    "且聚合结果未解决该问题，请对相关子任务给出 NEGATIVE_EVIDENCE "
    "assertion（confidence ≥ 0.7）。"
)


def build_review_goal(
    aggregated: str,
    acceptance_block: str = "",
    max_chars: int = 50 * 1024,
) -> str:
    """组装 reviewer 目标文本（Round 4 提取为纯函数便于测试）。

    ``acceptance_block`` 非空时置于最前并附裁决指令；聚合文本仍按
    ``max_chars`` 截断（截断只作用于聚合文本，保证验收区块永不被挤掉）。
    """
    parts = []
    if acceptance_block and acceptance_block.strip():
        parts.append(acceptance_block.strip())
        parts.append(ACCEPTANCE_REVIEW_NOTE)
    parts.append(
        "复核以下多 agent 子任务聚合结果，逐条给出 assertion。\n"
        + aggregated[:max_chars]
    )
    return "\n\n".join(parts)


async def run_review(
    *,
    run_id: str,
    aggregated: str,
    task_registry: Any,
    lane_registry: Any,
    event_recorder: Any,
    llm_config: Any,
    max_chars: int = 50 * 1024,
    emit_review: Optional[Callable[[str, str, int, str], None]] = None,
    acceptance_block: str = "",
) -> Dict[str, Any]:
    """reviewer 复核聚合 → ReviewReport + markdown 块（ChatDispatcher/API lane 共用）。

    Round 4 (2026-09-19): ``acceptance_block`` 非空时注入 reviewer 目标
    （验收检查结果 + 裁决指令），默认空串保持既有行为。
    """
    review_goal = build_review_goal(aggregated, acceptance_block, max_chars)
    lane_id = f"lane-review-{run_id}"
    task_id = f"task-review-{run_id}"

    task = Task(
        task_id=task_id,
        name=f"Review {run_id}",
        description=review_goal,
        parameters={"goal": review_goal},
    )
    task_registry.create_task(task)
    task_registry.mark_running(task_id)
    lane = Lane(lane_id=lane_id, task_id=task_id, agent_id="reviewer", metadata={})
    lane_registry.create_lane(lane)

    executor = LaneExecutor(
        lane_registry=lane_registry,
        task_registry=task_registry,
        event_recorder=event_recorder,
        agent_runner=SubagentRunner(llm_config),
    )
    result = await run_lane_with_retry(executor, lane, "reviewer")
    if result.get("status") != "succeeded":
        raise RuntimeError(result.get("error", "reviewer 未产出内容"))
    raw = result["result"]["output"]

    assertions = parse_assertions(raw)
    verdict = compute_verdict(assertions)
    executor.submit_with_report(
        lane_id, task_id, assertions, reviewer_id="reviewer", verdict=verdict
    )
    review_note = "reviewer 未产出任何可解析 assertion" if len(assertions) == 0 else ""
    block = build_review_block(verdict, len(assertions), note=review_note)
    if emit_review is not None:
        emit_review(
            task_id,
            verdict,
            len(assertions),
            review_note or f"{verdict}（{len(assertions)} 条 assertion）",
        )
    logger.info("编排复核完成: verdict=%s, assertions=%d", verdict, len(assertions))
    return {
        "verdict": verdict,
        "block": block,
        "assertion_count": len(assertions),
        # C5（2026-12-05）：断言明细（附加键，兼容既有消费方）—— 计划级
        # 验证记录据此生成 evidence。
        "assertions": [a.to_dict() for a in assertions],
    }


def build_plan_verification(review: Dict[str, Any]) -> Dict[str, Any]:
    """C5（2026-12-05）：review 结论 → 计划级验证记录。

    三态映射（2026-12-06 语义修正）：
    - ``verdict=pass`` → PASS（reason=passed）；
    - ``fail`` 且有断言 → FAIL（reason=assertions_failed）——「有证据但未过」就是失败，
      不是部分通过；
    - ``fail``/缺省且无断言 → PARTIAL（reason=no_assertions）——reviewer 未产出
      可解析断言意味着**无法验证**（对应 claw-code 的 UnknownNotChecked），
      才是验证不完整的 PARTIAL。
    evidence 取前 3 条断言陈述；``at`` 为 Unix 毫秒。
    """
    verdict = str(review.get("verdict") or "fail")
    try:
        count = int(review.get("assertion_count") or 0)
    except (TypeError, ValueError):
        count = 0
    if verdict == "pass":
        status = "PASS"
        reason = "passed"
    elif count > 0:
        status = "FAIL"
        reason = "assertions_failed"
    else:
        status = "PARTIAL"
        reason = "no_assertions"
    assertions = review.get("assertions") or []
    # 2026-12-06（review 修复）：区分「断言总数」与「未通过数」——FAIL 判定与
    # compute_verdict 完全一致（高置信 NEGATIVE_EVIDENCE）；FAIL 时 evidence
    # 优先展示未通过的断言陈述，避免把通过的 FACT 列在「未通过」标题下。
    def _is_failed(item: Any) -> bool:
        if not isinstance(item, dict):
            return False
        if item.get("type") != "negative_evidence":
            return False
        try:
            return float(item.get("confidence") or 0.0) >= 0.7
        except (TypeError, ValueError):
            return False

    failed = [item for item in assertions if _is_failed(item)]
    failed_count = len(failed)
    ordered = (
        failed + [item for item in assertions if not _is_failed(item)]
        if status == "FAIL"
        else assertions
    )
    evidence = [
        str(item.get("statement"))
        for item in ordered[:3]
        if isinstance(item, dict) and item.get("statement")
    ]
    return {
        "status": status,
        "reason": reason,
        "failed_count": failed_count,
        "verdict": verdict,
        "assertion_count": count,
        "evidence": evidence,
        "at": int(time.time() * 1000),
    }
