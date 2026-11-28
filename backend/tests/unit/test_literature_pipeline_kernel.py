# backend/tests/unit/test_literature_pipeline_kernel.py
# ruff: noqa: UP006, UP007, UP035, UP045
"""文献流水线内核 — 单元 + 契约测试（分阶段追加）。"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Dict, Tuple

import pytest

from backend.literature.pipeline.step_models import (
    Finding,
    PipelineError,
    ProvenanceRequest,
    RecordCode,
    Step,
    StepKind,
    TerminalState,
    canonical_json,
    read_json_safe,
    read_jsonl_safe,
    sha256_file,
    sha256_text,
)

# ── Step 1: step_models ──────────────────────────────────────


def test_step_kind_constants() -> None:
    assert StepKind.COMMAND == "command"
    assert StepKind.LLM_STEP == "llm_step"
    assert StepKind.USER_STEP == "user_step"
    assert StepKind.TERMINAL == "terminal"
    assert len(StepKind.ALL) == 4


def test_terminal_state_constants() -> None:
    assert TerminalState.DONE == "done"
    assert TerminalState.LEGACY_UNSUPPORTED == "legacy_unsupported"
    assert len(TerminalState.ALL) == 5


def test_step_to_dict_roundtrip_llm_step() -> None:
    step = Step(
        step_id="outline",
        kind=StepKind.LLM_STEP,
        stage="outline",
        title="生成大纲",
        prompt_path="provenance/outline/prompt.md",
        input_paths=("scope.json", "papers.jsonl", "evidence.jsonl"),
        output_path="provenance/outline/result.json",
        routing_signal="outline",
    )
    d = step.to_dict()
    assert d["kind"] == "llm_step"
    assert d["prompt_path"] == "provenance/outline/prompt.md"
    assert d["input_paths"] == ["scope.json", "papers.jsonl", "evidence.jsonl"]
    assert d["needs_work"] == []


def test_step_to_dict_command() -> None:
    step = Step(
        step_id="gates",
        kind=StepKind.COMMAND,
        stage="gates",
        title="跑门禁",
        command={"action": "run", "stage": "gates"},
    )
    d = step.to_dict()
    assert d["command"] == {"action": "run", "stage": "gates"}
    assert d["prompt_path"] is None


def test_step_to_dict_terminal() -> None:
    step = Step(
        step_id="done",
        kind=StepKind.TERMINAL,
        stage="__terminal__",
        title="流水线完成",
        terminal_state=TerminalState.DONE,
    )
    assert step.to_dict()["terminal_state"] == "done"


def test_finding_to_dict_roundtrip() -> None:
    f = Finding(code="bad_key", message="key 未定义", paths=("a.md", "b.md"))
    d = f.to_dict()
    assert d["paths"] == ["a.md", "b.md"]
    assert Finding.from_dict(d).code == "bad_key"
    assert Finding.from_dict(d).paths == ("a.md", "b.md")


def test_canonical_json_key_order_stable() -> None:
    a = canonical_json({"z": 1, "a": 2})
    b = canonical_json({"a": 2, "z": 1})
    assert a == b
    assert a == '{"a":2,"z":1}'


def test_sha256_text_deterministic() -> None:
    h1 = sha256_text("hello\nworld")
    h2 = sha256_text("hello\nworld")
    assert h1 == h2
    assert len(h1) == 64


def test_sha256_file_missing_returns_none(tmp_path: Path) -> None:
    assert sha256_file(tmp_path / "nope.txt") is None


def test_sha256_file_deterministic(tmp_path: Path) -> None:
    p = tmp_path / "x.txt"
    p.write_text("hello", encoding="utf-8")
    h1 = sha256_file(p)
    h2 = sha256_file(p)
    assert h1 == h2
    assert len(h1) == 64


def test_provenance_request_roundtrip() -> None:
    req = ProvenanceRequest(
        request_id="lit-20261128T120000Z-3f9a2c",
        stage="outline",
        prepared_at="2026-11-28T12:00:00Z",
        inputs=({"path": "scope.json", "sha256": "abc"},),
        expected_outputs=("outline.json",),
        prompt_path="provenance/outline/prompt.md",
        prompt_sha256="def",
    )
    d = req.to_dict()
    req2 = ProvenanceRequest.from_dict(d)
    assert req2 == req


def test_record_outcome_codes() -> None:
    assert RecordCode.OK == "ok"
    assert RecordCode.CONTRACT_REJECTED == "contract_rejected"
    assert RecordCode.DEGRADED == "degraded"


def test_pipeline_error_carries_code_and_findings() -> None:
    err = PipelineError("missing_request", "没有可发布的 request")
    assert err.code == "missing_request"
    assert "missing_request" in str(err)
    err2 = PipelineError(
        "stale_inputs", "输入已变更",
        findings=(Finding(code="input_changed", message="scope.json"),)
    )
    assert len(err2.findings) == 1


# ── Step 2: phases ──────────────────────────────────────────

from backend.literature.pipeline import phases as _phases_mod
from backend.literature.pipeline.phases import (
    CONTRACT_VERSION,
    SCOPE_FILE,
    find_phase,
    outline_sections,
    phases_for,
    stage_satisfied,
    supports_kernel,
    validate_section_id,
)
from backend.literature.run_store import append_jsonl, create_run, write_json


def _make_run(tmp_path: Path, topic: str = "test topic") -> Path:
    """创建带 contract_version 的 run_dir。"""
    run = create_run(tmp_path, topic=topic, site_id="xueshu789")
    return run.run_dir


def test_create_run_writes_contract_version(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    meta = json.loads((rd / "meta.json").read_text(encoding="utf-8"))
    assert meta["contract_version"] == CONTRACT_VERSION


def test_supports_kernel_true_for_new_run_false_for_legacy(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    assert supports_kernel(rd) is True
    # legacy: 无 contract_version
    legacy = tmp_path / "legacy"
    legacy.mkdir()
    write_json(legacy / "meta.json", {
        "run_id": "legacy", "topic": "t", "site_id": "s",
        "created_at": "now", "status": "active",
    })
    assert supports_kernel(legacy) is False


def test_validate_section_id() -> None:
    assert validate_section_id("intro") is True
    assert validate_section_id("sec-2_1") is True
    assert validate_section_id("") is False
    assert validate_section_id("../escape") is False
    assert validate_section_id("has space") is False


def test_outline_sections_returns_ids(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    assert outline_sections(rd) == ()
    write_json(rd / "outline.json", {
        "title": "t",
        "sections": [
            {"id": "intro", "title": "引言"},
            {"id": "method", "title": "方法"},
        ],
    })
    assert outline_sections(rd) == ("intro", "method")


def test_outline_sections_invalid_returns_empty(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    write_json(rd / "outline.json", {"title": "t", "sections": []})
    assert outline_sections(rd) == ()
    write_json(rd / "outline.json", "not a dict")
    assert outline_sections(rd) == ()


def test_stage_satisfied_scope(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    assert stage_satisfied(rd, "scope_confirm") is False
    write_json(rd / "scope.json", {"answer": " 聚焦于 X  "})
    assert stage_satisfied(rd, "scope_confirm") is True
    write_json(rd / "scope.json", {"answer": ""})
    assert stage_satisfied(rd, "scope_confirm") is False


def test_stage_satisfied_search(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    assert stage_satisfied(rd, "search") is False
    from backend.literature.run_store import append_jsonl
    append_jsonl(rd / "query_log.jsonl", [{"query": "q", "site_id": "s",
                                            "result_count": 1, "at": "now"}])
    assert stage_satisfied(rd, "search") is False  # 还缺 papers
    append_jsonl(rd / "papers.jsonl", [{"paper_key": "p1", "title": "t",
                                         "authors": ["a"]}])
    assert stage_satisfied(rd, "search") is True


def test_stage_satisfied_evidence(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    from backend.literature.run_store import append_jsonl, load_run, record_papers
    record_papers(load_run(rd), [
        {"paper_key": "p1", "title": "t", "authors": ["a"]},
        {"paper_key": "p2", "title": "t2", "authors": ["b"]},
    ])
    assert stage_satisfied(rd, "evidence") is False
    append_jsonl(rd / "evidence.jsonl", [
        {"evidence_id": "e1", "paper_key": "p1", "kind": "finding", "text": "x"},
        {"evidence_id": "e2", "paper_key": "p1", "kind": "finding", "text": "y"},
    ])
    assert stage_satisfied(rd, "evidence") is False  # 3 条不够
    append_jsonl(rd / "evidence.jsonl", [
        {"evidence_id": "e3", "paper_key": "p2", "kind": "quote", "text": "z"},
    ])
    assert stage_satisfied(rd, "evidence") is True


def test_stage_satisfied_draft_section(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    assert stage_satisfied(rd, "draft_section_intro") is False
    sec_path = rd / "draft_sections" / "intro.md"
    sec_path.parent.mkdir(parents=True, exist_ok=True)
    sec_path.write_text("## 引言\n\n内容", encoding="utf-8")
    assert stage_satisfied(rd, "draft_section_intro") is True


def test_stage_satisfied_gates_and_export(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    for art in _phases_mod.GATE_ARTIFACTS:
        (rd / art).parent.mkdir(parents=True, exist_ok=True)
        (rd / art).write_text("{}", encoding="utf-8")
    assert stage_satisfied(rd, "gates") is True
    for art in _phases_mod.EXPORT_ARTIFACTS:
        (rd / art).parent.mkdir(parents=True, exist_ok=True)
        (rd / art).write_text("{}", encoding="utf-8")
    assert stage_satisfied(rd, "export") is True


def test_phases_for_includes_dynamic_sections(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    phases = phases_for(rd)
    # 7 个静态阶段（无 outline 时）
    assert len(phases) == 7
    write_json(rd / "outline.json", {
        "title": "t",
        "sections": [
            {"id": "intro", "title": "引言"},
            {"id": "method", "title": "方法"},
        ],
    })
    phases = phases_for(rd)
    stages = [p.stage for p in phases]
    assert "draft_section_intro" in stages
    assert "draft_section_method" in stages
    assert stages.index("draft_section_intro") < stages.index("assemble")


def test_find_phase_raises_for_unknown(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    with pytest.raises(PipelineError, match="unknown_stage"):
        find_phase(rd, "nonexistent")


# ── Step 3: navigator ──────────────────────────────────────

import ast

_FORBIDDEN_MODULES = {
    "backend.literature.gates",
    "backend.literature.verify",
    "backend.literature.rubric",
    "backend.literature.ledger",
    "backend.literature.export",
    "backend.literature.pipeline.transactions",
    "backend.literature.pipeline.validators",
}
_FORBIDDEN_SHORT = {
    "gates", "verify", "rubric", "ledger", "export",
    "transactions", "validators",
}


def _forbidden_imports(src: str) -> list[str]:
    """解析源码，返回命中的禁用导入描述；空列表表示守卫通过。"""
    tree = ast.parse(src)
    hits: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name in _FORBIDDEN_MODULES:
                    hits.append(alias.name)
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if module in _FORBIDDEN_MODULES:
                hits.append(module)
            elif node.level > 0 and not node.module:
                # 裸名相对导入：禁用短名落在 node.names 上
                for alias in node.names:
                    if alias.name in _FORBIDDEN_SHORT:
                        hits.append(f"{'.' * node.level}{alias.name}")
            elif node.level > 0 and module in _FORBIDDEN_SHORT:
                # 相对导入的模块本身是禁用短名
                hits.append(f"{'.' * node.level}{module}")
            elif module == "backend.literature":
                for alias in node.names:
                    if alias.name in _FORBIDDEN_SHORT:
                        hits.append(f"backend.literature.{alias.name}")
    return hits


def test_navigator_does_not_import_forbidden_modules() -> None:
    """navigator 只读，禁止导入有副作用的模块。"""
    nav_path = (
        Path(__file__).resolve().parents[2]
        / "literature" / "pipeline" / "navigator.py"
    )
    src = nav_path.read_text(encoding="utf-8")
    assert _forbidden_imports(src) == []


@pytest.mark.parametrize(
    "src",
    [
        "from . import gates\n",
        "from .. import gates\n",
        "from . import transactions\n",
        "from backend.literature import gates\n",
        "from .gates import X\n",
    ],
)
def test_forbidden_imports_detects(src: str) -> None:
    assert _forbidden_imports(src)


@pytest.mark.parametrize(
    "src",
    [
        "from . import phases\n",
        "from .phases import find_phase\n",
        "from backend.literature.run_store import load_run\n",
        "import json\n",
    ],
)
def test_forbidden_imports_allows(src: str) -> None:
    assert _forbidden_imports(src) == []


def test_next_step_legacy_unsupported(tmp_path: Path) -> None:
    rd = tmp_path / "legacy"
    rd.mkdir()
    write_json(rd / "meta.json", {
        "run_id": "x", "topic": "t", "site_id": "s",
        "created_at": "now", "status": "active",
    })
    from backend.literature.pipeline.navigator import next_step
    step = next_step(rd)
    assert step.kind == StepKind.TERMINAL
    assert step.terminal_state == TerminalState.LEGACY_UNSUPPORTED


def test_next_step_first_unsatisfied_is_scope(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    from backend.literature.pipeline.navigator import next_step
    step = next_step(rd)
    assert step.kind == StepKind.USER_STEP
    assert step.stage == "scope_confirm"
    assert step.answer_path == SCOPE_FILE


def test_next_step_advances_after_scope(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    write_json(rd / "scope.json", {"answer": "聚焦 X"})
    from backend.literature.pipeline.navigator import next_step
    step = next_step(rd)
    assert step.kind == StepKind.LLM_STEP
    assert step.stage == "search"
    assert step.output_path == "provenance/search/result.json"


def test_next_step_idempotent_does_not_change_mtimes(tmp_path: Path) -> None:
    """两次 next_step 后所有文件 mtime 不变。"""
    rd = _make_run(tmp_path)
    write_json(rd / "scope.json", {"answer": "聚焦 X"})
    from backend.literature.pipeline.navigator import next_step

    def _mtimes():
        result = {}
        for p in rd.rglob("*"):
            if p.is_file():
                result[str(p)] = p.stat().st_mtime_ns
        return result

    before = _mtimes()
    next_step(rd)
    after_first = _mtimes()
    next_step(rd)
    after_second = _mtimes()
    assert before == after_first == after_second


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        ("completed", TerminalState.DONE),
        ("completed_degraded", TerminalState.COMPLETED_DEGRADED),
        ("failed", TerminalState.FAILED),
        ("abandoned", TerminalState.DO_NOT_GENERATE),
    ],
)
def test_next_step_terminal_statuses(
    tmp_path: Path, status: str, expected: str
) -> None:
    rd = _make_run(tmp_path)
    meta = json.loads((rd / "meta.json").read_text(encoding="utf-8"))
    meta["status"] = status
    write_json(rd / "meta.json", meta)
    from backend.literature.pipeline.navigator import next_step
    step = next_step(rd)
    assert step.kind == StepKind.TERMINAL
    assert step.terminal_state == expected


def test_next_step_surfaces_findings(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    write_json(rd / "scope.json", {"answer": "聚焦 X"})
    findings_dir = rd / "provenance" / "search"
    findings_dir.mkdir(parents=True)
    write_json(findings_dir / "findings.json", {
        "findings": [{"code": "stale", "message": "旧输入"}],
    })
    from backend.literature.pipeline.navigator import next_step
    step = next_step(rd)
    assert len(step.needs_work) == 1
    assert step.needs_work[0].code == "stale"


def test_next_step_all_satisfied_returns_done(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    write_json(rd / "scope.json", {"answer": "聚焦 X"})
    append_jsonl(rd / "query_log.jsonl", [{"q": "x"}])
    append_jsonl(rd / "papers.jsonl", [
        {"paper_key": "p1", "title": "t1", "authors": ["a"]},
        {"paper_key": "p2", "title": "t2", "authors": ["b"]},
    ])
    append_jsonl(rd / "evidence.jsonl", [
        {"evidence_id": "e1", "paper_key": "p1", "kind": "finding", "text": "x"},
        {"evidence_id": "e2", "paper_key": "p1", "kind": "finding", "text": "y"},
        {"evidence_id": "e3", "paper_key": "p2", "kind": "quote", "text": "z"},
    ])
    write_json(rd / "outline.json", {
        "title": "t",
        "sections": [{"id": "intro", "title": "引言"}],
    })
    draft_sec = rd / "draft_sections" / "intro.md"
    draft_sec.parent.mkdir(parents=True, exist_ok=True)
    draft_sec.write_text("## 引言\n\n内容", encoding="utf-8")
    (rd / "draft.md").write_text("# 全文", encoding="utf-8")
    for art in _phases_mod.GATE_ARTIFACTS:
        (rd / art).parent.mkdir(parents=True, exist_ok=True)
        (rd / art).write_text("{}", encoding="utf-8")
    for art in _phases_mod.EXPORT_ARTIFACTS:
        (rd / art).parent.mkdir(parents=True, exist_ok=True)
        (rd / art).write_text("{}", encoding="utf-8")
    from backend.literature.pipeline.navigator import next_step
    step = next_step(rd)
    assert step.kind == StepKind.TERMINAL
    assert step.terminal_state == TerminalState.DONE


# ── Step 4: transactions.prepare ─────────────────────────────

from backend.literature.pipeline.transactions import prepare, read_request


def test_prepare_writes_request_and_prompt(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    write_json(rd / "scope.json", {"answer": "聚焦 X"})
    req = prepare(rd, "search")
    assert req.stage == "search"
    assert req.request_id.startswith("lit-")
    assert req.prompt_path == "provenance/search/prompt.md"
    assert (rd / "provenance" / "search" / "request.json").is_file()
    assert (rd / "provenance" / "search" / "prompt.md").is_file()


def test_prepare_idempotent_when_inputs_unchanged(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    write_json(rd / "scope.json", {"answer": "聚焦 X"})
    req1 = prepare(rd, "search")
    req2 = prepare(rd, "search")
    assert req1.request_id == req2.request_id


def test_prepare_new_request_id_when_inputs_change(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    write_json(rd / "scope.json", {"answer": "聚焦 X"})
    req1 = prepare(rd, "search")
    write_json(rd / "scope.json", {"answer": "聚焦 Y"})
    req2 = prepare(rd, "search")
    assert req1.request_id != req2.request_id


def test_prepare_raises_when_input_missing(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    with pytest.raises(PipelineError, match="missing_input"):
        prepare(rd, "search")


def test_read_request_returns_none_when_missing(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    assert read_request(rd, "search") is None


def test_read_request_returns_written_request(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    write_json(rd / "scope.json", {"answer": "X"})
    req = prepare(rd, "search")
    loaded = read_request(rd, "search")
    assert loaded is not None
    assert loaded.request_id == req.request_id


# ── Step 5: validators ──────────────────────────────────────

from backend.literature.pipeline.validators import (
    MIN_EVIDENCE_COVERAGE,
    VALIDATORS,
    ValidationReport,
    ValidatorSpec,
    run_validators,
)


def test_validators_registry_has_8_entries() -> None:
    assert len(VALIDATORS) == 8
    assert VALIDATORS["citation_keys_resolve"].severity == "fail"
    assert VALIDATORS["evidence_coverage"].severity == "warn"


def test_citation_keys_resolve_passes_when_no_draft(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    ok, findings = VALIDATORS["citation_keys_resolve"].check(rd)
    assert ok is True
    assert findings == ()


def test_citation_keys_resolve_fails_on_missing_key(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    from backend.literature.run_store import load_run, record_papers, save_draft
    record_papers(load_run(rd), [{"paper_key": "p1", "title": "t", "authors": ["a"]}])
    save_draft(load_run(rd), "正文 [cite:p1, p_missing] 结束")
    ok, findings = VALIDATORS["citation_keys_resolve"].check(rd)
    assert ok is False
    assert any("p_missing" in f.message for f in findings)


def test_claims_verdicts_clean_passes_on_good_claims(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    from backend.literature.run_store import append_jsonl
    append_jsonl(rd / "claims.jsonl", [
        {"claim_id": "c1", "section": "s", "text": "t",
         "citation_keys": ["p1"], "verdict": "supported"},
    ])
    ok, _ = VALIDATORS["claims_verdicts_clean"].check(rd)
    assert ok is True


def test_claims_verdicts_clean_fails_on_unsupported(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    from backend.literature.run_store import append_jsonl
    append_jsonl(rd / "claims.jsonl", [
        {"claim_id": "c1", "section": "s", "text": "t",
         "citation_keys": [], "verdict": "unsupported"},
    ])
    ok, findings = VALIDATORS["claims_verdicts_clean"].check(rd)
    assert ok is False


def test_metadata_not_tampered_passes_without_papers(tmp_path: Path) -> None:
    """尚未发布过 papers.jsonl → 无可比对基准 → pass（FX-5 分支 1）。"""
    rd = _make_run(tmp_path)
    ok, _ = VALIDATORS["metadata_not_tampered"].check(rd)
    assert ok is True


def test_outline_covers_draft_passes_when_no_outline(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    ok, _ = VALIDATORS["outline_covers_draft"].check(rd)
    assert ok is True


def test_outline_covers_draft_fails_when_section_missing(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    write_json(rd / "outline.json", {
        "title": "t",
        "sections": [{"id": "intro", "title": "引言"}],
    })
    ok, findings = VALIDATORS["outline_covers_draft"].check(rd)
    assert ok is False
    assert any("intro" in f.message for f in findings)


def test_run_validators_runs_phase_validators(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    report = run_validators(rd, "search")
    assert "metadata_not_tampered" in report.passed


# ── Task 5 修复轮 1：FX-11 补测试 ───────────────────────────────


def _seed_papers(rd: Path, keys: Tuple[str, ...]) -> None:
    from backend.literature.run_store import load_run, record_papers
    record_papers(
        load_run(rd),
        [{"paper_key": k, "title": f"title-{k}", "authors": ["a"]} for k in keys],
    )


def _seed_evidence(rd: Path, paper_key: str, evidence_id: str = "e1") -> None:
    from backend.literature.run_store import append_jsonl
    append_jsonl(rd / "evidence.jsonl", [{
        "evidence_id": evidence_id,
        "paper_key": paper_key,
        "kind": "finding",
        "text": "证据正文",
    }])


def _seed_draft(rd: Path, text: str) -> None:
    from backend.literature.run_store import load_run, save_draft
    save_draft(load_run(rd), text)


def _seed_claims(rd: Path, verdicts: Tuple[str, ...]) -> None:
    from backend.literature.run_store import append_jsonl
    append_jsonl(rd / "claims.jsonl", [
        {
            "claim_id": f"c{idx}",
            "section": "s",
            "text": "t",
            "citation_keys": [],
            "verdict": verdict,
        }
        for idx, verdict in enumerate(verdicts, start=1)
    ])


def _write_receipt(rd: Path, stage: str, receipt: dict) -> None:
    write_json(rd / "provenance" / stage / "receipt.json", receipt)


# ── evidence_keys_resolve ────────────────────────────────────


def test_evidence_keys_resolve_passes_when_evidence_points_to_known_paper(
    tmp_path: Path,
) -> None:
    rd = _make_run(tmp_path)
    _seed_papers(rd, ("p1",))
    _seed_evidence(rd, "p1")
    report = run_validators(rd, "evidence")
    assert "evidence_keys_resolve" in report.passed
    assert "evidence_keys_resolve" not in report.failed


def test_evidence_keys_resolve_fails_when_evidence_points_to_unknown_paper(
    tmp_path: Path,
) -> None:
    rd = _make_run(tmp_path)
    _seed_papers(rd, ("p1",))
    _seed_evidence(rd, "p_ghost")
    report = run_validators(rd, "evidence")
    assert "evidence_keys_resolve" in report.failed
    assert any(f.code == "evidence_keys_resolve" for f in report.findings)


# ── evidence_coverage ────────────────────────────────────────


def test_evidence_coverage_passes_at_threshold(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    _seed_papers(rd, ("p1", "p2"))
    _seed_evidence(rd, "p1")
    _seed_draft(rd, "正文 [cite:p1] 与 [cite:p2] 结束")
    report = run_validators(rd, "gates")
    assert "evidence_coverage" in report.passed
    assert "evidence_coverage" not in report.warned


def test_evidence_coverage_warns_below_threshold(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    _seed_papers(rd, ("p1", "p2", "p3"))
    _seed_evidence(rd, "p1")
    _seed_draft(rd, "正文 [cite:p1] [cite:p2] [cite:p3] 结束")
    report = run_validators(rd, "gates")
    assert "evidence_coverage" in report.warned
    assert any(f.code == "evidence_coverage" for f in report.findings)


def test_min_evidence_coverage_constant_is_half() -> None:
    assert MIN_EVIDENCE_COVERAGE == 0.5


# ── reference_style ──────────────────────────────────────────


def test_reference_style_passes_when_all_citations_resolve(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    _seed_papers(rd, ("p1", "p2"))
    _seed_draft(rd, "正文 [cite:p1] [cite:p2] 结束")
    report = run_validators(rd, "assemble")
    assert "reference_style" in report.passed
    assert "reference_style" not in report.warned


def test_reference_style_warns_on_partially_unresolvable_citations(
    tmp_path: Path,
) -> None:
    rd = _make_run(tmp_path)
    _seed_papers(rd, ("p1",))
    _seed_draft(rd, "正文 [cite:p1] [cite:p_ghost] 结束")
    report = run_validators(rd, "assemble")
    assert "reference_style" in report.warned
    assert any(f.code == "reference_style" for f in report.findings)


# ── claim_flagged ────────────────────────────────────────────


def test_claim_flagged_passes_without_flagged_claims(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    _seed_claims(rd, ("supported", "supported"))
    report = run_validators(rd, "gates")
    assert "claim_flagged" in report.passed
    assert "claim_flagged" not in report.warned


def test_claim_flagged_warns_on_flagged_claim(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    _seed_claims(rd, ("supported", "flagged"))
    report = run_validators(rd, "gates")
    assert "claim_flagged" in report.warned
    assert any(f.code == "claim_flagged" for f in report.findings)


# ── 崩溃回归（FX-2 / FX-4 / FX-5）────────────────────────────


def test_run_validators_survives_malformed_evidence_row(tmp_path: Path) -> None:
    """evidence.jsonl 缺 kind 字段 → 不抛异常，落 failed + finding。"""
    rd = _make_run(tmp_path)
    _seed_papers(rd, ("p1",))
    from backend.literature.run_store import append_jsonl
    append_jsonl(rd / "evidence.jsonl", [{
        "evidence_id": "e1", "paper_key": "p1", "text": "缺 kind",
    }])
    report = run_validators(rd, "evidence")
    assert "evidence_keys_resolve" in report.failed
    assert any(f.code == "evidence_keys_resolve" for f in report.findings)


def test_run_validators_survives_malformed_claims_jsonl(tmp_path: Path) -> None:
    """claims.jsonl 含非法 JSON 行 → 不抛异常，返回 report。"""
    rd = _make_run(tmp_path)
    (rd / "claims.jsonl").write_text("{不是合法 JSON\n", encoding="utf-8")
    report = run_validators(rd, "gates")
    assert "claims_verdicts_clean" in report.failed
    assert "claim_flagged" in report.warned
    assert any(f.code == "claims_verdicts_clean" for f in report.findings)


def test_metadata_not_tampered_fails_when_papers_exist_without_provenance(
    tmp_path: Path,
) -> None:
    """papers.jsonl 已存在但找不到发布记录 → 失败闭合（FX-5 分支 2）。"""
    rd = _make_run(tmp_path)
    _seed_papers(rd, ("p1",))
    report = run_validators(rd, "search")
    assert "metadata_not_tampered" in report.failed
    assert any(f.code == "metadata_not_tampered" for f in report.findings)


# ── FX-6：「最近 receipt」口径 ────────────────────────────────


def test_metadata_not_tampered_prefers_latest_recorded_at_over_stage_order(
    tmp_path: Path,
) -> None:
    rd = _make_run(tmp_path)
    _seed_papers(rd, ("p1",))
    sha = sha256_file(rd / "papers.jsonl")
    assert sha is not None
    _write_receipt(rd, "aaa", {
        "recorded_at": "2026-02-01T00:00:00+00:00",
        "published": [{"path": "papers.jsonl", "sha256": sha}],
    })
    _write_receipt(rd, "zzz", {
        "recorded_at": "2026-01-01T00:00:00+00:00",
        "published": [{"path": "papers.jsonl", "sha256": "deadbeef"}],
    })
    ok, findings = VALIDATORS["metadata_not_tampered"].check(rd)
    assert ok is True
    assert findings == ()


def test_metadata_not_tampered_falls_back_to_stage_name_without_recorded_at(
    tmp_path: Path,
) -> None:
    rd = _make_run(tmp_path)
    _seed_papers(rd, ("p1",))
    sha = sha256_file(rd / "papers.jsonl")
    assert sha is not None
    _write_receipt(rd, "aaa", {
        "published": [{"path": "papers.jsonl", "sha256": "deadbeef"}],
    })
    _write_receipt(rd, "zzz", {
        "published": [{"path": "papers.jsonl", "sha256": sha}],
    })
    ok, _ = VALIDATORS["metadata_not_tampered"].check(rd)
    assert ok is True


def test_metadata_not_tampered_fails_when_sha_mismatch(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    _seed_papers(rd, ("p1",))
    _write_receipt(rd, "search", {
        "recorded_at": "2026-01-01T00:00:00+00:00",
        "published": [{"path": "papers.jsonl", "sha256": "deadbeef"}],
    })
    ok, findings = VALIDATORS["metadata_not_tampered"].check(rd)
    assert ok is False
    assert any(f.code == "metadata_not_tampered" for f in findings)


# ── FX-3：尚未初始化 vs 读取失败 ─────────────────────────────


def test_validators_pass_when_run_not_initialized(tmp_path: Path) -> None:
    """run 目录没有 meta.json → 尚未初始化 → 无可校验对象 → pass。"""
    rd = tmp_path / "not-initialized"
    rd.mkdir()
    report = run_validators(rd, "gates")
    assert report.failed == ()
    assert report.warned == ()
    assert set(report.passed) == {
        "citation_keys_resolve",
        "claims_verdicts_clean",
        "evidence_keys_resolve",
        "metadata_not_tampered",
        "reference_style",
        "evidence_coverage",
        "claim_flagged",
    }


def test_validators_report_unreadable_when_meta_corrupted(tmp_path: Path) -> None:
    """meta.json 存在但内容损坏 → 「无法判定」finding，不是静默通过。"""
    rd = _make_run(tmp_path)
    (rd / "meta.json").write_text("{坏掉的 JSON", encoding="utf-8")
    report = run_validators(rd, "gates")
    assert "citation_keys_resolve" in report.failed
    assert any(
        f.code == "citation_keys_resolve" and "无法判定" in f.message
        for f in report.findings
    )


# ── FX-4：run_validators 兜住单个校验器崩溃 ──────────────────


def test_run_validators_contains_crashing_validator(
    tmp_path: Path, monkeypatch
) -> None:
    rd = _make_run(tmp_path)

    def _boom(run_dir: Path):
        raise RuntimeError("boom")

    monkeypatch.setitem(
        VALIDATORS,
        "claim_flagged",
        ValidatorSpec("claim_flagged", "warn", _boom),
    )
    report = run_validators(rd, "gates")
    assert "claim_flagged" in report.warned
    assert any(
        f.code == "claim_flagged" and "校验器执行异常" in f.message
        for f in report.findings
    )


# ── FXB-1 / FXB-2：损坏 outline.json 不得击穿校验层 / 导航层 ──


def _write_corrupt_outline(rd: Path) -> None:
    """写一份语法损坏的 outline.json（json.loads 会抛 JSONDecodeError）。"""
    (rd / "outline.json").write_text("{ not json", encoding="utf-8")


def _satisfy_up_to_evidence(rd: Path) -> None:
    """把 scope / search / evidence 三个阶段置为已满足。"""
    write_json(rd / SCOPE_FILE, {"answer": "是"})
    append_jsonl(rd / "query_log.jsonl", [{"query": "q1"}])
    append_jsonl(rd / "papers.jsonl", [
        {"paper_key": "p1", "title": "t1", "authors": ["a"]},
        {"paper_key": "p2", "title": "t2", "authors": ["a"]},
    ])
    append_jsonl(rd / "evidence.jsonl", [
        {
            "evidence_id": f"e{idx}",
            "paper_key": f"p{1 + idx % 2}",
            "kind": "finding",
            "text": "证据正文",
        }
        for idx in range(3)
    ])


def test_outline_sections_returns_empty_on_corrupt_json(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    _write_corrupt_outline(rd)
    assert outline_sections(rd) == ()


def test_run_validators_survives_corrupt_outline_json(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    _write_corrupt_outline(rd)
    report = run_validators(rd, "gates")
    assert isinstance(report, ValidationReport)


def test_run_validators_survives_structurally_invalid_outline_json(
    tmp_path: Path,
) -> None:
    rd = _make_run(tmp_path)
    write_json(rd / "outline.json", {"sections": "oops"})
    report = run_validators(rd, "gates")
    assert isinstance(report, ValidationReport)


def test_next_step_survives_corrupt_outline_json(tmp_path: Path) -> None:
    from backend.literature.pipeline.navigator import next_step
    rd = _make_run(tmp_path)
    _write_corrupt_outline(rd)
    step = next_step(rd)
    assert isinstance(step, Step)


def test_next_step_survives_corrupt_outline_json_at_outline_stage(
    tmp_path: Path,
) -> None:
    """scope/search/evidence 已满足时，导航器会走到 outline 阶段的
    stage_satisfied —— 那里同样读 outline.json，损坏时不得抛异常。"""
    from backend.literature.pipeline.navigator import next_step
    rd = _make_run(tmp_path)
    _satisfy_up_to_evidence(rd)
    _write_corrupt_outline(rd)
    step = next_step(rd)
    assert isinstance(step, Step)
    assert step.stage == "outline"


# ── Step 6: recovery ────────────────────────────────────────

from backend.literature.pipeline.recovery import (
    QUALITY_BUDGET,
    assert_degraded_complete,
    clear_findings,
    degraded_banner_line,
    has_degraded_banner,
    load_state,
    mark_degraded,
    note_quality_failure,
    quality_failures,
    write_findings,
)


def test_quality_budget_is_two() -> None:
    assert QUALITY_BUDGET == 2


def test_note_quality_failure_increments_and_exhausts(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    assert quality_failures(rd, "search") == 0
    used1, exhausted1 = note_quality_failure(rd, "search")
    assert used1 == 1
    assert exhausted1 is False
    used2, exhausted2 = note_quality_failure(rd, "search")
    assert used2 == 2
    assert exhausted2 is True


def test_write_and_clear_findings(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    write_findings(rd, "search", (Finding(code="x", message="y"),))
    p = rd / "provenance" / "search" / "findings.json"
    assert p.is_file()
    raw = json.loads(p.read_text(encoding="utf-8"))
    assert len(raw["findings"]) == 1
    clear_findings(rd, "search")
    raw2 = json.loads(p.read_text(encoding="utf-8"))
    assert raw2["findings"] == []


def test_mark_degraded_sets_meta_status(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    mark_degraded(rd, "search", ())
    meta = json.loads((rd / "meta.json").read_text(encoding="utf-8"))
    assert meta["status"] == "completed_degraded"
    assert (rd / "provenance" / "degraded.json").is_file()


# ── Step 6 修复轮 1: recovery 的降级判定与容错 ─────────────────


def test_load_state_on_empty_run_dir(tmp_path: Path) -> None:
    """FX6-7：load_state 必须有直接断言（空目录 → 空 stages）。"""
    assert load_state(tmp_path) == {"stages": {}}


def test_load_state_after_note_quality_failure(tmp_path: Path) -> None:
    """FX6-7：load_state 必须有直接断言（记录失败后能读回 used / budget）。"""
    rd = _make_run(tmp_path)
    note_quality_failure(rd, "search")
    stage_state = load_state(rd)["stages"]["search"]
    assert stage_state["used"] == 1
    assert stage_state["budget"] == QUALITY_BUDGET


def test_degraded_banner_line_matches_task8_r8_3_text() -> None:
    """FX6-1：横幅首行必须与 Task 8 R8-3 固定文案逐字一致。"""
    assert degraded_banner_line() == (
        "> ⚠️ **降级交付**：本流水线存在质量校验失败，"
        "产物保留供人工审阅，但**不应作为最终结论引用**。"
    )


@pytest.mark.parametrize(
    "text",
    [
        "> ⚠️ **降级交付**：本流水线存在质量校验失败。",
        "> ⚠ **降级交付**：本流水线存在质量校验失败。",
        "> ⚠️ 降级交付：本流水线存在质量校验失败。",
        "## ⚠️ **降级交付**",
        "`⚠️ 降级交付`",
    ],
)
def test_has_degraded_banner_tolerates_markdown_decoration(text: str) -> None:
    """FX6-1：判定对加粗 / 引用 / 反引号 / emoji 变体不敏感。"""
    assert has_degraded_banner(text) is True


@pytest.mark.parametrize(
    "text",
    [
        "",
        "普通正文，没有横幅。",
        "降级交付",  # 缺少 ⚠ → 不算有横幅
        "> ⚠️ 只是警告，没有降级标记。",
    ],
)
def test_has_degraded_banner_rejects_text_without_marker(text: str) -> None:
    assert has_degraded_banner(text) is False


def _write_fully_degraded_run(rd: Path) -> None:
    """铺齐降级五项标记（meta / verification / degraded.json / 横幅 / references）。"""
    meta = json.loads((rd / "meta.json").read_text(encoding="utf-8"))
    meta["status"] = "completed_degraded"
    write_json(rd / "meta.json", meta)
    write_json(rd / "verification.json", {
        "ok": False,
        "failed_validators": ["bad_key"],
    })
    write_json(rd / "provenance" / "degraded.json", {
        "stage": "search",
        "findings": [],
    })
    export = rd / "export"
    export.mkdir(parents=True, exist_ok=True)
    (export / "verification_report.md").write_text(
        degraded_banner_line() + "\n\n正文\n", encoding="utf-8"
    )
    write_json(export / "references.json", {"degraded": True})


def test_assert_degraded_complete_when_all_markers_present(tmp_path: Path) -> None:
    """FX6-8 场景 1：五项齐全 → ok is True 且 missing 为空。"""
    rd = _make_run(tmp_path)
    _write_fully_degraded_run(rd)
    ok, missing = assert_degraded_complete(rd)
    assert ok is True
    assert missing == ()


def test_assert_degraded_complete_when_banner_missing(tmp_path: Path) -> None:
    """FX6-8 场景 2：横幅缺失 → ok is False 且 missing 指出缺横幅。"""
    rd = _make_run(tmp_path)
    _write_fully_degraded_run(rd)
    (rd / "export" / "verification_report.md").write_text(
        "没有横幅的正文\n", encoding="utf-8"
    )
    ok, missing = assert_degraded_complete(rd)
    assert ok is False
    assert any("verification_report.md 缺降级横幅" in m for m in missing)


def test_assert_degraded_complete_when_failed_validators_empty(
    tmp_path: Path,
) -> None:
    """FX6-8 场景 3：failed_validators 为空 → ok is False 且 missing 指出该项。"""
    rd = _make_run(tmp_path)
    _write_fully_degraded_run(rd)
    write_json(rd / "verification.json", {"ok": False, "failed_validators": []})
    ok, missing = assert_degraded_complete(rd)
    assert ok is False
    assert any("failed_validators" in m for m in missing)


def test_assert_degraded_complete_when_failed_validators_absent(
    tmp_path: Path,
) -> None:
    """FX6-2：failed_validators 字段缺失同样算缺失。"""
    rd = _make_run(tmp_path)
    _write_fully_degraded_run(rd)
    write_json(rd / "verification.json", {"ok": False})
    ok, missing = assert_degraded_complete(rd)
    assert ok is False
    assert any("failed_validators" in m for m in missing)


def test_assert_degraded_complete_survives_corrupt_verification_json(
    tmp_path: Path,
) -> None:
    """FX6-3：损坏的 verification.json 不得击穿恢复路径。"""
    rd = _make_run(tmp_path)
    _write_fully_degraded_run(rd)
    (rd / "verification.json").write_text("{not json", encoding="utf-8")
    ok, missing = assert_degraded_complete(rd)
    assert ok is False
    assert any("verification.json.ok != false" in m for m in missing)


def test_assert_degraded_complete_survives_corrupt_meta_json(
    tmp_path: Path,
) -> None:
    rd = _make_run(tmp_path)
    _write_fully_degraded_run(rd)
    (rd / "meta.json").write_text("{not json", encoding="utf-8")
    ok, missing = assert_degraded_complete(rd)
    assert ok is False
    assert any("meta.status" in m for m in missing)


def test_mark_degraded_rejects_missing_meta(tmp_path: Path) -> None:
    """FX6-3：meta.json 缺失 → PipelineError，且不得伪造 meta.json。"""
    rd = tmp_path / "no-meta-run"
    rd.mkdir(parents=True, exist_ok=True)
    with pytest.raises(PipelineError) as excinfo:
        mark_degraded(rd, "search", ())
    assert excinfo.value.code == "meta_missing"
    assert not (rd / "meta.json").exists()
    assert not (rd / "provenance" / "degraded.json").exists()


def test_mark_degraded_rejects_corrupt_meta_without_overwriting(
    tmp_path: Path,
) -> None:
    """FX6-3：meta.json 损坏 → PipelineError，且原文件不被覆盖。"""
    rd = _make_run(tmp_path)
    (rd / "meta.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(PipelineError) as excinfo:
        mark_degraded(rd, "search", ())
    assert excinfo.value.code == "meta_corrupt"
    assert (rd / "meta.json").read_text(encoding="utf-8") == "{not json"


def test_mark_degraded_rejects_non_object_meta(tmp_path: Path) -> None:
    """FX6-3：meta.json 不是 JSON 对象 → PipelineError(meta_corrupt)。"""
    rd = _make_run(tmp_path)
    write_json(rd / "meta.json", ["not", "an", "object"])
    with pytest.raises(PipelineError) as excinfo:
        mark_degraded(rd, "search", ())
    assert excinfo.value.code == "meta_corrupt"


def test_mark_degraded_preserves_meta_identity_fields(tmp_path: Path) -> None:
    """FX6-3：降级标记不得抹掉 meta 的身份信息。"""
    rd = _make_run(tmp_path, topic="保留我")
    mark_degraded(rd, "search", ())
    meta = json.loads((rd / "meta.json").read_text(encoding="utf-8"))
    assert meta["topic"] == "保留我"
    assert meta["run_id"]
    assert meta["status"] == "completed_degraded"


def test_load_state_survives_corrupt_recovery_json(tmp_path: Path) -> None:
    """FX6-3：损坏的 _recovery.json → 空 stages，不抛异常。"""
    rd = _make_run(tmp_path)
    prov = rd / "provenance"
    prov.mkdir(parents=True, exist_ok=True)
    (prov / "_recovery.json").write_text("{not json", encoding="utf-8")
    assert load_state(rd) == {"stages": {}}


def test_note_quality_failure_survives_non_numeric_used(tmp_path: Path) -> None:
    """FX6-4：used 是字符串 / None 时不得抛 TypeError。"""
    rd = _make_run(tmp_path)
    prov = rd / "provenance"
    prov.mkdir(parents=True, exist_ok=True)
    write_json(prov / "_recovery.json", {"stages": {"search": {"used": "1"}}})
    used, exhausted = note_quality_failure(rd, "search")
    assert used == 2
    assert exhausted is True


def test_quality_failures_survives_non_numeric_used(tmp_path: Path) -> None:
    """FX6-4：quality_failures 遇 None 不得抛 TypeError。"""
    rd = _make_run(tmp_path)
    prov = rd / "provenance"
    prov.mkdir(parents=True, exist_ok=True)
    write_json(prov / "_recovery.json", {"stages": {"search": {"used": None}}})
    assert quality_failures(rd, "search") == 0


def test_load_state_survives_non_dict_stages(tmp_path: Path) -> None:
    """FX6-5：stages 是列表 → 按空处理。"""
    rd = _make_run(tmp_path)
    prov = rd / "provenance"
    prov.mkdir(parents=True, exist_ok=True)
    write_json(prov / "_recovery.json", {"stages": ["search"]})
    assert load_state(rd) == {"stages": {}}


def test_note_quality_failure_survives_non_dict_stage_member(tmp_path: Path) -> None:
    """FX6-5：stages 成员是列表 → 用新的 dict 覆盖，不得原地修改。"""
    rd = _make_run(tmp_path)
    prov = rd / "provenance"
    prov.mkdir(parents=True, exist_ok=True)
    write_json(prov / "_recovery.json", {"stages": {"search": ["oops"]}})
    used, exhausted = note_quality_failure(rd, "search")
    assert used == 1
    assert exhausted is False
    assert load_state(rd)["stages"]["search"]["used"] == 1


def test_note_quality_failure_drops_unknown_top_level_keys(tmp_path: Path) -> None:
    """FX6-6：本模块独占 _recovery.json，除 stages 外的顶层键回写时丢弃。"""
    rd = _make_run(tmp_path)
    prov = rd / "provenance"
    prov.mkdir(parents=True, exist_ok=True)
    write_json(prov / "_recovery.json", {"stages": {}, "unknown": 1})
    note_quality_failure(rd, "search")
    raw = json.loads((prov / "_recovery.json").read_text(encoding="utf-8"))
    assert "unknown" not in raw
    assert "stages" in raw


# ── Task 5x：损坏产物不得击穿导航器与阶段判定 ─────────────────

from backend.literature.pipeline.navigator import next_step


def _write_corrupt_json(path: Path) -> None:
    """写一份语法损坏的 JSON（json.loads 会抛 JSONDecodeError）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{ not json", encoding="utf-8")


def _write_valid_evidence(rd: Path) -> None:
    """写 3 条合法证据（覆盖 2 个 paper_key）—— 满足 evidence 阶段门槛。"""
    append_jsonl(rd / "evidence.jsonl", [
        {
            "evidence_id": f"e{idx}",
            "paper_key": f"p{1 + idx % 2}",
            "kind": "finding",
            "text": "证据正文",
        }
        for idx in range(3)
    ])


def _dir_snapshot(root: Path) -> Dict[str, bytes]:
    """run 目录的相对路径 → 字节内容快照。"""
    return {
        str(p.relative_to(root)): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


# ── 共享安全读原语 ───────────────────────────────────────────


def test_read_json_safe_returns_default_on_corrupt_file(tmp_path: Path) -> None:
    p = tmp_path / "broken.json"
    p.write_text("{ not json", encoding="utf-8")
    assert read_json_safe(p) is None
    assert read_json_safe(p, default={"a": 1}) == {"a": 1}


def test_read_json_safe_returns_default_on_missing_file(tmp_path: Path) -> None:
    assert read_json_safe(tmp_path / "nope.json") is None


def test_read_jsonl_safe_returns_empty_on_broken_line(tmp_path: Path) -> None:
    p = tmp_path / "broken.jsonl"
    p.write_text('{"a": 1}\n{ not json\n', encoding="utf-8")
    assert read_jsonl_safe(p) == []


def test_read_jsonl_safe_drops_non_dict_rows(tmp_path: Path) -> None:
    p = tmp_path / "mixed.jsonl"
    p.write_text('{"a": 1}\n123\n"x"\n', encoding="utf-8")
    assert read_jsonl_safe(p) == [{"a": 1}]


# ── 1 / 2 / 3：scope 与 search 阶段的损坏产物 ─────────────────


def test_scope_ok_false_when_scope_json_corrupted(tmp_path: Path) -> None:
    """损坏的 scope.json → scope 未就绪，导航器照常给出 scope 一步。"""
    rd = _make_run(tmp_path)
    _write_corrupt_json(rd / SCOPE_FILE)
    assert stage_satisfied(rd, "scope_confirm") is False
    step = next_step(rd)
    assert step.kind == StepKind.USER_STEP
    assert step.stage == "scope_confirm"


def test_search_ok_false_when_query_log_has_broken_line(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    append_jsonl(rd / "query_log.jsonl", [{"query": "q1"}])
    append_jsonl(rd / "papers.jsonl", [
        {"paper_key": "p1", "title": "t1", "authors": ["a"]},
    ])
    assert stage_satisfied(rd, "search") is True
    (rd / "query_log.jsonl").write_text(
        '{"query": "q1"}\n{ not json\n', encoding="utf-8"
    )
    assert stage_satisfied(rd, "search") is False


def test_search_ok_false_when_papers_have_broken_line(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    append_jsonl(rd / "query_log.jsonl", [{"query": "q1"}])
    append_jsonl(rd / "papers.jsonl", [
        {"paper_key": "p1", "title": "t1", "authors": ["a"]},
    ])
    assert stage_satisfied(rd, "search") is True
    (rd / "papers.jsonl").write_text(
        '{"paper_key": "p1"}\n{ not json\n', encoding="utf-8"
    )
    assert stage_satisfied(rd, "search") is False


# ── 4 / 5：evidence 阶段的损坏产物 ───────────────────────────


def test_evidence_ok_false_when_evidence_has_broken_line(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    _write_valid_evidence(rd)
    assert stage_satisfied(rd, "evidence") is True
    (rd / "evidence.jsonl").write_text(
        '{"evidence_id": "e9", "paper_key": "p1", "kind": "finding", "text": "x"}\n'
        "{ not json\n",
        encoding="utf-8",
    )
    assert stage_satisfied(rd, "evidence") is False


def test_evidence_ok_false_when_evidence_has_non_object_row(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    _write_valid_evidence(rd)
    assert stage_satisfied(rd, "evidence") is True
    with (rd / "evidence.jsonl").open("a", encoding="utf-8") as handle:
        handle.write("123\n")
    assert stage_satisfied(rd, "evidence") is False


# ── 6 / 9：meta.json 损坏与缺字段 ────────────────────────────


def test_supports_kernel_false_and_next_step_terminal_when_meta_corrupted(
    tmp_path: Path,
) -> None:
    """损坏的 meta.json → 无法判定是否本内核的 run → 不接管（R5x-2）。"""
    rd = _make_run(tmp_path)
    _write_corrupt_json(rd / "meta.json")
    assert supports_kernel(rd) is False
    step = next_step(rd)
    assert step.kind == StepKind.TERMINAL
    assert step.stage == "__terminal__"
    assert step.terminal_state == TerminalState.LEGACY_UNSUPPORTED


def test_next_step_terminal_failed_when_meta_missing_run_id(tmp_path: Path) -> None:
    """meta.json 是对象但缺 run_id → 本内核接管了但元数据坏了 → TERMINAL failed。"""
    rd = _make_run(tmp_path)
    write_json(rd / "meta.json", {
        "topic": "t",
        "site_id": "s",
        "created_at": "now",
        "status": "active",
        "contract_version": CONTRACT_VERSION,
    })
    step = next_step(rd)
    assert step.kind == StepKind.TERMINAL
    assert step.stage == "__terminal__"
    assert step.terminal_state == TerminalState.FAILED


# ── 7 / 8：findings.json 与 _recovery.json 损坏 ──────────────


def test_next_step_survives_corrupt_findings_json(tmp_path: Path) -> None:
    """损坏的 findings.json → 无待修项，但仍然返回一步（不是 TERMINAL）。"""
    rd = _make_run(tmp_path)
    write_json(rd / SCOPE_FILE, {"answer": "聚焦 X"})
    _write_corrupt_json(rd / "provenance" / "search" / "findings.json")
    step = next_step(rd)
    assert step.kind == StepKind.LLM_STEP
    assert step.stage == "search"
    assert step.needs_work == ()


def test_next_step_treats_corrupt_recovery_json_as_zero_used(tmp_path: Path) -> None:
    """损坏的 _recovery.json → 恢复计数视为 0，导航器照常返回一步。"""
    rd = _make_run(tmp_path)
    write_json(rd / SCOPE_FILE, {"answer": "聚焦 X"})
    _write_corrupt_json(rd / "provenance" / "_recovery.json")
    step = next_step(rd)
    assert step.kind == StepKind.LLM_STEP
    assert step.stage == "search"
    assert step.recovery_used == 0


def test_next_step_survives_non_dict_recovery_stage(tmp_path: Path) -> None:
    """_recovery.json 的 stage 项不是 dict → 丢弃该项，恢复计数回落 0。"""
    rd = _make_run(tmp_path)
    write_json(rd / SCOPE_FILE, {"answer": "聚焦 X"})
    prov = rd / "provenance"
    prov.mkdir(parents=True, exist_ok=True)
    write_json(prov / "_recovery.json", {"stages": {"search": 123}})
    step = next_step(rd)
    assert step.kind == StepKind.LLM_STEP
    assert step.stage == "search"
    assert step.recovery_used == 0


# ── 10 / 11：非 UTF-8 字节 ───────────────────────────────────


def test_draft_section_ok_false_when_section_not_utf8(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    sec = rd / "draft_sections" / "intro.md"
    sec.parent.mkdir(parents=True, exist_ok=True)
    sec.write_bytes(b"\xff\xfe\x00bad")
    assert stage_satisfied(rd, "draft_section_intro") is False


def test_assemble_ok_false_when_draft_not_utf8(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    (rd / "draft.md").write_bytes(b"\xff\xfe\x00bad")
    assert stage_satisfied(rd, "assemble") is False


# ── 12：next_step 只读、不写盘 ────────────────────────────────


def test_next_step_does_not_modify_run_directory(tmp_path: Path) -> None:
    """调用 next_step 前后，run 目录的文件清单与内容逐字节不变。"""
    rd = _make_run(tmp_path)
    write_json(rd / SCOPE_FILE, {"answer": "聚焦 X"})
    _write_corrupt_json(rd / "provenance" / "search" / "findings.json")
    _write_corrupt_json(rd / "provenance" / "_recovery.json")
    (rd / "draft.md").write_bytes(b"\xff\xfe\x00bad")
    before = _dir_snapshot(rd)
    next_step(rd)
    after = _dir_snapshot(rd)
    assert before == after
