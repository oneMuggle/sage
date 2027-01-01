# ruff: noqa: UP006, UP007, UP035, UP045 — release/win7 Python 3.8 兼容，保留 typing 注解
"""软著材料生成 Agent 工具：software_copyright_scan / software_copyright_generate。

- ``software_copyright_scan``（READ）：确定性扫描项目，返回扫描统计与说明书
  事实底座（README 摘要 / 入口点 / 依赖 / 模块列表），供生成前检查；
- ``software_copyright_generate``（WRITE_LOCAL）：生成源程序文档 + 用户
  说明书 docx，产物经既有 artifact 机制登记（与 office_convert_word 同款）。

服务层契约"永不静默失败"，异常统一收敛为 ``ToolResult(success=False, error=...)``。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional, Sequence, Tuple

from backend.domain.risk import RiskClass
from backend.office.errors import OfficePathError
from backend.soft_copyright.listing_planner import (
    DEFAULT_LINES_PER_PAGE,
    DEFAULT_PAGES_PER_SIDE,
)
from backend.soft_copyright.service import (
    OutputTargetExistsError,
    generate_materials,
    scan_project,
)
from backend.tools.base import BaseTool, ToolResult, ToolSchema
from backend.tools.file_tool import _record_artifact_safely

_WORKSPACE_PROPERTY = {
    "type": "string",
    "description": "ABSOLUTE path to the project directory.",
}


def _check_workspace_path(
    tool: BaseTool, workspace_path: Optional[str]
) -> Tuple[Optional[Path], Optional[ToolResult]]:
    """校验 ``workspace_path`` 非空且为绝对路径，并做工作区边界检查。

    返回 ``(path, None)`` 表示通过；``(None, ToolResult)`` 表示拒绝。
    """
    if not isinstance(workspace_path, str) or not workspace_path.strip():
        return None, ToolResult(success=False, error="workspace_path_required")
    path = Path(workspace_path).expanduser()
    if not path.is_absolute():
        return None, ToolResult(
            success=False, error="workspace_path_absolute_required: 请传绝对路径"
        )
    blocked = tool._enforce_workspace(str(path))
    if blocked is not None:
        return None, blocked
    return path, None


class SoftwareCopyrightScanTool(BaseTool):
    """扫描项目代码，返回软著材料的统计与事实底座。"""

    requires_tool_context = False
    risk = RiskClass.READ

    def _build_schema(self) -> ToolSchema:
        return ToolSchema(
            name="software_copyright_scan",
            description=(
                "Scan a project directory for Chinese software copyright (软著) "
                "materials: returns file/line stats and the fact base used to draft "
                "the user manual (README summary, entry points, dependencies, module "
                "list). Call this first to inspect the project before generating "
                "materials."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "workspace_path": _WORKSPACE_PROPERTY,
                    "sub_dir": {
                        "type": "string",
                        "description": (
                            "Optional path relative to workspace_path to restrict "
                            "the scan root (must stay inside the workspace)."
                        ),
                    },
                    "extensions": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": 'File extensions to include (default ["py"]).',
                    },
                },
                "required": ["workspace_path"],
            },
        )

    def execute(
        self,
        workspace_path: Optional[str] = None,
        sub_dir: Optional[str] = None,
        extensions: Optional[Sequence[str]] = None,
        **kwargs: Any,
    ) -> ToolResult:
        path, blocked = _check_workspace_path(self, workspace_path)
        if blocked is not None:
            return blocked
        try:
            result = scan_project(
                str(path),
                sub_dir=sub_dir,
                extensions=list(extensions) if extensions else None,
            )
        except (OfficePathError, ValueError) as exc:
            return ToolResult(success=False, error=str(exc))
        except OSError as exc:
            return ToolResult(success=False, error=f"io_error: {exc}")
        return ToolResult(success=True, content=result)


class SoftwareCopyrightGenerateTool(BaseTool):
    """生成软著材料（源程序文档 + 用户说明书）。"""

    requires_tool_context = False
    risk = RiskClass.WRITE_LOCAL

    def _build_schema(self) -> ToolSchema:
        return ToolSchema(
            name="software_copyright_generate",
            description=(
                "Generate Chinese software copyright (软著) application materials "
                "from a code directory: a source-code listing docx (front 30 + "
                "back 30 pages at 50 lines/page, continuous line numbers, header "
                "with page fields) and a user manual docx (5-chapter draft from "
                "project facts, or custom blocks). Files are written to "
                "<workspace>/soft_copyright/ by default; an existing target is "
                "refused unless overwrite=true."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "workspace_path": _WORKSPACE_PROPERTY,
                    "software_name": {
                        "type": "string",
                        "description": (
                            "Registered software name (without version, e.g. "
                            "'示例软件'). Used for file names, cover and header."
                        ),
                    },
                    "version": {
                        "type": "string",
                        "description": (
                            "Version string such as 'V1.0'. Auto-detected from "
                            "pyproject.toml/package.json when omitted."
                        ),
                    },
                    "output_dir": {
                        "type": "string",
                        "description": (
                            "Output directory (relative to workspace_path, or an "
                            "absolute path inside the workspace). Defaults to "
                            "<workspace>/soft_copyright/."
                        ),
                    },
                    "sub_dir": {
                        "type": "string",
                        "description": (
                            "Optional path relative to workspace_path to restrict "
                            "the scanned source root."
                        ),
                    },
                    "extensions": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": 'File extensions to include (default ["py"]).',
                    },
                    "include_source": {
                        "type": "boolean",
                        "description": "Generate the source listing docx (default true).",
                    },
                    "include_manual": {
                        "type": "boolean",
                        "description": "Generate the user manual docx (default true).",
                    },
                    "lines_per_page": {
                        "type": "integer",
                        "minimum": 1,
                        "description": (
                            f"Lines per page for the listing (default "
                            f"{DEFAULT_LINES_PER_PAGE})."
                        ),
                    },
                    "pages_per_side": {
                        "type": "integer",
                        "minimum": 1,
                        "description": (
                            f"Pages taken from head and from tail (default "
                            f"{DEFAULT_PAGES_PER_SIDE})."
                        ),
                    },
                    "blocks": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "kind": {
                                    "type": "string",
                                    "enum": ["h1", "h2", "b", "p"],
                                },
                                "text": {"type": "string"},
                            },
                            "required": ["kind", "text"],
                        },
                        "description": (
                            "Optional custom manual blocks (h1/h2 headings, b bold "
                            "paragraphs, p body paragraphs) replacing the "
                            "fact-driven draft when provided."
                        ),
                    },
                    "overwrite": {
                        "type": "boolean",
                        "description": "Allow replacing existing output files.",
                    },
                },
                "required": ["workspace_path", "software_name"],
            },
        )

    def execute(
        self,
        workspace_path: Optional[str] = None,
        software_name: Optional[str] = None,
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
        **kwargs: Any,
    ) -> ToolResult:
        path, blocked = _check_workspace_path(self, workspace_path)
        if blocked is not None:
            return blocked
        if not isinstance(software_name, str) or not software_name.strip():
            return ToolResult(success=False, error="software_name_required")
        try:
            result = generate_materials(
                str(path),
                software_name=software_name,
                version=version,
                output_dir=output_dir,
                sub_dir=sub_dir,
                extensions=list(extensions) if extensions else None,
                include_source=bool(include_source),
                include_manual=bool(include_manual),
                lines_per_page=int(lines_per_page),
                pages_per_side=int(pages_per_side),
                blocks=blocks,
                overwrite=bool(overwrite),
            )
        except OutputTargetExistsError as exc:
            return ToolResult(success=False, error=str(exc))
        except (OfficePathError, ValueError) as exc:
            return ToolResult(success=False, error=str(exc))
        except OSError as exc:
            return ToolResult(success=False, error=f"io_error: {exc}")
        for key in ("source", "manual"):
            produced = result.get(key)
            if produced:
                final = Path(produced)
                try:
                    size = final.stat().st_size
                except OSError:
                    size = 0
                _record_artifact_safely(str(final), size, str(path))
        return ToolResult(success=True, content=result)


__all__ = ["SoftwareCopyrightGenerateTool", "SoftwareCopyrightScanTool"]
