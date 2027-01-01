# ruff: noqa: UP006, UP007, UP035, UP045
"""service 单元测试：编排、输出安全围栏与原子落盘。"""
from __future__ import annotations

from pathlib import Path

import pytest
from docx import Document

from backend.office.errors import OfficePathError
from backend.soft_copyright.service import (
    OutputTargetExistsError,
    generate_manual,
    generate_materials,
    scan_project,
)


def _make_project(root: Path) -> Path:
    """构造样例项目：README + 3 个 py 文件（共 7 行）。"""
    (root / "pkg").mkdir(parents=True)
    (root / "README.md").write_text(
        "# 示例软件\n\n用于测试的示例项目。\n", encoding="utf-8"
    )
    (root / "pkg" / "__init__.py").write_text('"""示例包。"""\n', encoding="utf-8")
    (root / "pkg" / "app.py").write_text(
        '"""示例模块：提供主要功能。"""\ndef main():\n    return 42\n',
        encoding="utf-8",
    )
    (root / "pkg" / "util.py").write_text(
        '"""示例模块：通用工具函数。"""\ndef add(a, b):\n    return a + b\n',
        encoding="utf-8",
    )
    return root


def test_scan_project_returns_stats_and_facts(tmp_path: Path) -> None:
    ws = _make_project(tmp_path / "演示项目")

    result = scan_project(str(ws))

    stats = result["stats"]
    assert stats["workspace"] == str(ws.resolve())
    assert stats["scan_root"] == str(ws.resolve())
    assert stats["file_count"] == 3
    assert stats["line_count"] == 7
    assert stats["extensions"] == ["py"]
    facts = result["facts"]
    assert facts["software_name"] == "演示项目"
    assert facts["file_count"] == 3
    assert facts["line_count"] == 7
    assert isinstance(facts["warnings"], list)


def test_scan_project_honors_sub_dir(tmp_path: Path) -> None:
    ws = _make_project(tmp_path / "项目")
    (ws / "sub").mkdir()
    (ws / "sub" / "extra.py").write_text("x = 1\n", encoding="utf-8")

    result = scan_project(str(ws), sub_dir="sub")

    assert result["stats"]["scan_root"] == str((ws / "sub").resolve())
    assert result["stats"]["file_count"] == 1
    assert result["stats"]["line_count"] == 1


def test_scan_project_rejects_missing_workspace(tmp_path: Path) -> None:
    with pytest.raises(OfficePathError):
        scan_project(str(tmp_path / "不存在"))


def test_scan_project_rejects_escaping_sub_dir(tmp_path: Path) -> None:
    ws = _make_project(tmp_path / "项目")

    with pytest.raises(OfficePathError):
        scan_project(str(ws), sub_dir="../外泄")


def test_scan_project_rejects_absolute_sub_dir(tmp_path: Path) -> None:
    ws = _make_project(tmp_path / "项目")

    with pytest.raises(ValueError, match="sub_dir"):
        scan_project(str(ws), sub_dir=str(tmp_path))


def test_scan_project_rejects_missing_sub_dir(tmp_path: Path) -> None:
    ws = _make_project(tmp_path / "项目")

    with pytest.raises(ValueError, match="sub_dir"):
        scan_project(str(ws), sub_dir="missing")


def test_generate_materials_creates_both_documents(tmp_path: Path) -> None:
    ws = _make_project(tmp_path / "项目")

    result = generate_materials(
        str(ws), software_name="示例软件", version="V1.0"
    )

    out_dir = ws / "soft_copyright"
    source = out_dir / "示例软件V1.0_源代码.docx"
    manual = out_dir / "示例软件V1.0_用户说明书.docx"
    assert result["source"] == str(source)
    assert result["manual"] == str(manual)
    assert source.exists()
    assert manual.exists()
    assert result["stats"]["output_dir"] == str(out_dir.resolve())
    assert result["stats"]["total_lines"] == 7
    assert result["stats"]["selected_lines"] == 7
    assert result["stats"]["truncated"] is False
    assert isinstance(result["warnings"], list)
    assert Document(str(source)).paragraphs[0].text == "示例软件V1.0"
    assert Document(str(manual)).paragraphs[0].text == "示例软件V1.0"


def test_generate_materials_truncates_with_small_page_settings(tmp_path: Path) -> None:
    ws = _make_project(tmp_path / "项目")

    result = generate_materials(
        str(ws),
        software_name="示例软件",
        version="V1.0",
        lines_per_page=2,
        pages_per_side=1,
    )

    stats = result["stats"]
    assert stats["truncated"] is True
    assert stats["selected_lines"] == 4
    assert stats["head_lines"] == 2
    assert stats["tail_lines"] == 2
    assert stats["total_lines"] == 7
    assert stats["estimated_pages"] == 2


def test_generate_materials_overwrite_gating(tmp_path: Path) -> None:
    ws = _make_project(tmp_path / "项目")
    generate_materials(str(ws), software_name="示例软件", version="V1.0")

    with pytest.raises(OutputTargetExistsError, match="overwrite"):
        generate_materials(str(ws), software_name="示例软件", version="V1.0")

    result = generate_materials(
        str(ws), software_name="示例软件", version="V1.0", overwrite=True
    )
    assert Path(result["source"]).exists()
    assert Path(result["manual"]).exists()


def test_generate_materials_source_only_and_manual_only(tmp_path: Path) -> None:
    ws = _make_project(tmp_path / "项目")

    source_only = generate_materials(
        str(ws),
        software_name="示例软件",
        version="V1.0",
        include_manual=False,
    )
    assert source_only["source"] is not None
    assert source_only["manual"] is None
    assert not (ws / "soft_copyright" / "示例软件V1.0_用户说明书.docx").exists()

    manual_only = generate_materials(
        str(ws),
        software_name="示例软件",
        version="V1.0",
        include_source=False,
    )
    assert manual_only["source"] is None
    assert manual_only["manual"] is not None


def test_generate_materials_rejects_both_flags_false(tmp_path: Path) -> None:
    ws = _make_project(tmp_path / "项目")

    with pytest.raises(ValueError, match="include_source"):
        generate_materials(
            str(ws),
            software_name="示例软件",
            include_source=False,
            include_manual=False,
        )


def test_generate_materials_custom_blocks_override_draft(tmp_path: Path) -> None:
    ws = _make_project(tmp_path / "项目")

    result = generate_materials(
        str(ws),
        software_name="示例软件",
        version="V1.0",
        include_source=False,
        blocks=[{"kind": "h1", "text": "自定义标题"}],
    )

    reopened = Document(result["manual"])
    assert len(reopened.paragraphs) == 21
    assert reopened.paragraphs[20].text == "自定义标题"


def test_generate_materials_custom_output_dir(tmp_path: Path) -> None:
    ws = _make_project(tmp_path / "项目")

    result = generate_materials(
        str(ws),
        software_name="示例软件",
        output_dir="out/nested",
    )

    assert Path(result["source"]).parent == (ws / "out" / "nested").resolve()

    with pytest.raises(OfficePathError):
        generate_materials(
            str(ws),
            software_name="示例软件",
            include_source=False,
            output_dir="../外泄",
        )


def test_generate_materials_rejects_blank_name(tmp_path: Path) -> None:
    ws = _make_project(tmp_path / "项目")

    with pytest.raises(ValueError, match="software_name"):
        generate_materials(str(ws), software_name="   ")


def test_generate_materials_detects_version_from_pyproject(tmp_path: Path) -> None:
    ws = _make_project(tmp_path / "项目")
    (ws / "pyproject.toml").write_text(
        '[project]\nname = "demo"\nversion = "1.2.3"\n', encoding="utf-8"
    )

    result = generate_materials(str(ws), software_name="示例软件")

    assert Path(result["source"]).name == "示例软件1.2.3_源代码.docx"
    assert Path(result["manual"]).name == "示例软件1.2.3_用户说明书.docx"


def test_generate_materials_rejects_unsafe_software_name(tmp_path: Path) -> None:
    ws = _make_project(tmp_path / "项目")

    with pytest.raises(OfficePathError):
        generate_materials(str(ws), software_name="甲/乙")


def test_generate_materials_rejects_windows_illegal_name_chars(tmp_path: Path) -> None:
    ws = _make_project(tmp_path / "项目")

    with pytest.raises(OfficePathError, match="非法字符"):
        generate_materials(str(ws), software_name="C:foo")
    with pytest.raises(OfficePathError, match="非法字符"):
        generate_materials(str(ws), software_name="甲<乙")


def test_generate_materials_rejects_directory_target(tmp_path: Path) -> None:
    ws = _make_project(tmp_path / "项目")
    out_dir = ws / "soft_copyright"
    (out_dir / "示例软件V1.0_源代码.docx").mkdir(parents=True)

    with pytest.raises(ValueError, match="目录"):
        generate_materials(
            str(ws), software_name="示例软件", version="V1.0", overwrite=True
        )


def test_generate_materials_partial_existing_target_refuses_before_writing(
    tmp_path: Path,
) -> None:
    ws = _make_project(tmp_path / "项目")
    out_dir = ws / "soft_copyright"
    out_dir.mkdir(parents=True)
    (out_dir / "示例软件V1.0_用户说明书.docx").write_bytes(b"stale")

    with pytest.raises(OutputTargetExistsError, match="overwrite"):
        generate_materials(str(ws), software_name="示例软件", version="V1.0")

    assert not (out_dir / "示例软件V1.0_源代码.docx").exists()


def test_atomic_write_failure_leaves_no_partial_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _make_project(tmp_path / "项目")

    def _boom(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("模拟写入失败")

    monkeypatch.setattr(
        "backend.soft_copyright.service.write_manual_document", _boom
    )
    with pytest.raises(RuntimeError, match="模拟写入失败"):
        generate_materials(
            str(ws), software_name="示例软件", version="V1.0", include_source=False
        )

    out_dir = ws / "soft_copyright"
    assert not out_dir.exists() or not any(out_dir.iterdir())


def test_generate_manual_creates_only_manual(tmp_path: Path) -> None:
    ws = _make_project(tmp_path / "项目")

    result = generate_manual(str(ws), software_name="示例软件", version="V1.0")

    manual = ws / "soft_copyright" / "示例软件V1.0_用户说明书.docx"
    assert result["manual"] == str(manual)
    assert manual.exists()
    assert not (ws / "soft_copyright" / "示例软件V1.0_源代码.docx").exists()
    assert isinstance(result["warnings"], list)


def test_generate_manual_custom_blocks_and_overwrite_gating(tmp_path: Path) -> None:
    ws = _make_project(tmp_path / "项目")

    result = generate_manual(
        str(ws),
        software_name="示例软件",
        version="V1.0",
        blocks=[("h1", "自定义章节")],
    )
    assert Document(result["manual"]).paragraphs[20].text == "自定义章节"

    with pytest.raises(OutputTargetExistsError, match="overwrite"):
        generate_manual(str(ws), software_name="示例软件", version="V1.0")

    with pytest.raises(ValueError, match="software_name"):
        generate_manual(str(ws), software_name="  ", overwrite=True)
