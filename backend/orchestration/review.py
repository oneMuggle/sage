"""``review`` — P0-2 验证环（Wave 3 B1 提取）。

ChatDispatcher._run_review 与 API lane（B2）共用：对聚合结果跑 reviewer
子 agent，产出 ReviewReport + verdict/assertion_count/block。不改变
ChatDispatcher 原有行为（reviewer 失败 → 由调用方捕获降级）。
"""
from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional

from backend.orchestration.executor import LaneExecutor
from backend.orchestration.models import Lane, Task
from backend.orchestration.plan_verify_gate import cap_evidence
from backend.orchestration.report_schema import Assertion, AssertionType
from backend.orchestration.subagent_runner import SubagentRunner, run_lane_with_retry

logger = logging.getLogger(__name__)

#: 高置信 NEGATIVE_EVIDENCE 阈值——「已检查且确认不通过」才算失败证据。
NEGATIVE_EVIDENCE_FAIL_THRESHOLD = 0.7

#: P1-6（2026-12-11）：reviewer 原始输出解析前的硬上限 —— 防病态输出
#: 撑爆断言解析/事件载荷（正常 reviewer 输出远小于此）。
MAX_REVIEW_OUTPUT_CHARS = 32_000


def parse_assertions(raw: str) -> List[Assertion]:
    """解析 reviewer 输出的 assertion 行 → ``List[Assertion]``（见原 dispatcher 文档）。"""
    pattern = re.compile(
        r"^\[(FACT|HYPOTHESIS|NEGATIVE_EVIDENCE|UNKNOWN_NOT_CHECKED)\]\s*(.+?)"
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


def build_review_block(
    verdict: str,
    count: int,
    note: str = "",
    failed_count: int = 0,
    not_checked_count: int = 0,
) -> str:
    note_line = f"- 备注：{note}\n" if note else ""
    if verdict == "fail":
        if failed_count > 0:
            instruction = "存在关键 NEGATIVE_EVIDENCE，请修复后再给出最终汇总。"
        elif not_checked_count > 0:
            instruction = (
                f"有 {not_checked_count} 项断言未检查（UNKNOWN_NOT_CHECKED），"
                "请补查未验证的范围后再给出最终汇总。"
            )
        else:
            instruction = "无可解析 assertion，请补充有据可查的断言后再给出最终汇总。"
    elif not_checked_count > 0:
        instruction = (
            f"主要断言通过，但有 {not_checked_count} 项未检查（UNKNOWN_NOT_CHECKED）——"
            "结论为部分通过，可给出最终汇总（建议补查未覆盖范围）。"
        )
    else:
        instruction = "全部断言通过，可给出最终汇总。"
    return (
        "\n\n## 复核结果（reviewer）\n\n"
        f"- verdict: {verdict}（{count} 条 assertion）\n{note_line}"
        f"- {instruction}"
    )


@dataclass(frozen=True)
class AssertionPartition:
    """断言三分区——把「没查」与「查了没过」彻底分开。

    - ``failed``：高置信 NEGATIVE_EVIDENCE（已检查范围内确认不通过）——唯一能判 FAIL 的；
    - ``not_checked``：UNKNOWN_NOT_CHECKED（未检查 / 无法核实）——判 PARTIAL(not_checked)；
    - ``others``：FACT / HYPOTHESIS / 低置信负证据。
    """

    failed: List[Assertion]
    not_checked: List[Assertion]
    others: List[Assertion]


def _assertion_type_value(item: Any) -> str:
    """断言类型 → 字符串（兼容 Assertion 对象与裸 dict）。"""
    atype = item.get("type") if isinstance(item, dict) else getattr(item, "type", None)
    return str(getattr(atype, "value", atype) or "")


def _assertion_confidence(item: Any) -> float:
    """断言置信度 → float（兼容 Assertion 对象与裸 dict，非法值归零）。"""
    raw = item.get("confidence") if isinstance(item, dict) else getattr(item, "confidence", 0.0)
    try:
        return float(raw or 0.0)
    except (TypeError, ValueError):
        return 0.0


def partition_assertions(assertions: List[Assertion]) -> AssertionPartition:
    """把断言分成「真失败 / 未检查 / 其余」三区（负证据二态的核心）。"""
    failed: List[Assertion] = []
    not_checked: List[Assertion] = []
    others: List[Assertion] = []
    for item in assertions or []:
        type_value = _assertion_type_value(item)
        if type_value == AssertionType.UNKNOWN_NOT_CHECKED.value:
            not_checked.append(item)
        elif (
            type_value == AssertionType.NEGATIVE_EVIDENCE.value
            and _assertion_confidence(item) >= NEGATIVE_EVIDENCE_FAIL_THRESHOLD
        ):
            failed.append(item)
        else:
            others.append(item)
    return AssertionPartition(failed=failed, not_checked=not_checked, others=others)


def compute_verdict(assertions: List[Assertion]) -> str:
    """assertion 列表 → verdict（task 级二值；失败方向 fail-safe）。

    - 空 → ``fail``（没有可解析断言 = 未能验证）；
    - 高置信 NEGATIVE_EVIDENCE → ``fail``；
    - 全部是 UNKNOWN_NOT_CHECKED → ``fail``（只有「没查」不能算通过）；
    - 其余 → ``pass``。
    """
    if len(assertions) == 0:
        return "fail"
    partition = partition_assertions(assertions)
    if partition.failed:
        return "fail"
    if partition.not_checked and not partition.others:
        return "fail"
    return "pass"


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
    policy_root: Optional[str] = None,
) -> Dict[str, Any]:
    """reviewer 复核聚合 → ReviewReport + markdown 块（ChatDispatcher/API lane 共用）。

    Round 4 (2026-09-19): ``acceptance_block`` 非空时注入 reviewer 目标
    （验收检查结果 + 裁决指令），默认空串保持既有行为。

    P1-6（2026-12-11）：reviewer 以**只读**子代理运行（结构性无写工具，
    仅能读文件/列目录/检索，网络按既有策略门禁）；``policy_root`` 为只读
    工具的工作区根（缺省时退化为临时 scratch）。原始输出解析前按
    ``MAX_REVIEW_OUTPUT_CHARS`` 硬截断。
    """
    review_goal = build_review_goal(aggregated, acceptance_block, max_chars)
    lane_id = f"lane-review-{run_id}"
    task_id = f"task-review-{run_id}"

    # P1-6：只读工具的工作区根经 Task.parameters 透传给 SubagentRunner
    # （runner 从 workspace_dir/scratch_dir 取 policy_root）。
    review_params: Dict[str, Any] = {"goal": review_goal}
    if policy_root:
        review_params["workspace_dir"] = str(policy_root)
    task = Task(
        task_id=task_id,
        name=f"Review {run_id}",
        description=review_goal,
        parameters=review_params,
    )
    task_registry.create_task(task)
    task_registry.mark_running(task_id)
    lane = Lane(lane_id=lane_id, task_id=task_id, agent_id="reviewer", metadata={})
    lane_registry.create_lane(lane)

    executor = LaneExecutor(
        lane_registry=lane_registry,
        task_registry=task_registry,
        event_recorder=event_recorder,
        agent_runner=SubagentRunner(llm_config, readonly=True),
    )
    result = await run_lane_with_retry(executor, lane, "reviewer")
    if result.get("status") != "succeeded":
        raise RuntimeError(result.get("error", "reviewer 未产出内容"))
    raw = str(result["result"]["output"] or "")[:MAX_REVIEW_OUTPUT_CHARS]

    assertions = parse_assertions(raw)
    verdict = compute_verdict(assertions)
    executor.submit_with_report(
        lane_id, task_id, assertions, reviewer_id="reviewer", verdict=verdict
    )
    review_note = "reviewer 未产出任何可解析 assertion" if len(assertions) == 0 else ""
    review_partition = partition_assertions(assertions)
    block = build_review_block(
        verdict,
        len(assertions),
        note=review_note,
        failed_count=len(review_partition.failed),
        not_checked_count=len(review_partition.not_checked),
    )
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

    三态映射（2026-12-06 语义修正 + 2026-12-07 负证据二态）：
    - 存在高置信 NEGATIVE_EVIDENCE（「已检查且确认不通过」）→ FAIL（reason=assertions_failed）；
    - 存在 UNKNOWN_NOT_CHECKED（「未检查 / 无法核实」）→ PARTIAL（reason=not_checked）——
      既不是假 PASS，也不是假 FAIL；
    - ``verdict=pass`` 且有断言 → PASS（reason=passed）；
    - ``verdict=fail`` 且有断言 → FAIL（reason=assertions_failed）；
    - 无断言 → PARTIAL（reason=no_assertions）——reviewer 未产出可解析断言意味着
      **无法验证**（对应 claw-code 的 UnknownNotChecked）。

    新增返回键 ``not_checked_count``（未检查项条数）。evidence 取前 3 条断言陈述，
    顺序按判定语境重排（失败优先展示失败项；未检查优先展示未检查项）；
    ``at`` 为 Unix 毫秒。
    """
    verdict = str(review.get("verdict") or "fail")
    try:
        count = int(review.get("assertion_count") or 0)
    except (TypeError, ValueError):
        count = 0
    assertions = review.get("assertions") or []
    partition = partition_assertions(assertions)
    failed_count = len(partition.failed)
    not_checked_count = len(partition.not_checked)
    if failed_count > 0:
        status = "FAIL"
        reason = "assertions_failed"
    elif not_checked_count > 0:
        status = "PARTIAL"
        reason = "not_checked"
    elif verdict == "pass" and count > 0:
        status = "PASS"
        reason = "passed"
    elif verdict == "fail" and count > 0:
        status = "FAIL"
        reason = "assertions_failed"
    else:
        status = "PARTIAL"
        reason = "no_assertions"
    if status == "FAIL":
        ordered = partition.failed + partition.others + partition.not_checked
    elif reason == "not_checked":
        ordered = partition.not_checked + partition.others
    else:
        ordered = list(assertions)
    # 兼容 Assertion 对象（run_review 直传）与 to_dict() 后的裸 dict（持久化读出）。
    statements = [
        str(statement)
        for statement in (
            item.get("statement")
            if isinstance(item, dict)
            else getattr(item, "statement", None)
            for item in ordered[:3]
        )
        if statement
    ]
    # P1-6（2026-12-11）：evidence brief 硬上限（≤3 条 / 单条 ≤200 字符 /
    # 总 ≤600 字符）—— 与确定性门禁同一套裁剪，前端渲染口径一致。
    record: Dict[str, Any] = {
        "status": status,
        "reason": reason,
        "failed_count": failed_count,
        "not_checked_count": not_checked_count,
        "verdict": verdict,
        "assertion_count": count,
        "evidence": cap_evidence(statements),
        "at": int(time.time() * 1000),
    }
    gate = review.get("gate")
    if isinstance(gate, str) and gate:
        record["gate"] = gate
    return record


def apply_verification_streak(
    prev: Optional[Dict[str, Any]], verification: Dict[str, Any]
) -> Dict[str, Any]:
    """M8 (2026-12-26): FAIL 连续计数（bounded retry 依据）；非 FAIL 清零。

    返回新 dict（不改入参）—— 在 ``_record_plan_verification`` 里与上一轮
    ``_plan_verification`` 合并，写入 key ``failure_streak: int``。
    """
    merged = dict(verification)
    prev_streak = 0
    if isinstance(prev, dict):
        try:
            prev_streak = int(prev.get("failure_streak", 0) or 0)
        except (TypeError, ValueError):
            prev_streak = 0
    merged["failure_streak"] = (
        prev_streak + 1 if str(merged.get("status")) == "FAIL" else 0
    )
    return merged


def verification_escalation_note(
    verification: Optional[Dict[str, Any]], limit: int = 2
) -> str:
    """FAIL 连续达上限 → 暂停自动重试并请用户确认的指令块（否则空串）。"""
    v = verification or {}
    if str(v.get("status")) != "FAIL":
        return ""
    try:
        streak = int(v.get("failure_streak", 0) or 0)
    except (TypeError, ValueError):
        streak = 0
    if streak < limit:
        return ""
    return (
        f"\n- ⚠ 验证已连续 {streak} 次 FAIL（上限 {limit}）：请停止重试并向用户"
        "确认处置方向（补充权限/收窄目标/人工接管），禁止把 FAIL 当成功汇总。\n"
    )
