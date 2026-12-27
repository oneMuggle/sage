# backend/tests/unit/test_literature_pipeline_kernel.py
# ruff: noqa: UP006, UP007, UP035, UP045
"""文献流水线内核 — 单元 + 契约测试（分阶段追加）。"""
from __future__ import annotations

import ast
import json
from pathlib import Path
from typing import List

import pytest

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
from backend.literature.pipeline.step_models import (
    Finding,
    PipelineError,
    ProvenanceRequest,
    RecordCode,
    Step,
    StepKind,
    TerminalState,
    canonical_json,
    sha256_file,
    sha256_text,
)
from backend.literature.run_store import append_jsonl, create_run, write_json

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


def test_phases_for_skips_outline_with_unsafe_section_id(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    write_json(rd / "outline.json", {
        "title": "x",
        "sections": [{"id": "../evil", "title": "t"}],
    })
    stages = [p.stage for p in phases_for(rd)]
    assert not any(s.startswith("draft_section_") for s in stages)
    assert stage_satisfied(rd, "draft_section_../evil") is False


def test_find_phase_raises_for_unknown(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    with pytest.raises(PipelineError, match="unknown_stage"):
        find_phase(rd, "nonexistent")


# ── Step 3: navigator ──────────────────────────────────────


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


def _forbidden_imports(src: str) -> List[str]:
    """解析源码，返回命中的禁用导入描述；空列表表示守卫通过。"""
    tree = ast.parse(src)
    hits: List[str] = []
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


def _mark_degraded(tmp_path: Path, stage: str, **meta_extra) -> Path:
    """建一个 status=completed_degraded 的 run，并写 provenance/degraded.json。"""
    rd = _make_run(tmp_path)
    meta = json.loads((rd / "meta.json").read_text(encoding="utf-8"))
    meta["status"] = "completed_degraded"
    meta.update(meta_extra)
    write_json(rd / "meta.json", meta)
    write_json(rd / "provenance" / "degraded.json", {"stage": stage})
    return rd


def _satisfy_scope_search(rd: Path) -> None:
    """满足 scope + search 两个阶段。"""
    write_json(rd / "scope.json", {"answer": "聚焦 X"})
    append_jsonl(rd / "query_log.jsonl", [{"q": "x"}])
    append_jsonl(rd / "papers.jsonl", [
        {"paper_key": "p1", "title": "t1", "authors": ["a"]},
        {"paper_key": "p2", "title": "t2", "authors": ["b"]},
    ])


def test_next_step_degraded_skips_degraded_stage(tmp_path: Path) -> None:
    """降级 run：被标记降级的 evidence 阶段被跳过，next 前进到 outline（不是 terminal）。"""
    rd = _mark_degraded(tmp_path, "evidence")
    _satisfy_scope_search(rd)
    # evidence 未满足（无 evidence.jsonl），但它正是 degraded.json 的 stage → 跳过后
    # 第一个未满足的是 outline。
    from backend.literature.pipeline.navigator import next_step
    step = next_step(rd)
    assert step.kind == StepKind.LLM_STEP
    assert step.stage == "outline"


def test_next_step_degraded_reaches_export_then_terminal(tmp_path: Path) -> None:
    """降级 run 除 export 外全部满足：next 返回 export，补齐导出件后 TERMINAL(COMPLETED_DEGRADED)。"""
    rd = _mark_degraded(tmp_path, "gates")
    _satisfy_scope_search(rd)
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
    # 五份 GATE_ARTIFACTS 齐备；verification.json 为降级预期的 ok=false。
    for art in _phases_mod.GATE_ARTIFACTS:
        if art == "verification.json":
            continue
        (rd / art).parent.mkdir(parents=True, exist_ok=True)
        (rd / art).write_text("{}", encoding="utf-8")
    write_json(rd / "verification.json", {"ok": False})

    from backend.literature.pipeline.navigator import next_step
    step = next_step(rd)
    assert step.kind == StepKind.COMMAND
    assert step.stage == "export"

    for art in _phases_mod.EXPORT_ARTIFACTS:
        (rd / art).parent.mkdir(parents=True, exist_ok=True)
        (rd / art).write_text("{}", encoding="utf-8")
    step = next_step(rd)
    assert step.kind == StepKind.TERMINAL
    assert step.terminal_state == TerminalState.COMPLETED_DEGRADED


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
