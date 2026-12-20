"""定稿 AI 使用声明端点子路由：venue 清单 + 按会话事实确定性渲染声明草稿。

单独成文件是出于架构棘轮（主 router 已接近 800 行上限），由
``create_writing_router`` 以子路由形式挂载。不依赖 LLM（确定性渲染）；
流水线产物链读取失败 fail-open（只用写作会话自身的事实）。
"""

from __future__ import annotations

import inspect
import logging
import uuid
from typing import Any, Callable, List, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from backend.research_writing.ai_disclosure import (
    affected_sections,
    collect_disclosure_uses,
    list_venue_options,
    normalize_venue,
    render_ai_disclosure,
)

logger = logging.getLogger(__name__)


class AIDisclosureVenueDTO(BaseModel):
    """venue 下拉选项。"""

    key: str
    name: str
    language: str
    placement: str


class AIDisclosureRequest(BaseModel):
    """AI 使用声明请求：``venue`` 可选（默认通用）；``tool_name`` 可自定义工具名。"""

    venue: Optional[str] = "generic"
    tool_name: Optional[str] = None


class AIDisclosureUseDTO(BaseModel):
    key: str
    label: str


class AIDisclosureResponse(BaseModel):
    venue: str
    venue_name: str
    language: str
    placement: str
    statement: str
    uses: List[AIDisclosureUseDTO]
    required_elements: List[str]
    authorship_rule: str
    policy_note: str
    source_url: str
    access_date: str


def _default_artifact_lister(project_id: str) -> Any:
    """缺省产物链读取：SQLite（按请求惰性建库；测试可注入替身）。"""
    from backend.data.database import get_database
    from backend.research_pipeline.artifacts import (
        PipelineArtifactRepository,
        SqliteArtifactStore,
    )

    repo = PipelineArtifactRepository(get_database())
    repo.ensure_schema()
    return SqliteArtifactStore(repo).list(project_id)


def create_ai_disclosure_router(
    writing_repo_factory: Callable[[], Any],
    artifact_lister: Optional[Callable[[str], Any]] = None,
) -> APIRouter:
    """创建 AI 使用声明子路由（无额外前缀，随主 router 挂载）。"""
    router = APIRouter(tags=["research-writing"])

    async def _list_artifacts(project_id: str) -> List[Any]:
        if not project_id:
            return []
        lister = artifact_lister or _default_artifact_lister
        try:
            result = lister(project_id)
            if inspect.isawaitable(result):
                result = await result
            return list(result or [])
        except Exception as exc:  # noqa: BLE001 — 产物链读取失败 fail-open
            logger.warning("AI 使用声明读取产物链失败（fail-open）: %s", exc)
            return []

    @router.get(
        "/ai-disclosure/venues", response_model=List[AIDisclosureVenueDTO]
    )
    def list_ai_disclosure_venues():
        """列出可选的 venue 披露政策（常用清单）。"""
        return list_venue_options()

    @router.post(
        "/sessions/{session_id}/ai-disclosure",
        response_model=AIDisclosureResponse,
    )
    async def generate_ai_disclosure(
        session_id: uuid.UUID, body: Optional[AIDisclosureRequest] = None
    ):
        """按 venue 政策确定性渲染 AI 使用声明草稿（依据会话 + 流水线产物事实）。"""
        request = body or AIDisclosureRequest()
        venue_raw = request.venue if request.venue is not None else "generic"
        try:
            venue = normalize_venue(venue_raw)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        repo = writing_repo_factory()
        session = repo.get(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="写作会话不存在")
        artifacts: List[Any] = []
        workspace_id = getattr(session, "workspace_id", None)
        if workspace_id:
            artifacts = await _list_artifacts(str(workspace_id))
        uses = collect_disclosure_uses(session, artifacts)
        if not uses:
            raise HTTPException(
                status_code=409,
                detail="未检测到 AI 使用记录（无大纲 / 分节生成、审稿、检查等记录）",
            )
        return render_ai_disclosure(
            uses,
            affected_sections(session),
            venue=venue,
            tool_name=request.tool_name,
        )

    return router


__all__ = [
    "AIDisclosureRequest",
    "AIDisclosureResponse",
    "AIDisclosureUseDTO",
    "AIDisclosureVenueDTO",
    "create_ai_disclosure_router",
]
