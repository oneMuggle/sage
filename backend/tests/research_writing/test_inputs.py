"""输入装载测试。"""

from __future__ import annotations

import json
import uuid
from unittest.mock import MagicMock

import pytest

from backend.research_writing.inputs import (
    ConflictInputError,
    InputError,
    InvalidInputError,
    NotFoundInputError,
    PassportBundle,
    UnprocessableInputError,
    _format_passport_failure,
    _resolved_under,
    load_passport,
    load_rq_brief,
)


def test_resolved_under_path_traversal():
    from pathlib import Path

    root = Path("/tmp/workspace/.sage")
    with pytest.raises(InvalidInputError, match="越界"):
        _resolved_under(root, "/etc/passwd")


def test_resolved_under_relative_traversal():
    from pathlib import Path

    root = Path("/tmp/workspace/.sage")
    with pytest.raises(InvalidInputError, match="越界"):
        _resolved_under(root, "../../../etc")


def test_load_passport_empty_dir():
    from backend.research_writing.inputs import load_passport

    with pytest.raises(InvalidInputError, match="不能为空"):
        load_passport("", "/tmp/ws")


def test_load_passport_empty_workspace():
    from backend.research_writing.inputs import load_passport

    with pytest.raises(InvalidInputError, match="不能为空"):
        load_passport("/some/path", "")


def test_load_rq_brief_empty_id():
    repo = MagicMock()
    with pytest.raises(InvalidInputError, match="不能为空"):
        load_rq_brief("", repo)


def test_load_rq_brief_invalid_uuid():
    repo = MagicMock()
    with pytest.raises(InvalidInputError, match="无效的"):
        load_rq_brief("not-a-uuid", repo)


def test_load_rq_brief_session_not_found():
    repo = MagicMock()
    repo.get.return_value = None
    with pytest.raises(NotFoundInputError, match="不存在"):
        load_rq_brief(str(uuid.uuid4()), repo)


def test_load_rq_brief_not_finalized():
    session = MagicMock()
    session.brief = None
    repo = MagicMock()
    repo.get.return_value = session

    with pytest.raises(ConflictInputError, match="尚未 finalize"):
        load_rq_brief(str(uuid.uuid4()), repo)


def test_error_hierarchy_status_codes():
    assert InputError.status_code == 422
    assert InvalidInputError.status_code == 400
    assert NotFoundInputError.status_code == 404
    assert ConflictInputError.status_code == 409
    assert UnprocessableInputError.status_code == 422


def test_input_error_is_exception():
    assert issubclass(InputError, Exception)
    assert issubclass(InvalidInputError, InputError)


def test_load_passport_includes_claims(tmp_path):
    """护照中的 claims.jsonl 随 PassportBundle 一起装载（供大纲提示词消费）。"""
    import json

    from backend.literature.passport import export_passport
    from backend.literature.run_store import create_run
    from backend.research_writing.inputs import load_passport

    workspace = tmp_path
    run_root = workspace / ".sage" / "literature_runs"
    run_root.mkdir(parents=True)
    run = create_run(
        run_root, topic="LLM 幻觉检测", site_id="test-site", run_id="run-1"
    )
    (run.run_dir / "papers.jsonl").write_text(
        json.dumps({"paper_key": "p1", "title": "Paper", "authors": []}) + "\n",
        encoding="utf-8",
    )
    (run.run_dir / "claims.jsonl").write_text(
        json.dumps(
            {
                "claim_id": "c1",
                "section": "intro",
                "text": "幻觉率随温度上升",
                "citation_keys": ["p1"],
                "verdict": "supported",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    manifest = export_passport(run, make_zip=False)

    bundle = load_passport(manifest["paths"]["dir"], str(workspace))
    assert len(bundle.papers) == 1
    assert len(bundle.claims) == 1
    assert bundle.claims[0]["verdict"] == "supported"
    assert bundle.claims[0]["text"] == "幻觉率随温度上升"


def _write_passport(tmp_path, *, papers=None, files=None, metadata=None, evidence=None):
    workspace = tmp_path / "ws"
    passport = workspace / ".sage" / "passport"
    passport.mkdir(parents=True)
    (passport / "manifest.json").write_text(
        json.dumps({"files": files or []}), encoding="utf-8"
    )
    if papers is not None:
        (passport / "papers.jsonl").write_text(papers, encoding="utf-8")
    if metadata is not None:
        (passport / "metadata_verification.json").write_text(
            json.dumps(metadata), encoding="utf-8"
        )
    if evidence is not None:
        (passport / "evidence.jsonl").write_text(evidence, encoding="utf-8")
    return workspace, passport


def test_passport_bundle_paper_keys():
    class _Paper:
        def __init__(self, key):
            self.paper_key = key

    bundle = PassportBundle(
        passport_dir="/tmp/p",
        papers=(_Paper("p1"), _Paper("p2")),
        metadata_status={},
        evidence=(),
        outline_hint=None,
    )
    assert bundle.paper_keys == ("p1", "p2")


def test_format_passport_failure_lists_details():
    message = _format_passport_failure(
        {
            "reason": "manifest 校验失败",
            "missing": ["papers.jsonl"],
            "mismatched": ["evidence.jsonl"],
        }
    )
    assert "材料护照校验失败" in message
    assert "manifest 校验失败" in message
    assert "缺失文件: papers.jsonl" in message
    assert "哈希不匹配: evidence.jsonl" in message
    assert _format_passport_failure({}) == "材料护照校验失败"


def test_load_passport_missing_directory(tmp_path):
    workspace = tmp_path / "ws"
    (workspace / ".sage").mkdir(parents=True)

    with pytest.raises(UnprocessableInputError, match="passport 目录不存在"):
        load_passport("passport", str(workspace))


def test_load_passport_hash_mismatch_rejected(tmp_path):
    workspace, _ = _write_passport(
        tmp_path,
        files=[{"path": "papers.jsonl", "sha256": "deadbeef"}],
        papers=json.dumps({"paper_key": "p1", "title": "Paper", "authors": []}) + "\n",
    )

    with pytest.raises(UnprocessableInputError, match="哈希不匹配: papers.jsonl"):
        load_passport("passport", str(workspace))


def test_load_passport_requires_papers_file(tmp_path):
    workspace, _ = _write_passport(tmp_path)

    with pytest.raises(UnprocessableInputError, match="缺少 papers.jsonl"):
        load_passport("passport", str(workspace))


def test_load_passport_rejects_invalid_paper_entry(tmp_path):
    workspace, _ = _write_passport(
        tmp_path, papers=json.dumps({"paper_key": "p1"}) + "\n"
    )

    with pytest.raises(UnprocessableInputError, match="papers.jsonl 条目非法"):
        load_passport("passport", str(workspace))


def test_load_passport_rejects_empty_papers(tmp_path):
    workspace, _ = _write_passport(tmp_path, papers="")

    with pytest.raises(UnprocessableInputError, match="文献池为空"):
        load_passport("passport", str(workspace))


def test_load_passport_reads_metadata_and_evidence(tmp_path):
    workspace, _ = _write_passport(
        tmp_path,
        papers=json.dumps({"paper_key": "p1", "title": "Paper", "authors": []}) + "\n",
        metadata={
            "items": [
                {"paper_key": "p1", "status": "verified"},
                {"paper_key": "p2"},
                {"status": "ignored"},
                "skip",
            ]
        },
        evidence=json.dumps({"evidence_id": "e1"}) + "\n" + json.dumps("plain") + "\n",
    )

    bundle = load_passport("passport", str(workspace))
    assert bundle.paper_keys == ("p1",)
    assert bundle.metadata_status == {"p1": "verified", "p2": "unverified"}
    assert len(bundle.evidence) == 1
    assert bundle.evidence[0]["evidence_id"] == "e1"
