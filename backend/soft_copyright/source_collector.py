# ruff: noqa: UP006, UP007, UP035, UP045
"""软著材料 —— 确定性源码收集（source_collector）。

从扫描根目录（工作区或其子目录）按确定顺序收集源码文本行，作为
「源程序文档」的原始素材与「用户说明书」的事实来源。确定性契约：

- 目录与文件名排序遍历，同一目录树多次扫描结果一致；
- 默认排除缓存/依赖/构建产物目录（``DEFAULT_EXCLUDE_DIRS``）；
- 扩展名白名单过滤（默认 ``py``，可由调用方覆盖为其它语言）；
- 解码顺序 ``utf-8-sig`` → ``gbk``（``errors="replace"`` 兜底），
  逐行 ``rstrip()``（行尾空白去除、行首缩进保留、空行保留）；
- 单文件超过 2MB 跳过并记入 ``warnings``；
- 收集文件数达到 2000 时截断并记入 ``warnings``。
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator, List, Optional, Sequence, Tuple

DEFAULT_EXCLUDE_DIRS: Tuple[str, ...] = (
    "__pycache__",
    ".git",
    "node_modules",
    "dist",
    "build",
    ".venv",
    "venv",
    ".idea",
    ".vscode",
    ".mypy_cache",
    ".pytest_cache",
)
DEFAULT_EXTENSIONS: Tuple[str, ...] = ("py",)
MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_FILES = 2000
MAX_TOTAL_BYTES = 64 * 1024 * 1024

_XML_ILLEGAL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def strip_xml_illegal_chars(text: str) -> str:
    """去除 XML 1.0 不允许的控制字符（保留 \\t \\n \\r）。"""
    return _XML_ILLEGAL_RE.sub("", text)


@dataclass
class SourceFileInfo:
    """单个被收集源码文件的摘要（``rel_path`` 为相对扫描根目录的 posix 路径）。"""

    rel_path: str
    line_count: int
    size_bytes: int


@dataclass
class CollectedSource:
    """一次源码扫描的结果。"""

    files: List[SourceFileInfo] = field(default_factory=list)
    lines: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)

    @property
    def file_count(self) -> int:
        return len(self.files)

    @property
    def line_count(self) -> int:
        return len(self.lines)


def normalize_extensions(extensions: Optional[Sequence[str]]) -> Tuple[str, ...]:
    """规范化扩展名列表：去前导点、小写、去重；空集合回落默认 ``py``。

    ``None`` 与空序列都表示「没有显式指定」，回落 ``DEFAULT_EXTENSIONS``。
    """
    normalized: List[str] = []
    for raw in extensions or ():
        cleaned = str(raw).strip().lower().lstrip(".")
        if cleaned and cleaned not in normalized:
            normalized.append(cleaned)
    return tuple(normalized) if normalized else DEFAULT_EXTENSIONS


def normalize_exclude_dirs(exclude_dirs: Optional[Sequence[str]]) -> Tuple[str, ...]:
    """规范化排除目录列表：``None`` 走默认；显式空序列表示不排除任何目录。"""
    if exclude_dirs is None:
        return DEFAULT_EXCLUDE_DIRS
    cleaned: List[str] = []
    for raw in exclude_dirs:
        value = str(raw).strip()
        if value and value not in cleaned:
            cleaned.append(value)
    return tuple(cleaned)


def read_text_lines(path: Path) -> List[str]:
    """按 ``utf-8-sig`` → ``gbk``（``errors="replace"``）解码并逐行 ``rstrip()``。"""
    data = Path(path).read_bytes()
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("gbk", errors="replace")
    return [strip_xml_illegal_chars(line.rstrip()) for line in text.splitlines()]


def _matches_extension(name: str, extensions: Tuple[str, ...]) -> bool:
    suffix = Path(name).suffix.lower().lstrip(".")
    return bool(suffix) and suffix in extensions


def _walk_source_paths(
    scan_root: Path,
    extensions: Tuple[str, ...],
    exclude_dirs: Tuple[str, ...],
    warnings: List[str],
) -> Iterator[Path]:
    """排序遍历 ``scan_root``，产出扩展名命中且不在排除目录内的文件路径。"""
    excluded = frozenset(exclude_dirs)

    def _on_walk_error(exc: OSError) -> None:
        warnings.append(f"跳过无法访问的目录: {exc}")

    for root, dirs, names in os.walk(str(scan_root), onerror=_on_walk_error):
        dirs[:] = sorted(name for name in dirs if name not in excluded)
        for name in sorted(names):
            if _matches_extension(name, extensions):
                yield Path(root) / name


def collect_source_lines(
    scan_root: Path,
    *,
    extensions: Optional[Sequence[str]] = None,
    exclude_dirs: Optional[Sequence[str]] = None,
    max_file_bytes: int = MAX_FILE_BYTES,
    max_files: int = MAX_FILES,
    max_total_bytes: int = MAX_TOTAL_BYTES,
) -> CollectedSource:
    """确定性地收集 ``scan_root`` 下源码文件的全部文本行。

    Raises:
        ValueError: ``scan_root`` 不存在或不是目录。
    """
    scan_root = Path(scan_root)
    if not scan_root.is_dir():
        raise ValueError(f"扫描根目录不存在或不是目录: {scan_root!s}")
    root_resolved = scan_root.resolve()

    exts = normalize_extensions(extensions)
    excluded = normalize_exclude_dirs(exclude_dirs)

    files: List[SourceFileInfo] = []
    lines: List[str] = []
    warnings: List[str] = []
    truncated = False
    collected_bytes = 0

    for path in _walk_source_paths(scan_root, exts, excluded, warnings):
        if len(files) >= max_files:
            truncated = True
            break
        rel_path = path.relative_to(scan_root).as_posix()
        try:
            resolved = path.resolve()
        except (OSError, RuntimeError) as exc:
            warnings.append(f"跳过无法解析的文件 {rel_path}: {exc}")
            continue
        try:
            resolved.relative_to(root_resolved)
        except ValueError:
            warnings.append(f"跳过指向扫描根目录之外的符号链接 {rel_path}")
            continue
        try:
            size_bytes = path.stat().st_size
        except OSError as exc:
            warnings.append(f"跳过无法访问的文件 {rel_path}: {exc}")
            continue
        if size_bytes > max_file_bytes:
            warnings.append(
                f"跳过超过 {max_file_bytes} 字节上限的大文件 "
                f"{rel_path}（{size_bytes} 字节）"
            )
            continue
        if collected_bytes + size_bytes > max_total_bytes:
            warnings.append(
                f"源码总字节数超过上限 {max_total_bytes}，其余文件已截断"
            )
            break
        try:
            file_lines = read_text_lines(path)
        except OSError as exc:
            warnings.append(f"跳过无法读取的文件 {rel_path}: {exc}")
            continue
        files.append(
            SourceFileInfo(
                rel_path=rel_path,
                line_count=len(file_lines),
                size_bytes=size_bytes,
            )
        )
        lines.extend(file_lines)
        collected_bytes += size_bytes

    if truncated:
        warnings.append(f"源码文件数超过上限 {max_files}，其余文件已截断")

    return CollectedSource(files=files, lines=lines, warnings=warnings)


__all__ = [
    "DEFAULT_EXCLUDE_DIRS",
    "DEFAULT_EXTENSIONS",
    "MAX_FILE_BYTES",
    "MAX_FILES",
    "MAX_TOTAL_BYTES",
    "CollectedSource",
    "SourceFileInfo",
    "collect_source_lines",
    "normalize_exclude_dirs",
    "normalize_extensions",
    "read_text_lines",
    "strip_xml_illegal_chars",
]
