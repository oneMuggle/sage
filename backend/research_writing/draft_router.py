# ruff: noqa: UP006, UP007, UP035, UP045
"""写作草稿多版本留痕端点（P2-5）。

单独成文件是出于架构棘轮（主 router 已贴近 800 行上限），由
``create_writing_router`` 以子路由形式挂载。

- ``GET  /sessions/{session_id}/draft-versions``              版本列表（无正文）
- ``GET  /sessions/{session_id}/draft-versions/{version}``   版本全文
- ``POST /sessions/{session_id}/draft-versions/{version}/restore`` 恢复该版本
  （恢复 = 把旧草稿写回 draft，自动快照机制把这次恢复也记成新版本，
  旧版本永不被覆盖）

typing 一律 Py3.8 原生形态（``List`` / ``Any``）。
"""
from __future__ import annotations

import dataclasses
import uuid
from typing import Any, Callable, List

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel


class DraftVersionView(BaseModel):
    version: int
    char_count: int
    created_at: str


class DraftVersionDetailView(DraftVersionView):
    draft: str


class DraftVersionsResponse(BaseModel):
    session_id: str
    versions: List[DraftVersionView]


def create_writing_draft_router(
    writing_repo_factory: Callable[[], Any],
    session_to_dto: Callable[[Any], Any],
) -> APIRouter:
    """创建草稿多版本子路由（无额外前缀，随主 router 挂载）。"""
    router = APIRouter(tags=["research-writing"])

    def _load_session_or_404(repo: Any, session_id: uuid.UUID) -> Any:
        session = repo.get(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="写作会话不存在")
        return session

    @router.get(
        "/sessions/{session_id}/draft-versions",
        response_model=DraftVersionsResponse,
    )
    def list_draft_versions(session_id: uuid.UUID):
        repo = writing_repo_factory()
        _load_session_or_404(repo, session_id)
        rows = repo.list_draft_versions(session_id)
        return DraftVersionsResponse(
            session_id=str(session_id),
            versions=[DraftVersionView(**row) for row in rows],
        )

    @router.get(
        "/sessions/{session_id}/draft-versions/{version}",
        response_model=DraftVersionDetailView,
    )
    def get_draft_version(session_id: uuid.UUID, version: int):
        repo = writing_repo_factory()
        _load_session_or_404(repo, session_id)
        row = repo.get_draft_version(session_id, version)
        if row is None:
            raise HTTPException(
                status_code=404, detail=f"草稿版本不存在: {version}"
            )
        return DraftVersionDetailView(**row)

    @router.post(
        "/sessions/{session_id}/draft-versions/{version}/restore",
    )
    def restore_draft_version(session_id: uuid.UUID, version: int):
        repo = writing_repo_factory()
        session = _load_session_or_404(repo, session_id)
        row = repo.get_draft_version(session_id, version)
        if row is None:
            raise HTTPException(
                status_code=404, detail=f"草稿版本不存在: {version}"
            )
        updated = dataclasses.replace(session, draft=row["draft"])
        repo.update_session(updated)
        return session_to_dto(repo.get(session_id))

    return router


__all__ = [
    "DraftVersionDetailView",
    "DraftVersionView",
    "DraftVersionsResponse",
    "create_writing_draft_router",
]
