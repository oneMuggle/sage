# ruff: noqa: UP006, UP007, UP035, UP045
"""软著材料 —— 服务编排（service）。

围栏与输出安全（对照计划 §3.5）：

- ``workspace_path`` 经 ``office.storage.validate_workspace`` 校验为存在目录；
- ``sub_dir`` 与输出目录经 ``office.path_safety.resolve_within`` 锁定在工作区内，
  输出目录默认 ``<workspace>/soft_copyright/``；
- 输出文件名经 ``validate_supported_filename(..., OfficeDocType.WORD)`` 口径；
- 目标文件已存在时必须显式 ``overwrite=True``，否则抛
  ``OutputTargetExistsError``；
- 先写同目录临时文件再 ``os.replace`` 原子落盘，失败清理临时文件。
"""
from __future__ import annotations

import os
import re
import tempfile
from contextlib import suppress
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from backend.office.errors import OfficePathError
from backend.office.models import OfficeDocType
from backend.office.path_safety import resolve_within, validate_supported_filename
from backend.office.storage import validate_workspace

from .docx_manual import manual_filename, manual_header_text, write_manual_document
from .docx_source import compose_full_name, source_filename, write_source_docx
from .listing_planner import (
    DEFAULT_LINES_PER_PAGE,
    DEFAULT_PAGES_PER_SIDE,
    plan_listing,
)
from .manual_blocks import build_draft_blocks, normalize_blocks
from .manual_facts import ProjectFacts, extract_project_facts, facts_to_dict
from .source_collector import collect_source_lines

DEFAULT_OUTPUT_SUBDIR = "soft_copyright"

_WINDOWS_ILLEGAL_CHARS_RE = re.compile(r'[<>:"|?*\x00-\x1f]')
_WINDOWS_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)


class OutputTargetExistsError(ValueError):
    """目标文件已存在且未显式允许覆盖（``overwrite=True``）。"""


def _validate_windows_filename(filename: str) -> None:
    """补充校验输出文件名在 Windows 上也合法（非法字符 / 保留设备名）。"""
    if _WINDOWS_ILLEGAL_CHARS_RE.search(filename):
        raise OfficePathError(f"输出文件名包含非法字符：{filename!r}")
    stem = filename.split(".", 1)[0].rstrip(" .")
    if stem.upper() in _WINDOWS_RESERVED_NAMES:
        raise OfficePathError(f"输出文件名使用了 Windows 保留设备名：{filename!r}")


def _resolve_target(workspace: Path, out_dir: Path, filename: str) -> Path:
    """校验文件名（含 Windows 口径）并锁定目标路径在工作区内。"""
    validated = validate_supported_filename(filename, OfficeDocType.WORD)
    _validate_windows_filename(validated)
    return resolve_within(workspace, out_dir / validated)


def _resolve_scan_root(workspace: Path, sub_dir: Optional[str]) -> Path:
    """解析扫描根目录：默认工作区根；``sub_dir`` 必须落在工作区内。"""
    raw = (sub_dir or "").strip()
    if not raw:
        return workspace
    candidate = Path(raw)
    if candidate.is_absolute():
        raise ValueError(f"sub_dir 必须为相对工作区的路径：{sub_dir!r}")
    resolved = resolve_within(workspace, workspace / candidate)
    if not resolved.is_dir():
        raise ValueError(f"sub_dir 不存在或不是目录：{sub_dir!r}")
    return resolved


def _resolve_output_dir(workspace: Path, output_dir: Optional[str]) -> Path:
    """解析输出目录：默认 ``<workspace>/soft_copyright/``，必须落在工作区内。"""
    raw = (output_dir or "").strip()
    if not raw:
        return resolve_within(workspace, workspace / DEFAULT_OUTPUT_SUBDIR)
    candidate = Path(raw)
    if not candidate.is_absolute():
        candidate = workspace / candidate
    return resolve_within(workspace, candidate)


def _check_targets(targets: Sequence[Path], overwrite: bool) -> None:
    """目标是目录时一律拒绝；未允许覆盖时，任一目标已存在即拒绝。"""
    for target in targets:
        if target.is_dir():
            raise ValueError(f"目标路径已存在且为目录，无法写入：{target}")
    if overwrite:
        return
    for target in targets:
        if target.exists():
            raise OutputTargetExistsError(
                f"目标文件已存在：{target}（如需覆盖请传入 overwrite=true）"
            )


def _atomic_write(target: Path, writer: Callable[[Path], Any]) -> None:
    """写同目录临时文件后 ``Path.replace`` 原子落盘；失败清理临时文件。"""
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(target.parent), prefix=target.name + ".", suffix=".tmp"
    )
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        writer(tmp_path)
        tmp_path.replace(target)
    except BaseException:
        with suppress(OSError):
            tmp_path.unlink()
        raise


def _manual_payload(
    facts: ProjectFacts, blocks: Optional[Sequence[Any]]
) -> Tuple[List[Tuple[str, str]], str]:
    """说明书块列表与页眉文字：显式 ``blocks`` 归一化，否则五章草稿。"""
    normalized = (
        normalize_blocks(blocks) if blocks is not None else build_draft_blocks(facts)
    )
    header = manual_header_text(facts.software_name, facts.version or None)
    return normalized, header


def scan_project(
    workspace_path: str,
    *,
    sub_dir: Optional[str] = None,
    extensions: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """扫描项目：返回扫描统计与说明书事实底座。

    Raises:
        OfficePathError: 路径校验失败（不存在 / 不是目录 / 越出工作区）。
        ValueError: ``sub_dir`` 无效。
    """
    workspace = validate_workspace(Path(workspace_path))
    scan_root = _resolve_scan_root(workspace, sub_dir)
    facts = extract_project_facts(scan_root, extensions=extensions)
    stats = {
        "workspace": str(workspace),
        "scan_root": str(scan_root),
        "file_count": facts.file_count,
        "line_count": facts.line_count,
        "extensions": list(facts.extensions),
    }
    return {"stats": stats, "facts": facts_to_dict(facts)}


def generate_materials(
    workspace_path: str,
    *,
    software_name: str,
    version: Optional[str] = None,
    output_dir: Optional[str] = None,
    sub_dir: Optional[str] = None,
    extensions: Optional[Sequence[str]] = None,
    include_source: bool = True,
    include_manual: bool = True,
    lines_per_page: int = DEFAULT_LINES_PER_PAGE,
    pages_per_side: int = DEFAULT_PAGES_PER_SIDE,
    blocks: Optional[Sequence[Any]] = None,
    overwrite: bool = False,
) -> Dict[str, Any]:
    """生成软著材料（源程序文档 + 用户说明书）。

    Raises:
        OutputTargetExistsError: 目标文件已存在且 ``overwrite=False``。
        OfficePathError: 路径 / 文件名校验失败。
        ValueError: 入参无效（软件名为空、块无效、行页参数 < 1 等）。
    """
    if not include_source and not include_manual:
        raise ValueError("include_source 与 include_manual 不能同时为 false")
    if not (software_name or "").strip():
        raise ValueError("software_name 不能为空")

    workspace = validate_workspace(Path(workspace_path))
    scan_root = _resolve_scan_root(workspace, sub_dir)
    out_dir = _resolve_output_dir(workspace, output_dir)

    # facts.version 是唯一有效版本来源（显式版本优先，否则自动检测），
    # 保证文件名 / 页眉 / 封面 / 草稿正文里的全名一致。
    facts = extract_project_facts(
        scan_root, software_name=software_name, version=version, extensions=extensions
    )
    full_name = compose_full_name(facts.software_name, facts.version or None)

    collected = collect_source_lines(scan_root, extensions=extensions)
    plan = plan_listing(
        collected.lines,
        lines_per_page=lines_per_page,
        pages_per_side=pages_per_side,
    )

    targets: List[Path] = []
    source_path: Optional[Path] = None
    if include_source:
        source_path = _resolve_target(workspace, out_dir, source_filename(full_name))
        targets.append(source_path)
    manual_path: Optional[Path] = None
    manual_inputs: Optional[Tuple[List[Tuple[str, str]], str]] = None
    if include_manual:
        manual_path = _resolve_target(workspace, out_dir, manual_filename(full_name))
        targets.append(manual_path)
        manual_inputs = _manual_payload(facts, blocks)

    _check_targets(targets, overwrite)

    if source_path is not None:
        _atomic_write(
            source_path,
            lambda tmp: write_source_docx(tmp, full_name, plan.lines),
        )
    if manual_path is not None and manual_inputs is not None:
        block_list, header_text = manual_inputs
        _atomic_write(
            manual_path,
            lambda tmp: write_manual_document(tmp, full_name, header_text, block_list),
        )

    stats = {
        "output_dir": str(out_dir),
        "file_count": collected.file_count,
        "line_count": collected.line_count,
        "total_lines": plan.total_lines,
        "selected_lines": plan.selected_lines,
        "head_lines": plan.head_lines,
        "tail_lines": plan.tail_lines,
        "estimated_pages": plan.estimated_pages,
        "truncated": plan.truncated,
    }
    return {
        "source": str(source_path) if source_path is not None else None,
        "manual": str(manual_path) if manual_path is not None else None,
        "stats": stats,
        "warnings": list(facts.warnings),
    }


def generate_manual(
    workspace_path: str,
    *,
    software_name: str,
    version: Optional[str] = None,
    output_dir: Optional[str] = None,
    blocks: Optional[Sequence[Any]] = None,
    overwrite: bool = False,
) -> Dict[str, Any]:
    """仅生成用户说明书（LLM 充实内容后经 ``blocks`` 传入的路径）。

    Raises:
        OutputTargetExistsError: 目标文件已存在且 ``overwrite=False``。
        OfficePathError: 路径 / 文件名校验失败。
        ValueError: 入参无效（软件名为空、块无效等）。
    """
    if not (software_name or "").strip():
        raise ValueError("software_name 不能为空")

    workspace = validate_workspace(Path(workspace_path))
    out_dir = _resolve_output_dir(workspace, output_dir)
    facts = extract_project_facts(workspace, software_name=software_name, version=version)
    full_name = compose_full_name(facts.software_name, facts.version or None)

    filename = manual_filename(full_name)
    manual_path = _resolve_target(workspace, out_dir, filename)
    block_list, header_text = _manual_payload(facts, blocks)

    _check_targets([manual_path], overwrite)
    _atomic_write(
        manual_path,
        lambda tmp: write_manual_document(tmp, full_name, header_text, block_list),
    )

    return {
        "manual": str(manual_path),
        "warnings": list(facts.warnings),
    }


__all__ = [
    "DEFAULT_OUTPUT_SUBDIR",
    "OutputTargetExistsError",
    "generate_materials",
    "generate_manual",
    "scan_project",
]
