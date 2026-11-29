# backend/tests/unit/test_literature_pipeline_resilience.py
# ruff: noqa: UP006, UP007, UP035, UP045
"""文献流水线损坏容错 — 单元 + 契约测试。"""
from __future__ import annotations

from pathlib import Path
from typing import Dict

from backend.literature.pipeline.navigator import next_step
from backend.literature.pipeline.phases import (
    CONTRACT_VERSION,
    SCOPE_FILE,
    stage_satisfied,
    supports_kernel,
)
from backend.literature.pipeline.step_models import (
    StepKind,
    TerminalState,
    read_json_safe,
    read_jsonl_safe,
)
from backend.literature.run_store import append_jsonl, create_run, write_json


def _make_run(tmp_path: Path, topic: str = "test topic") -> Path:
    """创建带 contract_version 的 run_dir。"""
    run = create_run(tmp_path, topic=topic, site_id="xueshu789")
    return run.run_dir


# ── Task 5x：损坏产物不得击穿导航器与阶段判定 ─────────────────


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
