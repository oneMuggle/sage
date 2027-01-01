# ruff: noqa: UP006, UP007, UP035, UP045 — release/win7 Python 3.8 兼容，保留 typing 注解
"""software_copyright_scan / software_copyright_generate 工具行为测试（M6）。

覆盖：scan 正常路径与路径守卫（缺参 / 相对路径 / 越出工作区）、generate
落盘与冲突 / 缺名错误、include 开关、产物登记钩子、工具元数据与 schema。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from backend.domain.risk import RiskClass
from backend.domain.tool_policy import ToolPolicy
from backend.tools import soft_copyright_tool as tool_module
from backend.tools.soft_copyright_tool import (
    SoftwareCopyrightGenerateTool,
    SoftwareCopyrightScanTool,
)


def _make_project(root: Path) -> Path:
    """构造最小样例项目：两个 py 文件，行数足够进源程序文档。"""
    project = root / "demo_proj"
    project.mkdir()
    lines = []
    for i in range(1, 40):
        lines.append(f"def func_{i}(x):  # 模块 {i}")
        lines.append(f"    return x + {i}")
        lines.append("")
    (project / "main.py").write_text("\n".join(lines), encoding="utf-8")
    (project / "utils.py").write_text(
        "\n".join(f"VALUE_{i} = {i}" for i in range(1, 31)),
        encoding="utf-8",
    )
    return project


def _scan_tool(root: Path) -> SoftwareCopyrightScanTool:
    return SoftwareCopyrightScanTool(policy=ToolPolicy(workspace_root=str(root)))


def _gen_tool(root: Path) -> SoftwareCopyrightGenerateTool:
    return SoftwareCopyrightGenerateTool(policy=ToolPolicy(workspace_root=str(root)))


def test_scan_returns_stats_and_facts(tmp_path: Path) -> None:
    project = _make_project(tmp_path)

    result = _scan_tool(tmp_path).execute(workspace_path=str(project))

    assert result.success, result.error
    assert result.content["stats"]["file_count"] == 2
    assert result.content["stats"]["line_count"] > 0
    assert "facts" in result.content


def test_scan_rejects_missing_workspace_path(tmp_path: Path) -> None:
    result = _scan_tool(tmp_path).execute()

    assert not result.success
    assert result.error == "workspace_path_required"


def test_scan_rejects_relative_path(tmp_path: Path) -> None:
    result = _scan_tool(tmp_path).execute(workspace_path="relative/proj")

    assert not result.success
    assert "absolute" in (result.error or "")


def test_scan_rejects_path_outside_workspace(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    root = tmp_path / "root"
    root.mkdir()

    result = _scan_tool(root).execute(workspace_path=str(outside))

    assert not result.success
    assert "path_outside_workspace" in (result.error or "")


def test_generate_creates_both_docx(tmp_path: Path) -> None:
    project = _make_project(tmp_path)

    result = _gen_tool(tmp_path).execute(
        workspace_path=str(project), software_name="智能演示软件", version="V1.0"
    )

    assert result.success, result.error
    source = Path(result.content["source"])
    manual = Path(result.content["manual"])
    assert source.is_file()
    assert source.name == "智能演示软件V1.0_源代码.docx"
    assert manual.is_file()
    assert manual.name == "智能演示软件V1.0_用户说明书.docx"
    assert source.parent == project / "soft_copyright"


def test_generate_conflict_requires_overwrite(tmp_path: Path) -> None:
    project = _make_project(tmp_path)
    tool = _gen_tool(tmp_path)
    first = tool.execute(workspace_path=str(project), software_name="演示软件")
    assert first.success, first.error

    second = tool.execute(workspace_path=str(project), software_name="演示软件")

    assert not second.success
    assert "overwrite" in (second.error or "")

    third = tool.execute(
        workspace_path=str(project), software_name="演示软件", overwrite=True
    )
    assert third.success, third.error


def test_generate_requires_software_name(tmp_path: Path) -> None:
    project = _make_project(tmp_path)

    result = _gen_tool(tmp_path).execute(workspace_path=str(project), software_name="  ")

    assert not result.success
    assert result.error == "software_name_required"


def test_generate_source_only_when_manual_disabled(tmp_path: Path) -> None:
    project = _make_project(tmp_path)

    result = _gen_tool(tmp_path).execute(
        workspace_path=str(project), software_name="演示软件", include_manual=False
    )

    assert result.success, result.error
    assert result.content["source"] is not None
    assert result.content["manual"] is None


def test_generate_records_artifacts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _make_project(tmp_path)
    recorded: list = []
    monkeypatch.setattr(
        tool_module,
        "_record_artifact_safely",
        lambda path, size, *a, **kw: recorded.append((path, size, a)),
    )

    result = _gen_tool(tmp_path).execute(
        workspace_path=str(project), software_name="演示软件"
    )

    assert result.success, result.error
    assert len(recorded) == 2
    assert all(size > 0 for _path, size, _args in recorded)
    assert all(args == (str(project),) for _path, _size, args in recorded)
    assert {Path(p).name for p, _size, _args in recorded} == {
        "演示软件_源代码.docx",
        "演示软件_用户说明书.docx",
    }


def test_generate_returns_io_error_on_oserror(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _make_project(tmp_path)

    def _boom(*_args: object, **_kwargs: object) -> None:
        raise PermissionError("权限不足")

    monkeypatch.setattr(tool_module, "generate_materials", _boom)

    result = _gen_tool(tmp_path).execute(
        workspace_path=str(project), software_name="演示软件"
    )

    assert not result.success
    assert "io_error" in (result.error or "")


def test_scan_returns_io_error_on_oserror(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _make_project(tmp_path)

    def _boom(*_args: object, **_kwargs: object) -> None:
        raise PermissionError("权限不足")

    monkeypatch.setattr(tool_module, "scan_project", _boom)

    result = _scan_tool(tmp_path).execute(workspace_path=str(project))

    assert not result.success
    assert "io_error" in (result.error or "")


def test_generate_rejects_directory_target(tmp_path: Path) -> None:
    project = _make_project(tmp_path)
    (project / "soft_copyright" / "演示软件_源代码.docx").mkdir(parents=True)

    result = _gen_tool(tmp_path).execute(
        workspace_path=str(project), software_name="演示软件", overwrite=True
    )

    assert not result.success
    assert "目录" in (result.error or "")


def test_tool_metadata_and_schema(tmp_path: Path) -> None:
    scan = _scan_tool(tmp_path)
    gen = _gen_tool(tmp_path)

    assert scan.name == "software_copyright_scan"
    assert scan.risk is RiskClass.READ
    assert scan.requires_tool_context is False
    assert gen.name == "software_copyright_generate"
    assert gen.risk is RiskClass.WRITE_LOCAL
    assert gen.requires_tool_context is False

    assert scan._build_schema().parameters["required"] == ["workspace_path"]
    assert gen._build_schema().parameters["required"] == [
        "workspace_path",
        "software_name",
    ]
