# ruff: noqa: UP006, UP007, UP035, UP045
"""只读导航器 — 回答「下一步做什么」。

不写盘、不调 gates、不调校验器。
"""
from __future__ import annotations

from pathlib import Path
from typing import Optional, Tuple

from backend.literature.run_store import load_run

from .invalidation import detect_stale_stages
from .phases import (
    SCOPE_FILE,
    phases_for,
    stage_satisfied,
    supports_kernel,
)
from .recovery import QUALITY_BUDGET
from .step_models import (
    Finding,
    Step,
    StepKind,
    TerminalState,
    read_json_safe,
)

# 只有真正终止的 status 会早退为 TERMINAL。降级态（completed_degraded）不在此列：
# 降级 run 仍需沿着阶段导航走到 export，由其写出降级横幅与 references.json.degraded，
# 全部阶段满足后才返回 TERMINAL(COMPLETED_DEGRADED)。
_TERMINAL_STATUSES = frozenset({"completed", "failed", "abandoned"})

_TERMINAL_KIND_MAP = {
    "completed": TerminalState.DONE,
    "completed_degraded": TerminalState.COMPLETED_DEGRADED,
    "failed": TerminalState.FAILED,
    "abandoned": TerminalState.DO_NOT_GENERATE,
}


def _degraded_stage(run_dir: Path) -> Optional[str]:
    """读 provenance/degraded.json 的 stage；缺失/损坏返回 None。"""
    raw = read_json_safe(Path(run_dir) / "provenance" / "degraded.json")
    if not isinstance(raw, dict):
        return None
    stage = raw.get("stage")
    if isinstance(stage, str) and stage:
        return stage
    return None


def _read_findings(run_dir: Path, stage: str) -> Tuple[Finding, ...]:
    """读 provenance/<stage>/findings.json；缺失或无效返回 ()。"""
    path = Path(run_dir) / "provenance" / stage / "findings.json"
    raw = read_json_safe(path)
    if not isinstance(raw, dict):
        return ()
    items = raw.get("findings") or []
    if not isinstance(items, list):
        return ()
    return tuple(Finding.from_dict(f) for f in items if isinstance(f, dict))


def _as_int(value, default: int = 0) -> int:
    """尽力把 value 转成 int；失败回落 default。"""
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _recovery_counters(run_dir: Path) -> dict:
    """读 provenance/_recovery.json；缺失或无效返回空 dict。"""
    raw = read_json_safe(Path(run_dir) / "provenance" / "_recovery.json")
    if not isinstance(raw, dict):
        return {}
    stages = raw.get("stages", {})
    if not isinstance(stages, dict):
        return {}
    # 每个 stage 项也必须是 dict：否则 stage_recovery.get("used", 0) 会抛 AttributeError。
    return {k: v for k, v in stages.items() if isinstance(v, dict)}


def _build_llm_step(stage: str, phase, findings: Tuple[Finding, ...],
                     recovery: dict) -> Step:
    stage_recovery = recovery.get(stage, {})
    return Step(
        step_id=stage,
        kind=StepKind.LLM_STEP,
        stage=stage,
        title=phase.title,
        prompt_path=f"provenance/{stage}/prompt.md",
        input_paths=phase.inputs,
        output_path=f"provenance/{stage}/result.json",
        routing_signal=stage,
        needs_work=findings,
        recovery_budget=QUALITY_BUDGET,
        recovery_used=_as_int(stage_recovery.get("used", 0)),
    )


def _build_user_step(stage: str, phase, findings: Tuple[Finding, ...],
                      recovery: dict) -> Step:
    stage_recovery = recovery.get(stage, {})
    return Step(
        step_id=stage,
        kind=StepKind.USER_STEP,
        stage=stage,
        title=phase.title,
        question_spec={"type": "confirm_scope", "topic_key": "topic"},
        answer_path=SCOPE_FILE,
        needs_work=findings,
        recovery_budget=QUALITY_BUDGET,
        recovery_used=_as_int(stage_recovery.get("used", 0)),
    )


def _build_command_step(stage: str, phase, findings: Tuple[Finding, ...],
                         recovery: dict) -> Step:
    stage_recovery = recovery.get(stage, {})
    return Step(
        step_id=stage,
        kind=StepKind.COMMAND,
        stage=stage,
        title=phase.title,
        command={"action": "run", "stage": stage},
        needs_work=findings,
        recovery_budget=QUALITY_BUDGET,
        recovery_used=_as_int(stage_recovery.get("used", 0)),
    )


def next_step(  # noqa: PLR0911 — 各终止态与各阶段类型各自早退，语义互斥
    run_dir: Path
) -> Step:
    """返回第一个未满足阶段对应的恰好一步。

    只读、幂等、不写任何文件。
    """
    rd = Path(run_dir)

    # 1. 不支持内核 → TERMINAL legacy_unsupported
    if not supports_kernel(rd):
        return Step(
            step_id="terminal",
            kind=StepKind.TERMINAL,
            stage="__terminal__",
            title="运行目录不受本内核支持（无 contract_version 或元数据不可读），本内核不接管",
            terminal_state=TerminalState.LEGACY_UNSUPPORTED,
        )

    # 2. 失败/放弃/已完成 → TERMINAL；降级不早退，继续按阶段导航到 export。
    try:
        run = load_run(rd)
    except (ValueError, KeyError, TypeError, OSError):
        # 元数据缺失或损坏（meta.json 不是对象 / 缺 run_id 等字段）→
        # 本内核接管了但元数据坏了，流水线无法继续 → TERMINAL 终端步。
        # （json.JSONDecodeError ⊂ ValueError；UnicodeDecodeError ⊂ ValueError。）
        return Step(
            step_id="terminal",
            kind=StepKind.TERMINAL,
            stage="__terminal__",
            title="运行目录元数据损坏，流水线无法继续",
            terminal_state=TerminalState.FAILED,
        )
    if run.status in _TERMINAL_STATUSES:
        return Step(
            step_id="terminal",
            kind=StepKind.TERMINAL,
            stage="__terminal__",
            title=f"流水线已 {run.status}",
            terminal_state=_TERMINAL_KIND_MAP[run.status],
        )
    # 降级 run：被标记降级的那个阶段「产物已发布但校验失败」，降级后不再要求修订，
    # 导航时跳过它，下游从已落盘产物继续；其余阶段照常判定，直至走到 export。
    degraded = run.status == "completed_degraded"
    skipped = _degraded_stage(rd) if degraded else None

    # 3. 逐阶段找第一个未满足的
    recovery = _recovery_counters(rd)
    # 失效传播：已记录阶段若 receipt 输入/输出与当前文件不再一致 → 视为未满足
    # （上游重跑后下游自动回退，附 stale finding）。
    stale_by_stage = {item.stage: item for item in detect_stale_stages(rd)}
    for phase in phases_for(rd):
        if phase.stage == skipped:
            continue
        stale = stale_by_stage.get(phase.stage)
        if stage_satisfied(rd, phase.stage) and stale is None:
            continue
        findings = list(_read_findings(rd, phase.stage))
        if stale is not None:
            findings.append(Finding(stale.kind, stale.message, stale.paths))
        findings_tuple = tuple(findings)
        if phase.kind == StepKind.LLM_STEP:
            return _build_llm_step(phase.stage, phase, findings_tuple, recovery)
        if phase.kind == StepKind.USER_STEP:
            return _build_user_step(phase.stage, phase, findings_tuple, recovery)
        return _build_command_step(phase.stage, phase, findings_tuple, recovery)

    # 4. 全部满足 → TERMINAL：降级 run 返回 COMPLETED_DEGRADED，否则 DONE。
    if degraded:
        return Step(
            step_id="terminal",
            kind=StepKind.TERMINAL,
            stage="__terminal__",
            title=f"流水线已 {run.status}",
            terminal_state=TerminalState.COMPLETED_DEGRADED,
        )
    return Step(
        step_id="terminal",
        kind=StepKind.TERMINAL,
        stage="__terminal__",
        title="流水线完成",
        terminal_state=TerminalState.DONE,
    )
