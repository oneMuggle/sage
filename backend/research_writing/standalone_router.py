"""单环节大纲生成路由（POST /api/v1/research-writing/standalone/outline）。

不依赖 ideation 会话 / 写作会话：以研究问题（+ 可选模板 + 可选项目文献池）
直接调用 OutlineArchitect。文献池取项目产物链最新护照（papers / claims /
outline_hint），装载失败 fail-open 按空池继续。

单独成文件是出于架构棘轮（主 router 已接近 800 行上限），由
``create_writing_router`` 以子路由形式挂载。
"""

from __future__ import annotations

import logging
import uuid
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from backend.research_ideation.models import RQBrief
from backend.research_writing.bilingual_abstract import (
    DEFAULT_LANGUAGE_PAIR,
    generate_bilingual_abstract,
    validate_language_pair,
)
from backend.research_writing.models import WritingSession, WritingSessionStatus
from backend.research_writing.outline import OutlineArchitect
from backend.research_writing.templates import get_template

log = logging.getLogger(__name__)

StandalonePapersProvider = Callable[
    [str],
    Awaitable[Tuple[List[Any], List[Dict[str, Any]], Optional[Dict[str, Any]]]],
]


class StandaloneOutlineRequest(BaseModel):
    research_question: str
    template_id: Optional[str] = None
    #: 可选：项目 ID；提供时用其最新护照文献池做大纲文献绑定。
    project_id: Optional[str] = None


class StandaloneOutlineResponse(BaseModel):
    title: str
    template_id: str
    paper_count: int
    sections: List[dict]
    rejected_keys: List[str]


class StandaloneBilingualAbstractRequest(BaseModel):
    draft: str
    language_pair: str = DEFAULT_LANGUAGE_PAIR


async def load_standalone_writing_papers(
    project_id: str,
    artifact_store_getter: Callable[[], Any],
) -> Tuple[List[Any], List[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """从产物链最新护照装载 (papers, claims, outline_hint)；无护照返回空池。"""
    from backend.literature.pipeline_models import paper_record_from_dict
    from backend.literature.run_store import read_json, read_jsonl
    from backend.research_pipeline.artifacts import passport_root

    root = await passport_root(artifact_store_getter(), project_id)
    if root is None:
        return [], [], None
    try:
        rows = read_jsonl(root / "papers.jsonl")
    except (OSError, ValueError):
        rows = []
    papers: List[Any] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        try:
            papers.append(paper_record_from_dict(row))
        except ValueError:
            continue
    claims: List[Dict[str, Any]] = []
    claims_path = root / "claims.jsonl"
    if claims_path.is_file():
        try:
            claims = [row for row in read_jsonl(claims_path) if isinstance(row, dict)]
        except (OSError, ValueError):
            claims = []
    outline_raw = read_json(root / "outline.json", default=None)
    outline_hint = outline_raw if isinstance(outline_raw, dict) else None
    return papers, claims, outline_hint


async def _default_papers_provider(
    project_id: str,
) -> Tuple[List[Any], List[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """生产默认：按当前数据库定位产物链（与 main 的 SQLite 仓储同源）。"""

    def _store() -> Any:
        from backend.data.database import get_database
        from backend.research_pipeline.artifacts import (
            PipelineArtifactRepository,
            SqliteArtifactStore,
        )

        repo = PipelineArtifactRepository(get_database())
        repo.ensure_schema()
        return SqliteArtifactStore(repo)

    return await load_standalone_writing_papers(project_id, _store)


def create_standalone_writing_router(
    outline_agent_factory: Callable[[], OutlineArchitect],
    standalone_papers_provider: Optional[StandalonePapersProvider] = None,
    llm_resolver: Optional[Callable[[], Any]] = None,
) -> APIRouter:
    router = APIRouter(prefix="/standalone", tags=["research-writing"])
    provider = standalone_papers_provider or _default_papers_provider

    @router.post("/outline", response_model=StandaloneOutlineResponse)
    async def standalone_outline(body: StandaloneOutlineRequest):
        """单环节大纲生成：不依赖 ideation 会话 / 写作会话；文献池可选。"""
        question = (body.research_question or "").strip()
        if not question:
            raise HTTPException(status_code=400, detail="research_question 不能为空")
        papers: List[Any] = []
        claims: List[Dict[str, Any]] = []
        outline_hint: Optional[Dict[str, Any]] = None
        if body.project_id:
            try:
                papers, claims, outline_hint = await provider(body.project_id)
            except Exception as exc:  # noqa: BLE001 — 文献池装载失败 fail-open
                log.warning(
                    "单环节大纲装载项目文献池失败，按空池继续: project=%s err=%s",
                    body.project_id,
                    exc,
                )
        brief = RQBrief(
            research_question=question,
            hypotheses=(),
            key_concepts=(),
            method_hints=(),
            seed_literature=(),
            user_intent="exploratory",
        )
        agent = outline_agent_factory()
        template_id = body.template_id
        if template_id:
            try:
                template = get_template(template_id)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        else:
            template_id = await agent.select_template(brief, papers)
            try:
                template = get_template(template_id)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        session = WritingSession(
            id=uuid.uuid4(),
            workspace_id=None,
            workspace_path="",
            ideation_session_id=None,
            passport_dir=None,
            template_id=template_id,
            title=question[:120],
            status=WritingSessionStatus.DRAFTING,
            outline=None,
        )
        try:
            outline = await agent.generate_outline(
                session=session,
                brief=brief,
                template=template,
                papers=papers,
                outline_hint=outline_hint,
                claims=claims,
            )
        except (RuntimeError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return StandaloneOutlineResponse(
            title=outline.title,
            template_id=template_id,
            paper_count=len(papers),
            sections=[
                {
                    "id": section.id,
                    "title": section.title,
                    "summary": section.summary,
                    "source_keys": list(section.source_keys),
                    "order": section.order,
                }
                for section in outline.sections
            ],
            rejected_keys=list(outline.rejected_keys),
        )

    @router.post("/bilingual-abstract")
    async def standalone_bilingual_abstract(
        body: StandaloneBilingualAbstractRequest,
    ):
        """单环节双语摘要：不依赖会话；空稿 / 非法语言对 400、无 LLM 503。"""
        draft = (body.draft or "").strip()
        if not draft:
            raise HTTPException(status_code=400, detail="draft 不能为空")
        try:
            language_pair = validate_language_pair(body.language_pair)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if llm_resolver is None:
            raise HTTPException(status_code=503, detail="未配置可用的 LLM 模型")
        llm = llm_resolver()
        if llm is None:
            raise HTTPException(status_code=503, detail="未配置可用的 LLM 模型")
        try:
            result = await generate_bilingual_abstract(llm, draft, language_pair)
        except RuntimeError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return result.to_dict()

    return router


__all__ = [
    "StandaloneBilingualAbstractRequest",
    "StandaloneOutlineRequest",
    "StandaloneOutlineResponse",
    "StandalonePapersProvider",
    "create_standalone_writing_router",
    "load_standalone_writing_papers",
]
