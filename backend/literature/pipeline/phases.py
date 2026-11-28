# ruff: noqa: UP006, UP007, UP035, UP045
"""阶段图声明与满足判定。

只读：不修改任何磁盘文件。
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from backend.literature.pipeline_models import outline_from_dict
from backend.literature.run_store import (
    list_evidence,
    load_run,
    read_draft,
    read_json,
)

from .step_models import StepKind, read_json_safe, read_jsonl_safe

# ── 常量 ────────────────────────────────────────────────────

CONTRACT_VERSION = 1
SCOPE_FILE = "scope.json"
DRAFT_DIR = "draft_sections"
MIN_EVIDENCE_COUNT = 3
MIN_EVIDENCE_PAPERS = 2

GATE_ARTIFACTS: Tuple[str, ...] = (
    "verification.json",
    "claims.jsonl",
    "metadata_verification.json",
    "ledger.json",
    "export/rubric_review.json",
)

EXPORT_ARTIFACTS: Tuple[str, ...] = (
    "export/final.md",
    "export/references.json",
    "export/papers.bib",
)

SECTION_ID_RE_CHARS = set(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-"
)

# ── PhaseSpec ────────────────────────────────────────────────


@dataclass(frozen=True)
class PhaseSpec:
    stage: str
    kind: str
    title: str
    inputs: Tuple[str, ...] = ()
    outputs: Tuple[str, ...] = ()
    validators: Tuple[str, ...] = ()
    prompt_file: Optional[str] = None
    is_dynamic: bool = False


# ── 静态阶段声明 ─────────────────────────────────────────────

_SCOPE = PhaseSpec(
    stage="scope_confirm",
    kind=StepKind.USER_STEP,
    title="确认调研范围",
    inputs=(),
    outputs=(SCOPE_FILE,),
    validators=(),
)

_SEARCH = PhaseSpec(
    stage="search",
    kind=StepKind.LLM_STEP,
    title="检索文献",
    inputs=(SCOPE_FILE,),
    outputs=("query_log.jsonl", "papers.jsonl"),
    validators=("metadata_not_tampered",),
    prompt_file="search.md",
)

_EVIDENCE = PhaseSpec(
    stage="evidence",
    kind=StepKind.LLM_STEP,
    title="抽取证据",
    inputs=(SCOPE_FILE, "papers.jsonl"),
    outputs=("evidence.jsonl",),
    validators=("evidence_keys_resolve",),
    prompt_file="evidence.md",
)

_OUTLINE = PhaseSpec(
    stage="outline",
    kind=StepKind.LLM_STEP,
    title="生成大纲",
    inputs=(SCOPE_FILE, "papers.jsonl", "evidence.jsonl"),
    outputs=("outline.json",),
    validators=(),
    prompt_file="outline.md",
)

_ASSEMBLE = PhaseSpec(
    stage="assemble",
    kind=StepKind.COMMAND,
    title="组装全文",
    inputs=("outline.json",),
    outputs=("draft.md",),
    validators=("outline_covers_draft", "reference_style"),
)

_GATES = PhaseSpec(
    stage="gates",
    kind=StepKind.COMMAND,
    title="跑门禁",
    inputs=("draft.md",),
    outputs=GATE_ARTIFACTS,
    validators=(
        "citation_keys_resolve",
        "claims_verdicts_clean",
        "evidence_keys_resolve",
        "metadata_not_tampered",
        "reference_style",
        "evidence_coverage",
        "claim_flagged",
    ),
)

_EXPORT = PhaseSpec(
    stage="export",
    kind=StepKind.COMMAND,
    title="导出三件套",
    inputs=("draft.md",),
    outputs=EXPORT_ARTIFACTS,
    validators=(),
)


# ── 满足判定 ─────────────────────────────────────────────────


def _scope_ok(run_dir: Path) -> bool:
    raw = read_json_safe(run_dir / SCOPE_FILE)
    return isinstance(raw, dict) and bool(str(raw.get("answer") or "").strip())


def _search_ok(run_dir: Path) -> bool:
    queries = read_jsonl_safe(run_dir / "query_log.jsonl")
    papers = read_jsonl_safe(run_dir / "papers.jsonl")
    return len(queries) >= 1 and len(papers) >= 1


def _evidence_ok(run_dir: Path) -> bool:
    try:
        run = load_run(run_dir)
    except Exception:
        return False
    try:
        evidence = list_evidence(run)
    except (ValueError, KeyError, TypeError, OSError):
        # 损坏的 evidence.jsonl（坏行 / 非对象行 / 缺字段 / 非法 confidence）
        # → 视为「证据未就绪」，不得让异常击穿流水线。
        return False
    if len(evidence) < MIN_EVIDENCE_COUNT:
        return False
    paper_keys = {e.paper_key for e in evidence}
    return len(paper_keys) >= MIN_EVIDENCE_PAPERS


def _outline_ok(run_dir: Path) -> bool:
    try:
        raw = read_json(run_dir / "outline.json")
    except (ValueError, OSError):
        # 损坏的 outline.json → 视为「大纲未就绪」，不得让异常击穿导航器。
        return False
    if not isinstance(raw, dict):
        return False
    try:
        o = outline_from_dict(raw)
        return len(o.sections) >= 1
    except ValueError:
        return False


def _draft_section_ok(run_dir: Path, section_id: str) -> bool:
    path = run_dir / DRAFT_DIR / f"{section_id}.md"
    if not path.is_file():
        return False
    try:
        text = path.read_text(encoding="utf-8")
    except (ValueError, OSError):
        # 非 UTF-8 字节 → 视为「该分节未就绪」。
        # （UnicodeDecodeError 是 ValueError 子类，已被覆盖。）
        return False
    return bool(text.strip())


def _assemble_ok(run_dir: Path) -> bool:
    try:
        run = load_run(run_dir)
    except Exception:
        return False
    try:
        draft = read_draft(run)
    except (ValueError, OSError):
        # 非 UTF-8 字节的 draft.md → 视为「未 assemble」。
        # （UnicodeDecodeError 是 ValueError 子类，已被覆盖。）
        return False
    return bool(draft.strip())


def _gates_ok(run_dir: Path) -> bool:
    if not all((run_dir / artifact).is_file() for artifact in GATE_ARTIFACTS):
        return False
    # 降级收尾：status 已是 completed_degraded 时 verification.ok=false 属预期
    # （降级横幅与 references.json.degraded 由后续 export 写出），门禁视为已收尾。
    # 否则继续用 ok 判定会让 next 对降级 run 无限重发 gates 而到不了 export。
    # 此放宽**仅**对降级 run 生效，正常 run 仍以 ok 判定（不在放宽门禁）。
    meta = read_json_safe(run_dir / "meta.json")
    if isinstance(meta, dict) and meta.get("status") == "completed_degraded":
        return True
    # 五份齐备还不够：门禁报告本身 ok=false（或 verification.json 损坏）视为未通过，
    # 让 next 重发 gates 命令步，而不是直接产出无降级标注的成品（R8-12）。
    raw = read_json_safe(run_dir / "verification.json", default={}) or {}
    return isinstance(raw, dict) and raw.get("ok") is not False


def _export_ok(run_dir: Path) -> bool:
    return all((run_dir / artifact).is_file() for artifact in EXPORT_ARTIFACTS)


_SATISFIED: Dict[str, Callable[[Path], bool]] = {
    "scope_confirm": _scope_ok,
    "search": _search_ok,
    "evidence": _evidence_ok,
    "outline": _outline_ok,
    "assemble": _assemble_ok,
    "gates": _gates_ok,
    "export": _export_ok,
}


# ── 公开 API ─────────────────────────────────────────────────


def supports_kernel(run_dir: Path) -> bool:
    """meta.json 含 contract_version 才算本内核支持的 run。"""
    raw = read_json_safe(Path(run_dir) / "meta.json")
    return isinstance(raw, dict) and raw.get("contract_version") == CONTRACT_VERSION


def outline_sections(run_dir: Path) -> Tuple[str, ...]:
    """从 outline.json 抽取 section id 元组。无效或缺失返回 ()。"""
    try:
        raw = read_json(Path(run_dir) / "outline.json")
    except (ValueError, OSError):
        # 损坏的 JSON 或读不到 → 视为「没有大纲」，与 docstring 的
        # 「无效或缺失返回 ()」一致；不得让异常击穿导航器 / 校验层。
        # （json.JSONDecodeError 是 ValueError 子类，已被覆盖。）
        return ()
    if not isinstance(raw, dict):
        return ()
    try:
        return tuple(s.id for s in outline_from_dict(raw).sections)
    except ValueError:
        return ()


def validate_section_id(section_id: str) -> bool:
    """section.id 只能含 [A-Za-z0-9_-]，空字符串不合法。"""
    if not section_id:
        return False
    return all(c in SECTION_ID_RE_CHARS for c in section_id)


def stage_satisfied(run_dir: Path, stage: str) -> bool:
    rd = Path(run_dir)
    if stage.startswith("draft_section_"):
        sid = stage[len("draft_section_"):]
        if not validate_section_id(sid):
            return False
        return _draft_section_ok(rd, sid)
    check = _SATISFIED.get(stage)
    return bool(check(rd)) if check else False


def phases_for(run_dir: Path) -> Tuple[PhaseSpec, ...]:
    """根据 run_dir 当前状态返回完整阶段列表（含动态 draft_section_*）。"""
    specs: List[PhaseSpec] = [_SCOPE, _SEARCH, _EVIDENCE, _OUTLINE]
    for sid in outline_sections(run_dir):
        specs.append(
            PhaseSpec(
                stage=f"draft_section_{sid}",
                kind=StepKind.LLM_STEP,
                title=f"撰写分节草稿：{sid}",
                inputs=("outline.json", "evidence.jsonl"),
                outputs=(f"{DRAFT_DIR}/{sid}.md",),
                validators=("citation_keys_resolve",),
                prompt_file="draft_section.md",
                is_dynamic=True,
            )
        )
    specs.extend([_ASSEMBLE, _GATES, _EXPORT])
    return tuple(specs)


def find_phase(run_dir: Path, stage: str) -> PhaseSpec:
    """按 stage 名查找 PhaseSpec；未找到抛 PipelineError。"""
    for phase in phases_for(run_dir):
        if phase.stage == stage:
            return phase
    from .step_models import PipelineError
    raise PipelineError("unknown_stage", f"阶段不存在: {stage}")
