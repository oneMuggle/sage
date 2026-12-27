"""流水线护照快照：构建 / 读写 / 核验（纯函数为主）。

护照文件是**可移植快照**：不复制产物文件，按 ``path`` + ``sha256`` 引用，
并内嵌冻结的 reset-boundary 账本副本。结构：

- ``schema_version`` / ``kernel``（``sage-pipeline-passport``）
- ``project_id`` / ``generated_at``（ISO-8601）
- ``snapshot``：阶段状态 + checkpoint 列表 + 产物引用列表 +
  ``snapshot_digest`` 绑定（64 位十六进制 sha256）
- ``reset_boundary``：边界与续接条目列表（哈希链见 ``passport_ledger``）

续接时产物核验为**建议性**三态（verified / stale / unverified），
不阻塞恢复；状态一致性由 router 层（force 守卫）把关。
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from pathlib import Path
from typing import Any, Dict, List, Mapping, Sequence, Union

from .artifacts import ArtifactRecord
from .models import PipelineState
from .passport_ledger import canonical_json_bytes, verify_ledger

logger = logging.getLogger(__name__)

SNAPSHOT_SCHEMA_VERSION = "1"
PASSPORT_KERNEL = "sage-pipeline-passport"
PASSPORT_MAX_BYTES = 5 * 1024 * 1024
_SEGMENT_RE = re.compile(r"[^A-Za-z0-9_-]")


class PassportError(ValueError):
    """护照文件无效（调用方映射为 400）。"""


def snapshot_digest(snapshot: Mapping[str, Any]) -> str:
    """快照摘要 = canonical JSON 的 sha256（64 位十六进制）。"""
    return hashlib.sha256(canonical_json_bytes(dict(snapshot))).hexdigest()


def build_pipeline_snapshot(
    state: PipelineState,
    artifacts: Sequence[ArtifactRecord],
) -> Dict[str, Any]:
    """由当前状态与产物链构建可移植快照（dict，JSON 安全）。"""
    data = state.to_dict()
    return {
        "project_id": data["project_id"],
        "current_stage": data["current_stage"],
        "status": data["status"],
        "revision_round": data["revision_round"],
        "max_revision_rounds": data["max_revision_rounds"],
        "auto_advance": data["auto_advance"],
        "checkpoints": list(data["checkpoints"]),
        "artifacts": [artifact.to_dict() for artifact in artifacts],
        "created_at": data["created_at"],
        "updated_at": data["updated_at"],
    }


def build_passport(
    *,
    snapshot: Mapping[str, Any],
    ledger_entries: Sequence[Mapping[str, Any]],
    generated_at: str,
) -> Dict[str, Any]:
    """组装护照文档（文件名由调用方按边界哈希决定）。"""
    return {
        "schema_version": SNAPSHOT_SCHEMA_VERSION,
        "kernel": PASSPORT_KERNEL,
        "project_id": snapshot["project_id"],
        "generated_at": generated_at,
        "snapshot": dict(snapshot),
        "reset_boundary": [dict(entry) for entry in ledger_entries],
    }


def safe_project_segment(project_id: str) -> str:
    """把 project_id 清洗为安全的单路径段（防止 ``..``/分隔符注入）。"""
    segment = _SEGMENT_RE.sub("_", project_id or "")
    return segment or "_"


def write_passport(
    passport: Mapping[str, Any],
    target_dir: Union[str, Path],
    boundary_hash: str,
) -> Path:
    """把护照写到 ``<target_dir>/passport-<hash>.json``，返回文件路径。"""
    directory = Path(target_dir)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"passport-{safe_project_segment(boundary_hash)}.json"
    text = json.dumps(passport, ensure_ascii=False, indent=2)
    path.write_text(text, encoding="utf-8")
    return path


def load_passport(path: Union[str, Path]) -> Dict[str, Any]:
    """读取并校验护照文件。

    校验项：大小上限（5MB）/ JSON 可解析 / kernel 与 schema 版本 /
    snapshot 结构 / 账本链完整性。

    Raises
    ------
    PassportError
        文件缺失、超限、格式非法或账本被篡改。
    """
    file_path = Path(path)
    if not file_path.is_file():
        raise PassportError(f"护照文件不存在: {file_path}")
    size = file_path.stat().st_size
    if size > PASSPORT_MAX_BYTES:
        raise PassportError(
            f"护照文件超过 {PASSPORT_MAX_BYTES} 字节上限（实际 {size}）"
        )
    try:
        data = json.loads(file_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise PassportError(f"护照文件无法解析: {exc}") from exc
    if not isinstance(data, dict):
        raise PassportError("护照文件根节点必须是对象")
    _validate_passport_structure(data)
    entries = data["reset_boundary"]
    issues = verify_ledger(entries)
    if issues:
        raise PassportError("护照账本校验失败: " + "; ".join(issues))
    return data


def _validate_passport_structure(data: Mapping[str, Any]) -> None:
    if data.get("kernel") != PASSPORT_KERNEL:
        raise PassportError(f"kernel 非法: {data.get('kernel')!r}")
    if data.get("schema_version") != SNAPSHOT_SCHEMA_VERSION:
        raise PassportError(
            f"schema_version 不支持: {data.get('schema_version')!r}"
        )
    project_id = data.get("project_id")
    if not isinstance(project_id, str) or not project_id:
        raise PassportError("project_id 缺失或非法")
    if not isinstance(data.get("generated_at"), str):
        raise PassportError("generated_at 缺失或非法")
    snapshot = data.get("snapshot")
    if not isinstance(snapshot, dict):
        raise PassportError("snapshot 缺失或非法")
    required = (
        "project_id",
        "current_stage",
        "status",
        "revision_round",
        "checkpoints",
        "artifacts",
        "created_at",
        "updated_at",
    )
    missing = [key for key in required if key not in snapshot]
    if missing:
        raise PassportError(f"snapshot 缺少字段: {', '.join(missing)}")
    if snapshot["project_id"] != project_id:
        raise PassportError("snapshot.project_id 与护照 project_id 不一致")
    if not isinstance(snapshot["checkpoints"], list):
        raise PassportError("snapshot.checkpoints 必须是列表")
    if not isinstance(snapshot["artifacts"], list):
        raise PassportError("snapshot.artifacts 必须是列表")
    entries = data.get("reset_boundary")
    if not isinstance(entries, list) or not entries:
        raise PassportError("reset_boundary 缺失或为空")


def verify_snapshot_digest(
    passport: Mapping[str, Any], boundary_entry: Mapping[str, Any]
) -> bool:
    """校验快照内容与边界条目绑定的 ``snapshot_digest`` 一致。"""
    expected = boundary_entry.get("snapshot_digest")
    return expected == snapshot_digest(dict(passport["snapshot"]))


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_artifacts(snapshot: Mapping[str, Any]) -> Dict[str, Any]:
    """建议性产物核验：返回三态与明细（不阻塞续接）。

    - ``stale``：引用文件缺失或哈希不符（产物已漂移）
    - ``unverified``：无路径或无哈希，且无漂移
    - ``verified``：全部可核验（目录按存在性通过；无产物视为通过）
    """
    checked = 0
    unverified: List[str] = []
    missing: List[str] = []
    mismatched: List[str] = []
    for artifact in snapshot.get("artifacts") or []:
        if not isinstance(artifact, dict):
            continue
        identifier = str(artifact.get("id") or artifact.get("path") or "?")
        raw_path = artifact.get("path")
        if not raw_path:
            unverified.append(identifier)
            continue
        path = Path(str(raw_path))
        if not path.exists():
            missing.append(identifier)
            continue
        if path.is_dir():
            checked += 1
            continue
        expected = artifact.get("sha256")
        if not expected:
            unverified.append(identifier)
            continue
        try:
            actual = _sha256_file(path)
        except OSError as exc:
            logger.warning("读取产物失败，按漂移处理: %s (%s)", path, exc)
            mismatched.append(identifier)
            continue
        if actual != expected:
            mismatched.append(identifier)
        else:
            checked += 1
    if missing or mismatched:
        status = "stale"
    elif unverified:
        status = "unverified"
    else:
        status = "verified"
    return {
        "status": status,
        "artifact_count": len(snapshot.get("artifacts") or []),
        "checked": checked,
        "unverified": unverified,
        "missing": missing,
        "mismatched": mismatched,
    }


__all__ = [
    "PASSPORT_KERNEL",
    "PASSPORT_MAX_BYTES",
    "SNAPSHOT_SCHEMA_VERSION",
    "PassportError",
    "build_passport",
    "build_pipeline_snapshot",
    "load_passport",
    "safe_project_segment",
    "snapshot_digest",
    "verify_artifacts",
    "verify_snapshot_digest",
    "write_passport",
]
