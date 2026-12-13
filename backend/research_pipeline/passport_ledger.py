"""流水线护照的 reset-boundary 账本内核（纯函数）。

对标 ARS v3.6.3 ``passport_as_reset_boundary`` 协议，sage 适配要点：

- 边界条目（``kind=boundary``）在 FULL/MANDATORY 检查点导出护照时追加，
  携带 ``hash``（链式哈希前 12 位小写十六进制）。
- 续接条目（``kind=resume``）在消费边界时追加，携带 ``consumes_hash``；
  **不参与**边界哈希计算，只记录审计轨迹。
- 边界哈希 = SHA-256(前序全部 boundary 条目 + 新条目占位符形态的
  canonical JSON，逐条 LF 结尾) 的前 12 位；占位符固定 ``000000000000``。
- canonical 序列化 = ``sort_keys=True`` + 紧凑分隔符 + UTF-8；
  账本条目仅限 str/int/bool/None/list/dict，**禁止 float**
  （规避 RFC 8785 数值表示分歧）。

全部函数为纯函数：输入账本元组，返回新账本元组，不修改入参。
持久化与并发控制在 ``passport_store.py``（SQLite BEGIN IMMEDIATE）。
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, Mapping, Optional, Sequence, Tuple

PLACEHOLDER_HASH = "000000000000"
HASH_HEX_LEN = 12
KIND_BOUNDARY = "boundary"
KIND_RESUME = "resume"


class LedgerError(ValueError):
    """账本结构或协议违规（调用方映射为 400/409）。"""


def _reject_floats(value: Any) -> None:
    if isinstance(value, float):
        raise LedgerError("账本条目禁止 float 数值（使用 int/str 表示测量值）")
    if isinstance(value, dict):
        for item in value.values():
            _reject_floats(item)
    elif isinstance(value, (list, tuple)):  # noqa: UP038 - Py3.8 win7 LTS
        for item in value:
            _reject_floats(item)


def canonical_json_bytes(obj: Any) -> bytes:
    """RFC 8785 风格 canonical JSON（sort_keys + 紧凑分隔符 + UTF-8）。"""
    _reject_floats(obj)
    try:
        text = json.dumps(
            obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        )
    except TypeError as exc:
        raise LedgerError(f"账本条目包含不可序列化类型: {exc}") from exc
    return text.encode("utf-8")


def compute_boundary_hash(
    prior_entries: Sequence[Mapping[str, Any]],
    new_entry: Mapping[str, Any],
) -> str:
    """计算新边界条目的链式哈希（前序条目必须以 LF 逐条结尾）。"""
    payload = b"".join(
        canonical_json_bytes(dict(entry)) + b"\n" for entry in prior_entries
    )
    placeholder_entry = dict(new_entry)
    placeholder_entry["hash"] = PLACEHOLDER_HASH
    payload += canonical_json_bytes(placeholder_entry) + b"\n"
    return hashlib.sha256(payload).hexdigest()[:HASH_HEX_LEN]


def _boundary_entries(
    entries: Sequence[Mapping[str, Any]],
) -> Tuple[Dict[str, Any], ...]:
    return tuple(
        dict(entry) for entry in entries if entry.get("kind") == KIND_BOUNDARY
    )


def _ledger_project_id(
    entries: Sequence[Mapping[str, Any]],
) -> Optional[str]:
    for entry in entries:
        project_id = entry.get("project_id")
        if isinstance(project_id, str) and project_id:
            return project_id
    return None


def append_boundary_entry(
    entries: Sequence[Mapping[str, Any]],
    fields: Mapping[str, Any],
) -> Tuple[Dict[str, Any], ...]:
    """追加一条 boundary 条目并写入最终哈希。

    ``fields`` 是不含 ``kind``/``hash`` 的条目字段（project_id、stage、
    next、snapshot_digest、generated_at、session_marker 等）。
    """
    if "hash" in fields:
        raise LedgerError("boundary 字段不得自带 hash")
    if fields.get("kind", KIND_BOUNDARY) != KIND_BOUNDARY:
        raise LedgerError(f"boundary 字段 kind 非法: {fields.get('kind')!r}")
    ledger = tuple(dict(entry) for entry in entries)
    project_id = _ledger_project_id(ledger)
    incoming = fields.get("project_id")
    if project_id is not None and incoming != project_id:
        raise LedgerError(
            f"账本属于项目 {project_id}，不能追加项目 {incoming} 的条目"
        )
    entry: Dict[str, Any] = {"kind": KIND_BOUNDARY}
    entry.update({k: v for k, v in fields.items() if k != "kind"})
    entry["hash"] = compute_boundary_hash(_boundary_entries(ledger), entry)
    return ledger + (entry,)


def resume_entry_fields(
    *,
    project_id: str,
    consumes_hash: str,
    stage: str,
    generated_at: str,
    session_marker: str,
    user_note: Optional[str] = None,
) -> Dict[str, Any]:
    """构造一条 resume 条目的字段（未写入账本）。"""
    return {
        "kind": KIND_RESUME,
        "project_id": project_id,
        "consumes_hash": consumes_hash,
        "stage": stage,
        "generated_at": generated_at,
        "session_marker": session_marker,
        "user_note": user_note,
    }


def append_resume_entry(
    entries: Sequence[Mapping[str, Any]],
    **resume_fields: Any,
) -> Tuple[Dict[str, Any], ...]:
    """追加一条 resume 条目（消费边界）。

    Raises
    ------
    LedgerError
        账本已损坏、目标边界不存在、或边界已被消费（双续接拒绝）。
    """
    issues = verify_ledger(entries)
    if issues:
        raise LedgerError("账本校验失败，拒绝续接: " + "; ".join(issues))
    consumes_hash = resume_fields.get("consumes_hash")
    if find_boundary(entries, str(consumes_hash)) is None:
        raise LedgerError(f"账本中不存在边界 {consumes_hash}")
    if is_boundary_consumed(entries, str(consumes_hash)):
        raise LedgerError(f"边界 {consumes_hash} 已被续接，禁止双续接")
    entry = resume_entry_fields(**resume_fields)
    ledger_project_id = _ledger_project_id(entries)
    if ledger_project_id is not None and entry["project_id"] != ledger_project_id:
        raise LedgerError(
            f"账本属于项目 {ledger_project_id}，不能续接项目 {entry['project_id']}"
        )
    return tuple(dict(item) for item in entries) + (entry,)


def find_boundary(
    entries: Sequence[Mapping[str, Any]], boundary_hash: str
) -> Optional[Dict[str, Any]]:
    for entry in entries:
        if entry.get("kind") == KIND_BOUNDARY and entry.get("hash") == boundary_hash:
            return dict(entry)
    return None


def is_boundary_consumed(
    entries: Sequence[Mapping[str, Any]], boundary_hash: str
) -> bool:
    return any(
        entry.get("kind") == KIND_RESUME
        and entry.get("consumes_hash") == boundary_hash
        for entry in entries
    )


def awaiting_resume(
    entries: Sequence[Mapping[str, Any]],
) -> Tuple[str, ...]:
    """按账本顺序返回尚未被续接消费的边界哈希。"""
    consumed = {
        entry.get("consumes_hash")
        for entry in entries
        if entry.get("kind") == KIND_RESUME
    }
    return tuple(
        str(entry.get("hash"))
        for entry in entries
        if entry.get("kind") == KIND_BOUNDARY
        and entry.get("hash") not in consumed
    )


def verify_ledger(entries: Sequence[Mapping[str, Any]]) -> list:
    """校验账本链完整性，返回问题清单（空列表 = 健康）。"""
    issues: list = []
    boundaries: list = []
    project_id: Optional[str] = None
    consumed: set = set()
    for index, raw in enumerate(entries):
        if not isinstance(raw, Mapping):
            issues.append(f"条目 {index} 不是对象")
            continue
        entry = dict(raw)
        try:
            canonical_json_bytes(entry)
        except LedgerError as exc:
            issues.append(f"条目 {index} 序列化失败: {exc}")
            continue
        kind = entry.get("kind")
        entry_project = entry.get("project_id")
        if project_id is None and isinstance(entry_project, str):
            project_id = entry_project
        elif entry_project != project_id:
            issues.append(
                f"条目 {index} project_id 不一致: {entry_project} != {project_id}"
            )
        if kind == KIND_BOUNDARY:
            expected = compute_boundary_hash(
                boundaries, {k: v for k, v in entry.items() if k != "hash"}
            )
            if entry.get("hash") != expected:
                issues.append(
                    f"条目 {index} hash 校验失败: 期望 {expected}，"
                    f"实际 {entry.get('hash')}"
                )
            boundaries.append(entry)
        elif kind == KIND_RESUME:
            consumes_hash = entry.get("consumes_hash")
            known = {boundary.get("hash") for boundary in boundaries}
            if consumes_hash not in known:
                issues.append(
                    f"条目 {index} consumes_hash 指向不存在的边界: {consumes_hash}"
                )
            if consumes_hash in consumed:
                issues.append(f"条目 {index} 重复消费边界 {consumes_hash}")
            if isinstance(consumes_hash, str):
                consumed.add(consumes_hash)
        else:
            issues.append(f"条目 {index} kind 非法: {kind!r}")
    return issues


__all__ = [
    "HASH_HEX_LEN",
    "KIND_BOUNDARY",
    "KIND_RESUME",
    "PLACEHOLDER_HASH",
    "LedgerError",
    "append_boundary_entry",
    "append_resume_entry",
    "awaiting_resume",
    "canonical_json_bytes",
    "compute_boundary_hash",
    "find_boundary",
    "is_boundary_consumed",
    "resume_entry_fields",
    "verify_ledger",
]
