# backend/tests/unit/test_literature_pipeline_transactions.py
# ruff: noqa: UP006, UP007, UP035, UP045
"""文献流水线事务 — 单元 + 契约测试。"""
from __future__ import annotations

from pathlib import Path

import pytest

from backend.literature.pipeline.step_models import (
    PipelineError,
    ProvenanceRequest,
    RecordCode,
)
from backend.literature.pipeline.transactions import (
    _normalize_run_relative,
    prepare,
    read_request,
    record,
)
from backend.literature.run_store import (
    create_run,
    load_run,
    read_json,
    read_jsonl,
    record_papers,
    write_json,
)


def _make_run(tmp_path: Path, topic: str = "test topic") -> Path:
    """创建带 contract_version 的 run_dir。"""
    run = create_run(tmp_path, topic=topic, site_id="xueshu789")
    return run.run_dir


# ── Step 4: transactions.prepare ─────────────────────────────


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


@pytest.mark.parametrize("stage", ["assemble", "scope_confirm"])
def test_prepare_rejects_non_llm_stage(tmp_path: Path, stage: str) -> None:
    rd = _make_run(tmp_path)
    write_json(rd / "scope.json", {"answer": "X"})
    with pytest.raises(PipelineError) as err:
        prepare(rd, stage)
    assert err.value.code == "not_llm_stage"
    assert not (rd / "provenance" / stage).exists()


def test_prepare_rejects_invalid_dynamic_section_id(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    with pytest.raises(PipelineError) as err:
        prepare(rd, "draft_section_../escape")
    assert err.value.code == "invalid_section_id"
    assert not (rd.parent / "escape").exists()


# ── Step 7: transactions.record ──────────────────────────────


def _write_result(stage: str, request_id: str, artifacts: dict) -> dict:
    return {"request_id": request_id, "artifacts": artifacts}


def test_record_success_path(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    write_json(rd / "scope.json", {"answer": "聚焦 X"})
    req = prepare(rd, "search")
    result = _write_result(req.stage, req.request_id, {
        "query_log.jsonl": [
            {"query": "q1", "site_id": "s", "result_count": 1, "at": "now"},
        ],
        "papers.jsonl": [
            {"paper_key": "p1", "title": "T", "authors": ["A"]},
        ],
    })
    outcome = record(rd, "search", result)
    assert outcome.ok is True
    assert outcome.code == RecordCode.OK
    assert outcome.published == ("query_log.jsonl", "papers.jsonl")
    assert (rd / "provenance" / "search" / "receipt.json").is_file()
    assert len(read_jsonl(rd / "papers.jsonl")) == 1


def test_record_rejects_missing_request(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    outcome = record(rd, "search", {"request_id": "x", "artifacts": {}})
    assert outcome.ok is False
    assert outcome.code == RecordCode.CONTRACT_REJECTED
    assert any(f.code == "missing_request" for f in outcome.findings)
    # 拒绝时 findings 落盘，供 next 回填
    assert (rd / "provenance" / "search" / "findings.json").is_file()


def test_record_rejects_request_id_mismatch(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    write_json(rd / "scope.json", {"answer": "X"})
    prepare(rd, "search")
    result = _write_result("search", "wrong-id", {
        "query_log.jsonl": "x",
        "papers.jsonl": "y",
    })
    outcome = record(rd, "search", result)
    assert outcome.ok is False
    assert outcome.code == RecordCode.CONTRACT_REJECTED
    assert any(f.code == "request_id_mismatch" for f in outcome.findings)


def test_record_rejects_stage_mismatch(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    write_json(rd / "scope.json", {"answer": "X"})
    req = prepare(rd, "search")
    # 伪造 stage 不符的 request 文件
    bad_req = ProvenanceRequest(
        request_id=req.request_id, stage="evidence",
        prepared_at=req.prepared_at, inputs=req.inputs,
        expected_outputs=req.expected_outputs,
    )
    write_json(rd / "provenance" / "search" / "request.json", bad_req.to_dict())
    outcome = record(rd, "search", _write_result("search", req.request_id, {
        "query_log.jsonl": "x", "papers.jsonl": "y",
    }))
    assert outcome.ok is False
    assert any(f.code == "stage_mismatch" for f in outcome.findings)


def test_record_rejects_stale_inputs(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    write_json(rd / "scope.json", {"answer": "X"})
    req = prepare(rd, "search")
    write_json(rd / "scope.json", {"answer": "Y"})  # prepare 之后改输入
    outcome = record(rd, "search", _write_result("search", req.request_id, {
        "query_log.jsonl": "x", "papers.jsonl": "y",
    }))
    assert outcome.ok is False
    assert any(f.code == "stale_inputs" for f in outcome.findings)
    # 拒绝不落盘
    assert not (rd / "query_log.jsonl").exists()


def test_record_rejects_unexpected_artifact(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    write_json(rd / "scope.json", {"answer": "X"})
    req = prepare(rd, "search")
    outcome = record(rd, "search", _write_result("search", req.request_id, {
        "query_log.jsonl": "x",
        "papers.jsonl": "y",
        "evil.json": "not expected",
    }))
    assert outcome.ok is False
    assert any(f.code == "unexpected_artifact" for f in outcome.findings)
    assert not (rd / "evil.json").exists()


def test_normalize_run_relative_rejects_escape(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    for bad in ("../escape.txt", "a/../../escape.txt", "/etc/passwd"):
        with pytest.raises(PipelineError, match="path_escape"):
            _normalize_run_relative(bad, rd)


def test_record_idempotent_replay_does_not_rewrite(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    write_json(rd / "scope.json", {"answer": "X"})
    req = prepare(rd, "search")
    result = _write_result("search", req.request_id, {
        "query_log.jsonl": "x",
        "papers.jsonl": "y",
    })
    o1 = record(rd, "search", result)
    receipt_path = rd / "provenance" / "search" / "receipt.json"
    recorded_at = (read_json(receipt_path) or {}).get("recorded_at")
    o2 = record(rd, "search", result)
    assert o1.code == RecordCode.OK
    assert o2.ok is True
    assert o2.code == RecordCode.IDEMPOTENT
    # 未重记 receipt
    assert (read_json(receipt_path) or {}).get("recorded_at") == recorded_at


def test_record_merges_result_parts(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    write_json(rd / "scope.json", {"answer": "X"})
    req = prepare(rd, "search")
    parts_dir = rd / "provenance" / "search" / "result.parts"
    write_json(parts_dir / "00.json", {
        "request_id": req.request_id,
        "artifacts": {"query_log.jsonl": [
            {"query": "q1", "site_id": "s", "result_count": 1, "at": "now"},
        ]},
    })
    write_json(parts_dir / "01.json", {
        "request_id": req.request_id,
        "artifacts": {"papers.jsonl": [
            {"paper_key": "p1", "title": "T", "authors": ["A"]},
        ]},
    })
    outcome = record(rd, "search", _write_result("search", req.request_id, {}))
    assert outcome.code == RecordCode.OK
    # 合并后的产物内容确实来自各分片，而非仅空文件
    rows_q = read_jsonl(rd / "query_log.jsonl")
    assert [r["query"] for r in rows_q] == ["q1"]
    rows_p = read_jsonl(rd / "papers.jsonl")
    assert [r["paper_key"] for r in rows_p] == ["p1"]


def test_record_part_artifacts_key_override_last_wins(tmp_path: Path) -> None:
    """同名 artifact 出现在多片 → 按文件名序后者覆盖前者（合并确定性）。"""
    rd = _make_run(tmp_path)
    write_json(rd / "scope.json", {"answer": "X"})
    req = prepare(rd, "search")
    parts_dir = rd / "provenance" / "search" / "result.parts"
    write_json(parts_dir / "00.json", {
        "request_id": req.request_id,
        "artifacts": {"papers.jsonl": [
            {"paper_key": "p_old", "title": "old", "authors": []},
        ]},
    })
    write_json(parts_dir / "01.json", {
        "request_id": req.request_id,
        "artifacts": {
            "papers.jsonl": [
                {"paper_key": "p_new", "title": "new", "authors": []},
            ],
            "query_log.jsonl": [
                {"query": "q", "site_id": "s", "result_count": 1, "at": "now"},
            ],
        },
    })
    outcome = record(rd, "search", _write_result("search", req.request_id, {}))
    assert outcome.code == RecordCode.OK
    rows = read_jsonl(rd / "papers.jsonl")
    assert [r["paper_key"] for r in rows] == ["p_new"]


def test_record_rejects_part_request_id_mismatch(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    write_json(rd / "scope.json", {"answer": "X"})
    req = prepare(rd, "search")
    write_json(rd / "provenance" / "search" / "result.parts" / "00.json", {
        "request_id": "other",
        "artifacts": {"papers.jsonl": []},
    })
    outcome = record(rd, "search", _write_result("search", req.request_id, {
        "query_log.jsonl": "x", "papers.jsonl": "y",
    }))
    assert outcome.code == RecordCode.CONTRACT_REJECTED
    assert any(f.code == "part_request_id_mismatch" for f in outcome.findings)


def test_record_rejects_unreadable_part(tmp_path: Path) -> None:
    """损坏的 result.parts 分片 → part_unreadable finding（点名真实分片），拒绝。"""
    rd = _make_run(tmp_path)
    write_json(rd / "scope.json", {"answer": "X"})
    req = prepare(rd, "search")
    bad_part = rd / "provenance" / "search" / "result.parts" / "00.json"
    bad_part.parent.mkdir(parents=True, exist_ok=True)
    bad_part.write_text("{ not valid json", encoding="utf-8")
    outcome = record(rd, "search", _write_result("search", req.request_id, {
        "query_log.jsonl": "x", "papers.jsonl": "y",
    }))
    assert outcome.code == RecordCode.CONTRACT_REJECTED
    bad = [f for f in outcome.findings if f.code == "part_unreadable"]
    assert bad
    assert "00.json" in bad[0].message


def test_record_tolerates_corrupt_receipt(tmp_path: Path) -> None:
    """损坏的 receipt.json 当作没有 receipt → 安全失败（并发覆盖），不崩溃。"""
    rd = _make_run(tmp_path)
    write_json(rd / "scope.json", {"answer": "X"})
    req = prepare(rd, "search")
    record(rd, "search", _write_result("search", req.request_id, {
        "query_log.jsonl": "a", "papers.jsonl": "b",
    }))
    (rd / "provenance" / "search" / "receipt.json").write_text(
        "{ broken", encoding="utf-8",
    )
    # 内容不同 → 无法证明是同阶段自我修订 → concurrent_overwrite 拒绝
    outcome = record(rd, "search", _write_result("search", req.request_id, {
        "query_log.jsonl": "c", "papers.jsonl": "d",
    }))
    assert outcome.ok is False
    assert outcome.code == RecordCode.CONTRACT_REJECTED
    assert any(f.code == "concurrent_overwrite" for f in outcome.findings)


def test_record_degraded_after_two_failures(tmp_path: Path) -> None:
    """evidence 阶段两次 evidence_keys_resolve fail → 降级（预算=2）。"""
    rd = _make_run(tmp_path)
    write_json(rd / "scope.json", {"answer": "X"})
    record_papers(load_run(rd), [
        {"paper_key": "p1", "title": "t", "authors": ["a"]},
    ])
    req = prepare(rd, "evidence")

    def bad_evidence(key: str) -> dict:
        return _write_result("evidence", req.request_id, {
            "evidence.jsonl": [{
                "evidence_id": "e1", "paper_key": key,
                "kind": "quote", "text": "some text",
            }],
        })

    o1 = record(rd, "evidence", bad_evidence("ghost"))
    assert o1.ok is False
    assert o1.code == RecordCode.PUBLISHED_FAILED
    # 先发布后评判：失败产物留在磁盘
    assert (rd / "evidence.jsonl").is_file()

    o2 = record(rd, "evidence", bad_evidence("ghost2"))
    assert o2.ok is False
    assert o2.code == RecordCode.DEGRADED
    meta = read_json(rd / "meta.json") or {}
    assert meta.get("status") == "completed_degraded"
    assert (rd / "provenance" / "degraded.json").is_file()


@pytest.mark.parametrize("stage", ["assemble", "scope_confirm"])
def test_record_rejects_non_llm_stage(tmp_path: Path, stage: str) -> None:
    rd = _make_run(tmp_path)
    with pytest.raises(PipelineError) as err:
        record(rd, stage, {"request_id": "x", "artifacts": {}})
    assert err.value.code == "not_llm_stage"
    # 在写 findings.json 之前就拒绝（不入库、不落盘）
    assert not (rd / "provenance" / stage / "findings.json").exists()


def test_record_rejects_empty_artifacts(tmp_path: Path) -> None:
    rd = _make_run(tmp_path)
    write_json(rd / "scope.json", {"answer": "X"})
    req = prepare(rd, "search")
    outcome = record(rd, "search", _write_result("search", req.request_id, {}))
    assert outcome.code == RecordCode.CONTRACT_REJECTED
    assert any(f.code == "empty_artifacts" for f in outcome.findings)
    assert not (rd / "papers.jsonl").exists()
    # 契约拒绝不消耗质量预算
    assert not (rd / "provenance" / "_recovery.json").exists()


@pytest.mark.parametrize("bad_outline", [
    {"title": "T", "sections": [{"id": "../evil", "title": "x"}]},  # 注入 id
    "not-json",                                                      # 非法 JSON 字符串
])
def test_record_rejects_invalid_outline_structure(tmp_path: Path, bad_outline) -> None:
    rd = _make_run(tmp_path)
    write_json(rd / "scope.json", {"answer": "X"})
    record_papers(load_run(rd), [{"paper_key": "p1", "title": "t", "authors": ["a"]}])
    (rd / "evidence.jsonl").write_text(
        '{"evidence_id": "e1", "paper_key": "p1", "kind": "quote", "text": "t"}\n',
        encoding="utf-8",
    )
    req = prepare(rd, "outline")
    outcome = record(rd, "outline", _write_result("outline", req.request_id, {
        "outline.json": bad_outline,
    }))
    assert outcome.code == RecordCode.CONTRACT_REJECTED
    assert any(f.code == "invalid_outline" for f in outcome.findings)
    assert not (rd / "outline.json").exists()


def test_degraded_findings_exclude_warn_level(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """fail 进 degraded.json，warn 只进 findings.json（R7-8）。"""
    from backend.literature.pipeline import transactions as _tx
    from backend.literature.pipeline.step_models import Finding
    from backend.literature.pipeline.validators import ValidationReport

    rd = _make_run(tmp_path)
    write_json(rd / "scope.json", {"answer": "X"})
    record_papers(load_run(rd), [{"paper_key": "p1", "title": "t", "authors": ["a"]}])
    req = prepare(rd, "evidence")

    report = ValidationReport(
        passed=(),
        warned=("evidence_coverage",),
        failed=("evidence_keys_resolve",),
        findings=(
            Finding("evidence_keys_resolve", "ghost key", ("evidence.jsonl",)),
            Finding("evidence_coverage", "low coverage", ("evidence.jsonl",)),
        ),
    )
    monkeypatch.setattr(_tx, "run_validators", lambda _rd, _stage: report)

    def res(text: str) -> dict:
        return _write_result("evidence", req.request_id, {
            "evidence.jsonl": [{
                "evidence_id": "e1", "paper_key": "p1",
                "kind": "quote", "text": text,
            }],
        })

    o1 = record(rd, "evidence", res("v1"))
    assert o1.code == RecordCode.PUBLISHED_FAILED
    findings_full = read_json(rd / "provenance" / "evidence" / "findings.json") or {}
    full_codes = {f["code"] for f in findings_full.get("findings", [])}
    assert "evidence_keys_resolve" in full_codes
    assert "evidence_coverage" in full_codes

    o2 = record(rd, "evidence", res("v2"))
    assert o2.code == RecordCode.DEGRADED
    degraded = read_json(rd / "provenance" / "degraded.json") or {}
    codes = {f["code"] for f in degraded.get("findings", [])}
    assert codes == {"evidence_keys_resolve"}


def test_record_contains_mark_degraded_failure(tmp_path: Path) -> None:
    """R7-9：预算耗尽但 meta.json 损坏 → mark_degraded 抛错被兜住，返回契约拒绝。"""
    rd = _make_run(tmp_path)
    write_json(rd / "scope.json", {"answer": "X"})
    record_papers(load_run(rd), [
        {"paper_key": "p1", "title": "t", "authors": ["a"]},
    ])
    req = prepare(rd, "evidence")

    def res(key: str) -> dict:
        return _write_result("evidence", req.request_id, {
            "evidence.jsonl": [{
                "evidence_id": "e1", "paper_key": key,
                "kind": "quote", "text": "t",
            }],
        })

    o1 = record(rd, "evidence", res("ghost"))
    assert o1.code == RecordCode.PUBLISHED_FAILED
    # 损坏 meta.json：校验器走「无法判定」fail，预算耗尽后 mark_degraded 抛错
    (rd / "meta.json").write_text("{ not valid json", encoding="utf-8")
    o2 = record(rd, "evidence", res("ghost2"))  # 不得抛异常
    assert o2.ok is False
    assert o2.code == RecordCode.CONTRACT_REJECTED
    assert any(f.code == "degrade_marking_failed" for f in o2.findings)


def test_record_rejects_conflict_without_partial_write(tmp_path: Path) -> None:
    """契约 5b 两段式：第二个目标冲突时整批拒绝，第一个目标不得被部分写入。"""
    rd = _make_run(tmp_path)
    write_json(rd / "scope.json", {"answer": "X"})
    req = prepare(rd, "search")
    # prepare 之后，第二个目标被外部写入不同内容（无 prior receipt）
    (rd / "papers.jsonl").write_text('{"existing": "external"}\n', encoding="utf-8")
    outcome = record(rd, "search", _write_result("search", req.request_id, {
        "query_log.jsonl": "x",
        "papers.jsonl": "y",
    }))
    assert outcome.ok is False
    assert outcome.code == RecordCode.CONTRACT_REJECTED
    assert any(f.code == "concurrent_overwrite" for f in outcome.findings)
    # 第一个目标无冲突，但整批拒绝 → 未被部分写入
    assert not (rd / "query_log.jsonl").exists()
    # 第二个目标保持外部内容不变
    assert (rd / "papers.jsonl").read_text(
        encoding="utf-8",
    ) == '{"existing": "external"}\n'


def test_record_validators_null_not_idempotent(tmp_path: Path) -> None:
    """receipt 的 validators 为 null（写一半崩溃）→ 不返回 IDEMPOTENT，重跑校验。"""
    rd = _make_run(tmp_path)
    write_json(rd / "scope.json", {"answer": "X"})
    req = prepare(rd, "search")
    result = _write_result("search", req.request_id, {
        "query_log.jsonl": [
            {"query": "q1", "site_id": "s", "result_count": 1, "at": "now"},
        ],
        "papers.jsonl": [
            {"paper_key": "p1", "title": "T", "authors": ["A"]},
        ],
    })
    o1 = record(rd, "search", result)
    assert o1.code == RecordCode.OK
    receipt_path = rd / "provenance" / "search" / "receipt.json"
    # 模拟「写完 published[] 后、补 validators 前崩溃」：validators 置 null
    receipt = read_json(receipt_path) or {}
    receipt["validators"] = None
    write_json(receipt_path, receipt)
    o2 = record(rd, "search", result)  # 相同内容、目标全匹配，但 validators 缺失
    assert o2.code == RecordCode.OK
    assert o2.code != RecordCode.IDEMPOTENT
    validators = (read_json(receipt_path) or {}).get("validators")
    assert isinstance(validators, dict)  # 已补写完整 receipt


def test_record_replay_of_failed_record_no_budget_consumption(
    tmp_path: Path,
) -> None:
    """5a 幂等重放上次失败结论：不再扣预算、不降级，receipt.recorded_at 不变。"""
    rd = _make_run(tmp_path)
    write_json(rd / "scope.json", {"answer": "X"})
    record_papers(load_run(rd), [
        {"paper_key": "p1", "title": "t", "authors": ["a"]},
    ])
    req = prepare(rd, "evidence")
    payload = _write_result("evidence", req.request_id, {
        "evidence.jsonl": [{
            "evidence_id": "e1", "paper_key": "ghost",
            "kind": "quote", "text": "t",
        }],
    })
    o1 = record(rd, "evidence", payload)
    assert o1.code == RecordCode.PUBLISHED_FAILED
    receipt_path = rd / "provenance" / "evidence" / "receipt.json"
    recorded_at = (read_json(receipt_path) or {}).get("recorded_at")

    o2 = record(rd, "evidence", payload)  # 相同内容 → 5a 重放
    assert o2.code == RecordCode.PUBLISHED_FAILED
    # 未再扣预算（预算仍停在 1）
    state = read_json(rd / "provenance" / "_recovery.json") or {}
    used = state.get("stages", {}).get("evidence", {}).get("used")
    assert used == 1
    # receipt 未重记
    assert (read_json(receipt_path) or {}).get("recorded_at") == recorded_at
