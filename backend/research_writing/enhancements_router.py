"""写作增强端点子路由：风格校准（style-profile）、双语摘要（bilingual-abstract）与
定稿演示文稿（presentation）。

单独成文件是出于架构棘轮（主 router 已接近 800 行上限），由
``create_writing_router`` 以子路由形式挂载。会话级端点返回更新后的
``WritingSessionDTO``（由调用方注入 ``session_to_dto`` 构造，避免循环导入）。
"""

from __future__ import annotations

import base64
import dataclasses
import tempfile
import uuid
from typing import Any, Callable, Dict, List, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from backend.research_writing.bilingual_abstract import (
    DEFAULT_LANGUAGE_PAIR,
    generate_bilingual_abstract,
    validate_language_pair,
)
from backend.research_writing.presentation import (
    PPTX_MIME,
    PresentationParseError,
    build_pptx_from_outline,
    generate_presentation_outline,
    normalize_presentation_kind,
    presentation_filename,
)
from backend.research_writing.presentation_qa import inspect_pptx_bytes
from backend.research_writing.style_profile import build_style_profile


class StyleProfileRequest(BaseModel):
    """风格校准请求：用户历史稿件样本（1-5 篇，建议 3 篇以上）。"""

    samples: List[str]


class BilingualAbstractRequest(BaseModel):
    """双语摘要请求（当前仅支持 zh-en）。"""

    language_pair: str = DEFAULT_LANGUAGE_PAIR


class PresentationRequest(BaseModel):
    """定稿演示文稿请求：``talk``（汇报 PPT）/ ``poster``（海报 PPT，单页）。"""

    kind: str = "talk"


class PresentationResponse(BaseModel):
    filename: str
    mime: str = PPTX_MIME
    content_base64: str
    slide_count: int
    kind: str
    title: str
    #: P2-4 实测 QA：文本框 fullRatio 五档 + 溢出清单（advisory）。
    qa: Optional[Dict[str, Any]] = None


def _render_presentation_pptx(outline: Dict[str, Any]) -> bytes:
    """同步构建 PPTX 到临时目录并读回 bytes（在线程池执行，避免阻塞事件循环）。"""
    with tempfile.TemporaryDirectory() as tmpdir:
        pptx_path = build_pptx_from_outline(outline, output_dir=tmpdir)
        return pptx_path.read_bytes()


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

    @router.post(
        "/sessions/{session_id}/presentation",
        response_model=PresentationResponse,
    )
    async def generate_session_presentation(
        session_id: uuid.UUID, body: PresentationRequest
    ):
        """从已汇编稿件抽取演示大纲并构建 .pptx（汇报 talk / 海报 poster）。"""
        try:
            kind = normalize_presentation_kind(body.kind)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        repo = writing_repo_factory()
        session = _load_session_or_404(repo, session_id)
        draft = (session.draft or "").strip()
        if not draft:
            raise HTTPException(
                status_code=409, detail="稿件尚未汇编，无法生成演示文稿"
            )
        llm = llm_resolver()
        if llm is None:
            raise HTTPException(status_code=503, detail="未配置可用的 LLM 模型")
        try:
            outline = await generate_presentation_outline(llm, draft, kind)
        except PresentationParseError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        try:
            payload = await run_in_threadpool(_render_presentation_pptx, outline)
        except Exception as exc:  # noqa: BLE001 — PPTX 构建失败统一 500
            raise HTTPException(
                status_code=500, detail=f"PPTX 构建失败: {exc}"
            ) from exc
        qa = await run_in_threadpool(inspect_pptx_bytes, payload)
        return PresentationResponse(
            filename=presentation_filename(session.title, kind),
            mime=PPTX_MIME,
            content_base64=base64.b64encode(payload).decode("ascii"),
            slide_count=len(outline["slides"]),
            kind=kind,
            title=outline["title"],
            qa=qa,
        )

    return router


__all__ = [
    "BilingualAbstractRequest",
    "PresentationRequest",
    "PresentationResponse",
    "StyleProfileRequest",
    "create_writing_enhancements_router",
]
