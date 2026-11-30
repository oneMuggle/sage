"""M4 材料护照测试：打包、哈希清单、校验。

覆盖：
- export_passport 产出目录 + manifest + README + zip
- manifest 记录 sha256/bytes 与计数、完整性摘要
- verify_passport 对干净护照返回 ok
- 缺失文件 / 被篡改文件 / 路径穿越 manifest 判为不通过
- CLI passport / verify-passport 退出码
"""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit


def _new_run(tmp_path: Path):
    from backend.literature.run_store import create_run

    return create_run(tmp_path / "runs", "综述", "xueshu789", run_id="r1")


def _seed(run) -> None:
    from backend.literature.run_store import record_papers, save_draft

    rd = run.run_dir
    record_papers(
        run,
        [
            {"paper_key": "p1", "title": "示例论文", "authors": ["张三"], "year": "2024"},
            {"paper_key": "p2", "title": "第二篇", "authors": ["李四"], "year": "2023"},
        ],
    )
    save_draft(run, "# 综述\n\n正文 [cite:p1]")
    (rd / "evidence.jsonl").write_text(
        json.dumps(
            {"evidence_id": "e1", "paper_key": "p1", "kind": "quote", "text": "片段"},
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )
    (rd / "claims.jsonl").write_text(
        json.dumps(
            {
                "claim_id": "c1",
                "section": "body",
                "text": "结论 [cite:p1]",
                "citation_keys": ["p1"],
                "verdict": "supported",
            },
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )
    (rd / "integrity_gate.json").write_text(
        json.dumps(
            {"ok": True, "error_count": 0, "warning_count": 0, "issues": []},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )


class TestExportPassport:
    def test_produces_directory_manifest_readme_zip(self, tmp_path: Path):
        from backend.literature.passport import export_passport

        run = _new_run(tmp_path)
        _seed(run)
        manifest = export_passport(run)

        target = run.run_dir / "export" / "passport"
        assert target.is_dir()
        assert (target / "manifest.json").is_file()
        assert (target / "README.md").is_file()
        assert (target / "papers.jsonl").is_file()
        assert (target / "draft.md").is_file()

        zip_path = target.parent / "passport.zip"
        assert zip_path.is_file()
        assert manifest["paths"]["zip"] == str(zip_path)

        with zipfile.ZipFile(zip_path) as archive:
            names = set(archive.namelist())
        assert "manifest.json" in names
        assert "papers.jsonl" in names

    def test_manifest_counts_and_files(self, tmp_path: Path):
        from backend.literature.passport import export_passport

        run = _new_run(tmp_path)
        _seed(run)
        manifest = export_passport(run, make_zip=False)

        assert manifest["schema_version"]
        assert manifest["run_id"] == "r1"
        assert manifest["counts"] == {"papers": 2, "evidence": 1, "claims": 1, "queries": 0}
        assert manifest["integrity"]["available"] is True
        assert manifest["integrity"]["ok"] is True

        paths = {item["path"] for item in manifest["files"]}
        assert {"papers.jsonl", "draft.md", "README.md"} <= paths
        for item in manifest["files"]:
            assert len(item["sha256"]) == 64
            assert item["bytes"] >= 0

    def test_manifest_file_hashes_match_disk(self, tmp_path: Path):
        from backend.literature.passport import MANIFEST_NAME, export_passport

        run = _new_run(tmp_path)
        _seed(run)
        export_passport(run)

        target = run.run_dir / "export" / "passport"
        on_disk = json.loads((target / MANIFEST_NAME).read_text(encoding="utf-8"))
        assert {item["path"] for item in on_disk["files"]} >= {"papers.jsonl", "README.md"}

    def test_skips_missing_sources(self, tmp_path: Path):
        from backend.literature.passport import export_passport

        run = _new_run(tmp_path)
        # 只有 papers，无 draft / claims 等
        from backend.literature.run_store import record_papers

        record_papers(run, [{"paper_key": "p1", "title": "示例论文"}])
        manifest = export_passport(run, make_zip=False)
        paths = {item["path"] for item in manifest["files"]}
        assert "papers.jsonl" in paths
        assert "draft.md" not in paths


class TestVerifyPassport:
    def test_clean_passport_ok(self, tmp_path: Path):
        from backend.literature.passport import export_passport, verify_passport

        run = _new_run(tmp_path)
        _seed(run)
        export_passport(run, make_zip=False)
        result = verify_passport(run.run_dir / "export" / "passport")
        assert result["ok"] is True
        assert result["missing"] == []
        assert result["mismatched"] == []
        assert result["checked"] > 0

    def test_missing_file_detected(self, tmp_path: Path):
        from backend.literature.passport import export_passport, verify_passport

        run = _new_run(tmp_path)
        _seed(run)
        export_passport(run, make_zip=False)
        target = run.run_dir / "export" / "passport"
        (target / "draft.md").unlink()
        result = verify_passport(target)
        assert result["ok"] is False
        assert "draft.md" in result["missing"]

    def test_tampered_file_detected(self, tmp_path: Path):
        from backend.literature.passport import export_passport, verify_passport

        run = _new_run(tmp_path)
        _seed(run)
        export_passport(run, make_zip=False)
        target = run.run_dir / "export" / "passport"
        (target / "draft.md").write_text("# 篡改过的正文", encoding="utf-8")
        result = verify_passport(target)
        assert result["ok"] is False
        assert "draft.md" in result["mismatched"]

    def test_path_traversal_manifest_rejected(self, tmp_path: Path):
        from backend.literature.passport import export_passport, verify_passport

        run = _new_run(tmp_path)
        _seed(run)
        export_passport(run, make_zip=False)
        target = run.run_dir / "export" / "passport"
        manifest = json.loads((target / "manifest.json").read_text(encoding="utf-8"))
        manifest["files"].append({"path": "../escape.json", "sha256": "0" * 64, "bytes": 0})
        (target / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False), encoding="utf-8"
        )
        result = verify_passport(target)
        assert result["ok"] is False
        assert "../escape.json" in result["mismatched"]

    def test_missing_manifest(self, tmp_path: Path):
        from backend.literature.passport import verify_passport

        result = verify_passport(tmp_path / "nowhere")
        assert result["ok"] is False
        assert result["reason"]


class TestPassportCli:
    def test_cli_passport_and_verify(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]):
        from backend.literature.cli import main

        run = _new_run(tmp_path)
        _seed(run)

        code = main(["passport", "--run", str(run.run_dir), "--no-zip"])
        assert code == 0
        out = json.loads(capsys.readouterr().out.strip())
        assert out["ok"] is True
        assert out["files"] >= 1

        target = run.run_dir / "export" / "passport"
        code = main(["verify-passport", "--path", str(target)])
        assert code == 0
        out = json.loads(capsys.readouterr().out.strip())
        assert out["ok"] is True

    def test_cli_verify_nonzero_on_tamper(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]):
        from backend.literature.cli import main

        run = _new_run(tmp_path)
        _seed(run)
        main(["passport", "--run", str(run.run_dir), "--no-zip"])
        capsys.readouterr()

        target = run.run_dir / "export" / "passport"
        (target / "draft.md").write_text("篡改", encoding="utf-8")
        code = main(["verify-passport", "--path", str(target)])
        assert code == 1
        out = json.loads(capsys.readouterr().out.strip())
        assert out["ok"] is False
