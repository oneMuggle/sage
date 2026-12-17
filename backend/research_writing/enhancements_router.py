"""写作增强端点子路由：风格校准（style-profile）与双语摘要（bilingual-abstract）。

单独成文件是出于架构棘轮（主 router 已接近 800 行上限），由
``create_writing_router`` 以子路由形式挂载。会话级端点返回更新后的
``WritingSessionDTO``（由调用方注入 ``session_to_dto`` 构造，避免循环导入）。
"""

from __future__ import annotations

import dataclasses
import uuid
from typing import Any, Callable, List

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from backend.research_writing.bilingual_abstract import (
    DEFAULT_LANGUAGE_PAIR,
    generate_bilingual_abstract,
    validate_language_pair,
)
from backend.research_writing.style_profile import build_style_profile


class StyleProfileRequest(BaseModel):
    """风格校准请求：用户历史稿件样本（1-5 篇，建议 3 篇以上）。"""

    samples: List[str]


class BilingualAbstractRequest(BaseModel):
    """双语摘要请求（当前仅支持 zh-en）。"""

    language_pair: str = DEFAULT_LANGUAGE_PAIR


def create_writing_enhancements_router(
    writing_repo_factory: Callable[[], Any],
    llm_resolver: Callable[[], Any],
    session_to_dto: Callable[[Any], Any],
) -> APIRouter:
    """创建写作增强子路由（无额外前缀，随主 router 挂载）。"""
    router = APIRouter(tags=["research-writing"])

    def _load_session_or_404(repo: Any, session_id: uuid.UUID) -> Any:
        session = repo.get(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="写作会话不存在")
        return session

    @router.post("/sessions/{session_id}/style-profile")
    def set_style_profile(session_id: uuid.UUID, body: StyleProfileRequest):
        """从历史稿件样本确定性提取风格画像并存到会话（软性指引，后续章节生成生效）。"""
        samples = [
            sample for sample in (body.samples or []) if isinstance(sample, str)
        ]
        repo = writing_repo_factory()
        session = _load_session_or_404(repo, session_id)
        try:
            profile = build_style_profile(samples)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        updated = dataclasses.replace(session, style_profile=profile.to_dict())
        repo.update_session(updated)
        return session_to_dto(repo.get(session_id))

    @router.delete("/sessions/{session_id}/style-profile")
    def clear_style_profile(session_id: uuid.UUID):
        """清除会话上的风格校准画像。"""
        repo = writing_repo_factory()
        latest = _load_session_or_404(repo, session_id)
        updated = dataclasses.replace(latest, style_profile=None)
        repo.update_session(updated)
        return session_to_dto(repo.get(session_id))

    @router.post("/sessions/{session_id}/bilingual-abstract")
    async def generate_session_bilingual_abstract(
        session_id: uuid.UUID, body: BilingualAbstractRequest
    ):
        """从已汇编草稿独立撰写中英文摘要 + 关键词并持久化到会话。"""
        try:
            language_pair = validate_language_pair(body.language_pair)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        repo = writing_repo_factory()
        session = _load_session_or_404(repo, session_id)
        draft = (session.draft or "").strip()
        if not draft:
            raise HTTPException(
                status_code=409, detail="稿件尚未汇编，无法生成双语摘要"
            )
        llm = llm_resolver()
        if llm is None:
            raise HTTPException(status_code=503, detail="未配置可用的 LLM 模型")
        try:
            abstract = await generate_bilingual_abstract(llm, draft, language_pair)
        except RuntimeError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        # LLM 调用期间会话可能被并发更新（如风格校准/重新汇编）或删除：写回前重读最新快照。
        latest = _load_session_or_404(repo, session_id)
        updated = dataclasses.replace(
            latest, bilingual_abstract=abstract.to_dict()
        )
        repo.update_session(updated)
        return session_to_dto(repo.get(session_id))

    return router


__all__ = [
    "BilingualAbstractRequest",
    "StyleProfileRequest",
    "create_writing_enhancements_router",
]
