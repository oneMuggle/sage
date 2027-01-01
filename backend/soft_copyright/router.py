# ruff: noqa: UP006, UP007, UP035, UP045
"""软著材料 —— REST 路由（router）。

挂载：``backend/main.py`` 中 ``app.include_router(create_soft_copyright_router())``。
端点（前缀 ``/api/v1/soft-copyright``）：

- ``POST /scan``            扫描统计 + 说明书事实底座
- ``POST /generate``        生成源程序文档 + 用户说明书
- ``POST /manual/generate`` 仅生成用户说明书（LLM 充实 blocks 的路径）

错误映射：``OutputTargetExistsError`` → 409；``OfficePathError`` /
``ValueError`` → 400。
"""
from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from backend.office.errors import OfficePathError

from .service import (
    OutputTargetExistsError,
    generate_manual,
    generate_materials,
    scan_project,
)

PREFIX = "/api/v1/soft-copyright"


class ScanRequest(BaseModel):
    """POST /scan 请求体。"""

    workspace_path: str = Field(min_length=1)
    sub_dir: Optional[str] = Field(default=None, max_length=500)
    extensions: Optional[List[str]] = None

    class Config:
        extra = "forbid"


class GenerateRequest(BaseModel):
    """POST /generate 请求体。"""

    workspace_path: str = Field(min_length=1)
    software_name: str = Field(min_length=1, max_length=200)
    version: Optional[str] = Field(default=None, max_length=50)
    output_dir: Optional[str] = Field(default=None, max_length=500)
    sub_dir: Optional[str] = Field(default=None, max_length=500)
    extensions: Optional[List[str]] = None
    include_source: bool = True
    include_manual: bool = True
    lines_per_page: int = Field(default=50, ge=1)
    pages_per_side: int = Field(default=30, ge=1)
    blocks: Optional[List[Any]] = None
    overwrite: bool = False

    class Config:
        extra = "forbid"


class ManualGenerateRequest(BaseModel):
    """POST /manual/generate 请求体。"""

    workspace_path: str = Field(min_length=1)
    software_name: str = Field(min_length=1, max_length=200)
    version: Optional[str] = Field(default=None, max_length=50)
    output_dir: Optional[str] = Field(default=None, max_length=500)
    blocks: Optional[List[Any]] = None
    overwrite: bool = False

    class Config:
        extra = "forbid"


def _call_service(func: Callable[..., Dict[str, Any]], **kwargs: Any) -> Dict[str, Any]:
    """调用服务函数并映射错误：已存在 → 409，路径/入参错误 → 400。"""
    try:
        return func(**kwargs)
    except OutputTargetExistsError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (OfficePathError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def create_soft_copyright_router() -> APIRouter:
    """创建软著材料路由（前缀 ``/api/v1/soft-copyright``）。"""
    router = APIRouter(prefix=PREFIX, tags=["soft-copyright"])

    @router.post("/scan")
    def scan_endpoint(payload: ScanRequest) -> Dict[str, Any]:
        """扫描项目：返回扫描统计与说明书事实。"""
        return _call_service(
            scan_project,
            workspace_path=payload.workspace_path,
            sub_dir=payload.sub_dir,
            extensions=payload.extensions,
        )

    @router.post("/generate")
    def generate_endpoint(payload: GenerateRequest) -> Dict[str, Any]:
        """生成软著材料（源程序文档 + 用户说明书）。"""
        return _call_service(
            generate_materials,
            workspace_path=payload.workspace_path,
            software_name=payload.software_name,
            version=payload.version,
            output_dir=payload.output_dir,
            sub_dir=payload.sub_dir,
            extensions=payload.extensions,
            include_source=payload.include_source,
            include_manual=payload.include_manual,
            lines_per_page=payload.lines_per_page,
            pages_per_side=payload.pages_per_side,
            blocks=payload.blocks,
            overwrite=payload.overwrite,
        )

    @router.post("/manual/generate")
    def manual_generate_endpoint(payload: ManualGenerateRequest) -> Dict[str, Any]:
        """仅生成用户说明书（LLM 充实内容后传 ``blocks``）。"""
        return _call_service(
            generate_manual,
            workspace_path=payload.workspace_path,
            software_name=payload.software_name,
            version=payload.version,
            output_dir=payload.output_dir,
            blocks=payload.blocks,
            overwrite=payload.overwrite,
        )

    return router


__all__ = ["PREFIX", "create_soft_copyright_router"]
