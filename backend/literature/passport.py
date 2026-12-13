"""M4 材料护照（Material Passport）：把运行目录打包成可移植、可校验的导出。

产物结构::

    <run>/export/passport/
        manifest.json     # schema 版本 + 文件哈希清单 + 计数 + 完整性摘要
        README.md         # 人类可读摘要
        papers.jsonl
        evidence.jsonl
        claims.jsonl
        draft.md
        outline.json（若存在）
        verification.json / metadata_verification.json / ledger.json /
        access_verification.json / integrity_gate.json（若存在）
        rubric_review.json / references.json / papers.bib / final.md（若存在）

``manifest.json`` 记录每个文件的 sha256 与字节数，``verify_passport`` 可据此
校验护照在传输 / 分发后是否被改动或缺失。

不并入流水线 ``EXPORT_ARTIFACTS`` 契约：护照是独立交付物，由 CLI 按需生成。
"""

from __future__ import annotations

import hashlib
import shutil
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .corpus import (
    build_claim_audit,
    build_corpus_entries,
    build_experiment_provenance,
    read_scope_answer,
)
from .run_store import LiteratureRun, read_json, read_jsonl, write_json

PASSPORT_SCHEMA_VERSION = "2"
PASSPORT_DIRNAME = "passport"
MANIFEST_NAME = "manifest.json"
README_NAME = "README.md"

# (源文件相对 run 目录路径, 护照内文件名)
_PASSPORT_SOURCES: Tuple[Tuple[str, str], ...] = (
    ("papers.jsonl", "papers.jsonl"),
    ("evidence.jsonl", "evidence.jsonl"),
    ("claims.jsonl", "claims.jsonl"),
    ("query_log.jsonl", "query_log.jsonl"),
    ("outline.json", "outline.json"),
    ("draft.md", "draft.md"),
    ("verification.json", "verification.json"),
    ("metadata_verification.json", "metadata_verification.json"),
    ("access_verification.json", "access_verification.json"),
    ("ledger.json", "ledger.json"),
    ("integrity_gate.json", "integrity_gate.json"),
    ("export/rubric_review.json", "rubric_review.json"),
    ("export/references.json", "references.json"),
    ("export/papers.bib", "papers.bib"),
    ("export/final.md", "final.md"),
)


@dataclass(frozen=True)
class PassportFile:
    path: str
    sha256: str
    bytes: int

    def to_dict(self) -> Dict[str, Any]:
        return {"path": self.path, "sha256": self.sha256, "bytes": self.bytes}


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _count_lines(path: Path) -> int:
    if not path.is_file():
        return 0
    return sum(1 for line in path.read_text(encoding="utf-8").splitlines() if line.strip())


def _integrity_summary(run_dir: Path) -> Dict[str, Any]:
    try:
        raw = read_json(run_dir / "integrity_gate.json", default=None)
    except (OSError, ValueError):
        raw = None
    if not isinstance(raw, dict):
        return {"available": False, "ok": None, "error_count": 0, "warning_count": 0}
    return {
        "available": True,
        "ok": bool(raw.get("ok")),
        "error_count": int(raw.get("error_count") or 0),
        "warning_count": int(raw.get("warning_count") or 0),
    }


def _render_readme(manifest: Dict[str, Any]) -> str:
    counts = manifest.get("counts") or {}
    integrity = manifest.get("integrity") or {}
    corpus = manifest.get("literature_corpus") or []
    provenance = manifest.get("experiment_provenance") or []
    claim_audit = manifest.get("claim_audit_results") or []
    lines = [
        f"# 材料护照：{manifest.get('topic') or '(无主题)'}",
        "",
        f"- 运行 ID：`{manifest.get('run_id')}`",
        f"- 检索站点：`{manifest.get('site_id')}`",
        f"- 生成时间：{manifest.get('generated_at')}",
        f"- Schema 版本：{manifest.get('schema_version')}",
        "",
        "## 材料计数",
        "",
        f"- 文献：{counts.get('papers', 0)}",
        f"- 证据：{counts.get('evidence', 0)}",
        f"- Claims：{counts.get('claims', 0)}",
        f"- 检索记录：{counts.get('queries', 0)}",
        "",
        "## 完整性门禁",
        "",
    ]
    if not integrity.get("available"):
        lines.append("- 未运行（缺少 integrity_gate.json）")
    else:
        status = "通过" if integrity.get("ok") else "未通过"
        lines.append(f"- 结论：{status}")
        lines.append(f"- error：{integrity.get('error_count', 0)}")
        lines.append(f"- warning：{integrity.get('warning_count', 0)}")
    lines += [
        "",
        "## 证据累积区（v2）",
        "",
        f"- 语料条目：{len(corpus)}",
        f"- 实验溯源产物：{len(provenance)}",
        f"- claim 审计条目：{len(claim_audit)}",
    ]
    if claim_audit:
        graded = sum(1 for item in claim_audit if item.get("semantic_graded"))
        contradicted = sum(
            1 for item in claim_audit if item.get("support_level") == "contradicted"
        )
        lines.append(f"- 已做语义分级：{graded}/{len(claim_audit)}")
        lines.append(f"- 与引文方向相反：{contradicted}")
    lines += ["", "## 文件清单", ""]
    for item in manifest.get("files") or []:
        lines.append(f"- `{item['path']}`（{item['bytes']} B, sha256 `{item['sha256'][:12]}…`）")
    lines += [
        "",
        "> 使用 `python -m backend.literature.cli verify-passport --path <dir>` 校验哈希。",
        "",
    ]
    return "\n".join(lines)


def export_passport(
    run: LiteratureRun, *, output_dir: Optional[Path] = None, make_zip: bool = True
) -> Dict[str, Any]:
    """把运行目录打包为护照目录（可选附带 zip）。返回 manifest。"""
    run_dir = run.run_dir
    target = Path(output_dir) if output_dir else run_dir / "export" / PASSPORT_DIRNAME
    if target.exists():
        shutil.rmtree(target)
    target.mkdir(parents=True)

    files: List[PassportFile] = []
    for source_rel, name in _PASSPORT_SOURCES:
        source = run_dir / source_rel
        if not source.is_file():
            continue
        destination = target / name
        shutil.copyfile(source, destination)
        files.append(
            PassportFile(path=name, sha256=_sha256(destination), bytes=destination.stat().st_size)
        )

    manifest: Dict[str, Any] = {
        "schema_version": PASSPORT_SCHEMA_VERSION,
        "generated_at": datetime.now(timezone.utc).isoformat(),  # noqa: UP017 — py38 兼容
        "run_id": run.run_id,
        "topic": run.topic,
        "site_id": run.site_id,
        "created_at": run.created_at,
        "counts": {
            "papers": _count_lines(run_dir / "papers.jsonl"),
            "evidence": _count_lines(run_dir / "evidence.jsonl"),
            "claims": _count_lines(run_dir / "claims.jsonl"),
            "queries": _count_lines(run_dir / "query_log.jsonl"),
        },
        "integrity": _integrity_summary(run_dir),
        "literature_corpus": build_corpus_entries(
            read_jsonl(run_dir / "papers.jsonl"),
            read_jsonl(run_dir / "query_log.jsonl"),
            inclusion_criterion=read_scope_answer(run_dir),
        ),
        "experiment_provenance": build_experiment_provenance(run_dir),
        "claim_audit_results": build_claim_audit(
            read_jsonl(run_dir / "claims.jsonl"),
            read_jsonl(run_dir / "evidence.jsonl"),
        ),
        "files": [item.to_dict() for item in files],
    }
    write_json(target / MANIFEST_NAME, manifest)

    readme = target / README_NAME
    readme.write_text(_render_readme(manifest), encoding="utf-8")
    files.append(
        PassportFile(path=README_NAME, sha256=_sha256(readme), bytes=readme.stat().st_size)
    )
    # README 生成后回填清单并回写，保证 manifest 与实际文件一致。
    manifest["files"] = [item.to_dict() for item in files]
    write_json(target / MANIFEST_NAME, manifest)

    manifest["paths"] = {"dir": str(target)}
    if make_zip:
        zip_path = target.parent / (target.name + ".zip")
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as archive:
            for item in sorted(target.rglob("*")):
                if item.is_file():
                    archive.write(item, item.relative_to(target).as_posix())
        manifest["paths"]["zip"] = str(zip_path)
    return manifest


def _safe_relative(name: str) -> Optional[Path]:
    candidate = Path(name)
    if candidate.is_absolute() or ".." in candidate.parts or not candidate.parts:
        return None
    return candidate


def verify_passport(passport_dir: Path) -> Dict[str, Any]:
    """按 manifest 校验护照文件哈希；返回缺失 / 篡改清单。"""
    passport_dir = Path(passport_dir)
    manifest_path = passport_dir / MANIFEST_NAME
    try:
        manifest = read_json(manifest_path, default=None)
    except (OSError, ValueError) as exc:
        return {"ok": False, "reason": f"manifest 无法解析: {exc}", "missing": [], "mismatched": []}
    if not isinstance(manifest, dict):
        return {"ok": False, "reason": "缺少 manifest.json", "missing": [], "mismatched": []}

    missing: List[str] = []
    mismatched: List[str] = []
    for item in manifest.get("files") or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("path") or "")
        relative = _safe_relative(name)
        if relative is None:
            mismatched.append(name)
            continue
        target = passport_dir / relative
        if not target.is_file():
            missing.append(name)
            continue
        if _sha256(target) != item.get("sha256"):
            mismatched.append(name)

    return {
        "ok": not missing and not mismatched,
        "missing": missing,
        "mismatched": mismatched,
        "checked": len(manifest.get("files") or []),
    }


def list_passport_files(passport_dir: Path) -> Sequence[PassportFile]:
    manifest = read_json(Path(passport_dir) / MANIFEST_NAME, default=None)
    if not isinstance(manifest, dict):
        return []
    result: List[PassportFile] = []
    for item in manifest.get("files") or []:
        if not isinstance(item, dict):
            continue
        result.append(
            PassportFile(
                path=str(item.get("path") or ""),
                sha256=str(item.get("sha256") or ""),
                bytes=int(item.get("bytes") or 0),
            )
        )
    return result


__all__ = [
    "MANIFEST_NAME",
    "PASSPORT_SCHEMA_VERSION",
    "PassportFile",
    "export_passport",
    "list_passport_files",
    "verify_passport",
]
