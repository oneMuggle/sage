# ruff: noqa: UP006, UP007, UP035, UP045
"""source_collector 单元测试：有序遍历 / 排除目录 / 扩展名过滤 / 解码 / 上限。"""
from __future__ import annotations

from pathlib import Path

import pytest

from backend.soft_copyright.source_collector import (
    DEFAULT_EXCLUDE_DIRS,
    DEFAULT_EXTENSIONS,
    collect_source_lines,
    normalize_exclude_dirs,
    normalize_extensions,
    read_text_lines,
)


def _write_text(path: Path, text: str, encoding: str = "utf-8") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode(encoding))
    return path


def test_collect_returns_sorted_deterministic_paths(tmp_path: Path) -> None:
    _write_text(tmp_path / "b.py", "b_line\n")
    _write_text(tmp_path / "a.py", "a_line\n")
    _write_text(tmp_path / "pkg" / "z.py", "z_line\n")
    _write_text(tmp_path / "pkg" / "a.py", "pa_line\n")

    result = collect_source_lines(tmp_path)

    assert [info.rel_path for info in result.files] == [
        "a.py",
        "b.py",
        "pkg/a.py",
        "pkg/z.py",
    ]
    assert result.lines == ["a_line", "b_line", "pa_line", "z_line"]
    assert result.file_count == 4
    assert result.line_count == 4
    assert result.warnings == []


def test_collect_is_reproducible(tmp_path: Path) -> None:
    for name in ("c.py", "a.py", "sub/b.py", "sub/a.py"):
        _write_text(tmp_path / name, f"line_{name}\n")
    first = collect_source_lines(tmp_path)
    second = collect_source_lines(tmp_path)
    assert [f.rel_path for f in first.files] == [f.rel_path for f in second.files]
    assert first.lines == second.lines


def test_default_excludes_noise_dirs(tmp_path: Path) -> None:
    _write_text(tmp_path / "keep.py", "keep = 1\n")
    for excluded in ("__pycache__", ".git", "node_modules", "dist", "build", ".venv"):
        _write_text(tmp_path / excluded / "x.py", "noise = 1\n")

    result = collect_source_lines(tmp_path)

    assert [f.rel_path for f in result.files] == ["keep.py"]


def test_custom_exclude_dirs_override_defaults(tmp_path: Path) -> None:
    _write_text(tmp_path / "keep.py", "keep = 1\n")
    _write_text(tmp_path / "node_modules" / "x.py", "dep = 1\n")
    _write_text(tmp_path / "skip" / "x.py", "skip = 1\n")

    result = collect_source_lines(tmp_path, exclude_dirs=("skip",))

    # 显式指定 exclude_dirs 后不再应用默认排除（node_modules 被收入）
    assert [f.rel_path for f in result.files] == ["keep.py", "node_modules/x.py"]


def test_empty_exclude_dirs_excludes_nothing(tmp_path: Path) -> None:
    _write_text(tmp_path / "keep.py", "keep = 1\n")
    _write_text(tmp_path / "node_modules" / "x.py", "dep = 1\n")

    result = collect_source_lines(tmp_path, exclude_dirs=())

    assert [f.rel_path for f in result.files] == ["keep.py", "node_modules/x.py"]


def test_default_extension_filter_only_py(tmp_path: Path) -> None:
    _write_text(tmp_path / "a.py", "py_line\n")
    _write_text(tmp_path / "b.txt", "txt_line\n")
    _write_text(tmp_path / "c.js", "js_line\n")

    result = collect_source_lines(tmp_path)

    assert [f.rel_path for f in result.files] == ["a.py"]
    assert result.lines == ["py_line"]


def test_custom_extensions_include_other_languages(tmp_path: Path) -> None:
    _write_text(tmp_path / "a.py", "py_line\n")
    _write_text(tmp_path / "b.js", "js_line\n")
    _write_text(tmp_path / "c.md", "md_line\n")

    result = collect_source_lines(tmp_path, extensions=(" .JS ", "py"))

    assert [f.rel_path for f in result.files] == ["a.py", "b.js"]


def test_normalize_extensions() -> None:
    assert normalize_extensions(None) == DEFAULT_EXTENSIONS
    assert normalize_extensions([]) == DEFAULT_EXTENSIONS
    assert normalize_extensions([" .TS ", "ts", "", "js"]) == ("ts", "js")


def test_normalize_exclude_dirs() -> None:
    assert normalize_exclude_dirs(None) == DEFAULT_EXCLUDE_DIRS
    assert normalize_exclude_dirs([]) == ()
    assert normalize_exclude_dirs([" skip ", "skip", ""]) == ("skip",)


def test_decode_falls_back_to_gbk(tmp_path: Path) -> None:
    gbk_file = _write_text(tmp_path / "gbk.py", "# 中文注释\nx = 1\n", encoding="gbk")

    lines = read_text_lines(gbk_file)

    assert lines == ["# 中文注释", "x = 1"]


def test_decode_replaces_invalid_bytes_without_raising(tmp_path: Path) -> None:
    bad = tmp_path / "bad.py"
    bad.write_bytes(b"x = \xff\xfe\nok = 1\n")

    lines = read_text_lines(bad)

    assert lines[-1] == "ok = 1"
    assert "�" in lines[0]


def test_decode_strips_utf8_bom(tmp_path: Path) -> None:
    bom_file = _write_text(tmp_path / "bom.py", "first = 1\n", encoding="utf-8-sig")

    lines = read_text_lines(bom_file)

    assert lines == ["first = 1"]


def test_lines_are_rstripped_but_keep_indent_and_blanks(tmp_path: Path) -> None:
    _write_text(tmp_path / "a.py", "    indented = 1   \t\n\nno_indent = 2  \n")

    result = collect_source_lines(tmp_path)

    assert result.lines == ["    indented = 1", "", "no_indent = 2"]


def test_oversized_file_is_skipped_with_warning(tmp_path: Path) -> None:
    _write_text(tmp_path / "big.py", "x" * 100 + "\n")
    _write_text(tmp_path / "small.py", "y = 1\n")

    result = collect_source_lines(tmp_path, max_file_bytes=32)

    assert [f.rel_path for f in result.files] == ["small.py"]
    assert result.lines == ["y = 1"]
    assert any("big.py" in warning for warning in result.warnings)


def test_max_files_truncates_with_warning(tmp_path: Path) -> None:
    for name in ("a.py", "b.py", "c.py"):
        _write_text(tmp_path / name, f"{name}_line\n")

    result = collect_source_lines(tmp_path, max_files=2)

    assert result.file_count == 2
    assert result.lines == ["a.py_line", "b.py_line"]
    assert result.warnings
    assert "上限" in result.warnings[-1]


def test_symlink_pointing_outside_root_is_skipped_with_warning(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    _write_text(outside / "secret.py", "secret = 1\n")
    root = tmp_path / "root"
    root.mkdir()
    _write_text(root / "keep.py", "keep = 1\n")
    try:
        (root / "link.py").symlink_to(outside / "secret.py")
    except (OSError, NotImplementedError):
        pytest.skip("当前环境不支持符号链接")

    result = collect_source_lines(root)

    assert [f.rel_path for f in result.files] == ["keep.py"]
    assert result.lines == ["keep = 1"]
    assert any("符号链接" in warning for warning in result.warnings)


def test_total_bytes_cap_truncates_with_warning(tmp_path: Path) -> None:
    _write_text(tmp_path / "a.py", "a" * 20 + "\n")
    _write_text(tmp_path / "b.py", "b" * 20 + "\n")
    _write_text(tmp_path / "c.py", "c" * 20 + "\n")

    result = collect_source_lines(tmp_path, max_total_bytes=45)

    assert [f.rel_path for f in result.files] == ["a.py", "b.py"]
    assert any("总字节数" in warning for warning in result.warnings)


def test_read_text_lines_strips_xml_illegal_control_chars(tmp_path: Path) -> None:
    path = tmp_path / "ctrl.py"
    path.write_bytes(b"a\x00b\x07c\td = 1\n")

    lines = read_text_lines(path)

    assert lines == ["abc\td = 1"]


def test_missing_root_raises_value_error(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="扫描根目录"):
        collect_source_lines(tmp_path / "not_there")


def test_root_is_file_raises_value_error(tmp_path: Path) -> None:
    file_path = _write_text(tmp_path / "a.py", "x = 1\n")
    with pytest.raises(ValueError, match="扫描根目录"):
        collect_source_lines(file_path)
