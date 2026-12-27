"""论文结构化写作 REST API 路由（PR A：模板 + 大纲）。

五个端点：
- GET  /templates                      列出可用写作模板
- POST /sessions                       创建写作会话（装载 brief + passport）
- GET  /sessions/{id}                  获取写作会话（含分节状态）
- POST /sessions/{id}/outline          生成 / 重生成大纲
- POST /sessions/{id}/outline/confirm  确认大纲，进入 writing 状态
"""

from __future__ import annotations

import base64
import dataclasses
import logging
import re
import uuid
from datetime import datetime, timezone
from typing import Callable, List, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from backend.research_writing.anti_leakage import extract_material_gaps
from backend.research_writing.assembler import AssemblerError, assemble_draft
from backend.research_writing.disclosure_router import (
    create_ai_disclosure_router,
)
from backend.research_writing.docx_export import render_docx
from backend.research_writing.draft_router import create_writing_draft_router
from backend.research_writing.enhancements_router import (
    create_writing_enhancements_router,
)
from backend.research_writing.inputs import (
    InputError,
    load_passport,
    load_writing_inputs,
)
from backend.research_writing.latex_export import render_latex_bundle
from backend.research_writing.models import (
    SectionState,
    SectionStatus,
    WritingOutline,
    WritingSession,
    WritingSessionStatus,
)
from backend.research_writing.outline import OutlineArchitect
from backend.research_writing.quality_check import check_writing_quality
from backend.research_writing.references import format_draft_with_references
from backend.research_writing.section_writer import (
    count_words,
    verify_section_citations,
)
from backend.research_writing.standalone_router import (
    StandalonePapersProvider,
    create_standalone_writing_router,
)
from backend.research_writing.store import WritingSessionRepository
from backend.research_writing.templates import get_template, list_templates

log = logging.getLogger(__name__)

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
MARKDOWN_MIME = "text/markdown;charset=utf-8"
_FILENAME_BAD_RE = re.compile(r'[\\/:*?"<>|\r\n\t]+')


class SectionTemplateDTO(BaseModel):
    id: str
    title: str
    order: int
    guidance: str
    target_words: dict
    requires_citations: bool
    min_sources: int


class TemplateDTO(BaseModel):
    id: str
    name: str
    description: str
    sections: List[SectionTemplateDTO]


class SectionStateDTO(BaseModel):
    section_id: str
    position: int
    status: str
    content: str
    word_count: int
    verification: Optional[dict]
    quality: Optional[dict] = None
    updated_at: str


class WritingOutlineDTO(BaseModel):
    title: str
    sections: List[dict]
    rejected_keys: List[str]


class WritingSessionDTO(BaseModel):
    id: str
    workspace_id: Optional[str]
    ideation_session_id: Optional[str]
    passport_dir: Optional[str]
    template_id: Optional[str]
    title: str
    status: str
    outline: Optional[WritingOutlineDTO]
    sections: List[SectionStateDTO]
    draft: str = ""
    style_profile: Optional[dict] = None
    bilingual_abstract: Optional[dict] = None
    material_gaps: List[dict] = []
    created_at: str
    updated_at: str


class CreateSessionRequest(BaseModel):
    ideation_session_id: str
    passport_dir: str
    workspace_id: Optional[str] = None
    workspace_path: str
    template_id: Optional[str] = None


class GenerateOutlineRequest(BaseModel):
    template_id: Optional[str] = None


class GenerateSectionRequest(BaseModel):
    #: agentic 分节写作工具循环迭代上限（可选，1–50；缺省用环境默认 6）
    max_iterations: Optional[int] = Field(default=None, ge=1, le=50)


class ConfirmOutlineRequest(BaseModel):
    title: Optional[str] = None


class SaveSectionRequest(BaseModel):
    content: str


class ImportDraftRequest(BaseModel):
    workspace_path: str
    workspace_id: Optional[str] = None
    title: Optional[str] = None
    draft: str
    passport_dir: Optional[str] = None


class ExportRequest(BaseModel):
    style: str = "apa"
    format: str = "docx"


class ExportSessionResponse(BaseModel):
    filename: str
    mime: str
    content_base64: str
    style: str
    format: str
    reference_count: int
    unknown_keys: List[str]


def create_writing_router(
    writing_repo_factory: Callable[[], WritingSessionRepository],
    ideation_repo_factory: Callable[[], object],
    outline_agent_factory: Callable[[], OutlineArchitect],
    section_writer_factory: Optional[Callable[[], object]] = None,
    standalone_papers_provider: Optional[StandalonePapersProvider] = None,
) -> APIRouter:
    router = APIRouter(
        prefix="/api/v1/research-writing",
        tags=["research-writing"],
    )

    def _require_writer():
        if section_writer_factory is None:
            raise HTTPException(
                status_code=503, detail="分节写作未启用（未配置 LLM）"
            )
        try:
            return section_writer_factory()
        except HTTPException:
            raise
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(
                status_code=503, detail=f"LLM 不可用: {exc}"
            ) from exc

    def _require_llm():
        writer = _require_writer()
        llm = getattr(writer, "llm", None)
        if llm is None:
            raise HTTPException(status_code=503, detail="未配置可用的 LLM 模型")
        return llm

    @router.get("/templates", response_model=List[TemplateDTO])
    def templates_endpoint():
        return [_template_to_dto(t) for t in list_templates()]

    @router.post("/sessions", response_model=WritingSessionDTO)
    async def create_session(body: CreateSessionRequest):
        ideation_repo = ideation_repo_factory()
        try:
            inputs = load_writing_inputs(
                ideation_session_id=body.ideation_session_id,
                passport_dir=body.passport_dir,
                workspace_path=body.workspace_path,
                repository=ideation_repo,
            )
        except InputError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc

        template_id = body.template_id
        if template_id:
            try:
                get_template(template_id)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc

        session = WritingSession(
            id=uuid.uuid4(),
            workspace_id=body.workspace_id,
            workspace_path=body.workspace_path,
            ideation_session_id=body.ideation_session_id,
            passport_dir=inputs.passport.passport_dir,
            template_id=template_id,
            title=inputs.brief.research_question,
            status=WritingSessionStatus.DRAFTING,
            outline=None,
        )
        repo = writing_repo_factory()
        repo.create(session)
        return _session_to_dto(repo.get(session.id))

    @router.post("/sessions/import", response_model=WritingSessionDTO)
    def import_draft(body: ImportDraftRequest):
        draft = (body.draft or "").strip()
        if not draft:
            raise HTTPException(status_code=400, detail="稿件内容不能为空")
        workspace_path = (body.workspace_path or "").strip()
        if not workspace_path:
            raise HTTPException(status_code=400, detail="workspace_path 不能为空")
        title = (body.title or "").strip() or _derive_import_title(draft)
        now = datetime.now(timezone.utc)  # noqa: UP017
        session = WritingSession(
            id=uuid.uuid4(),
            workspace_id=body.workspace_id,
            workspace_path=workspace_path,
            ideation_session_id=None,
            passport_dir=(body.passport_dir or "").strip() or None,
            template_id=None,
            title=title,
            status=WritingSessionStatus.ASSEMBLED,
            outline=None,
            sections=(),
            draft=draft,
            created_at=now,
            updated_at=now,
        )
        repo = writing_repo_factory()
        repo.create(session)
        repo.update_session(session)
        return _session_to_dto(repo.get(session.id))

    @router.get("/sessions/{session_id}", response_model=WritingSessionDTO)
    def get_session(session_id: uuid.UUID):
        repo = writing_repo_factory()
        session = repo.get(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="写作会话不存在")
        return _session_to_dto(session)

    @router.post(
        "/sessions/{session_id}/outline",
        response_model=WritingSessionDTO,
    )
    async def generate_outline(
        session_id: uuid.UUID,
        body: GenerateOutlineRequest,
    ):
        repo = writing_repo_factory()
        session = repo.get(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="写作会话不存在")
        if session.status not in (
            WritingSessionStatus.DRAFTING,
            WritingSessionStatus.OUTLINED,
        ):
            raise HTTPException(
                status_code=409,
                detail=f"大纲不能在 {session.status.value} 状态下生成",
            )

        ideation_repo = ideation_repo_factory()
        try:
            inputs = load_writing_inputs(
                ideation_session_id=session.ideation_session_id or "",
                passport_dir=session.passport_dir or "",
                workspace_path=session.workspace_path,
                repository=ideation_repo,
            )
        except InputError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc

        agent = outline_agent_factory()
        template_id = body.template_id or session.template_id
        if template_id:
            try:
                template = get_template(template_id)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        else:
            template_id = await agent.select_template(
                inputs.brief, inputs.passport.papers
            )
            template = get_template(template_id)

        try:
            outline = await agent.generate_outline(
                session=session,
                brief=inputs.brief,
                template=template,
                papers=inputs.passport.papers,
                outline_hint=inputs.passport.outline_hint,
                claims=inputs.passport.claims,
            )
        except RuntimeError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        updated = dataclasses.replace(
            session,
            template_id=template_id,
            status=WritingSessionStatus.OUTLINED,
            outline=outline,
        )
        repo.update_session(updated)

        return _session_to_dto(repo.get(session_id))

    @router.post(
        "/sessions/{session_id}/outline/confirm",
        response_model=WritingSessionDTO,
    )
    def confirm_outline(
        session_id: uuid.UUID,
        body: ConfirmOutlineRequest,
    ):
        repo = writing_repo_factory()
        session = repo.get(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="写作会话不存在")
        if session.outline is None:
            raise HTTPException(status_code=409, detail="大纲尚未生成，无法确认")
        if session.status not in (
            WritingSessionStatus.OUTLINED,
            WritingSessionStatus.WRITING,
        ):
            raise HTTPException(
                status_code=409,
                detail="大纲确认只能在 outlined / writing 状态下进行",
            )
        title = body.title.strip() if body.title else session.title
        updated = dataclasses.replace(
            session,
            title=title or session.title,
            status=WritingSessionStatus.WRITING,
        )
        repo.update_session(updated)
        repo.ensure_section_rows(session_id, updated.outline.sections)
        return _session_to_dto(repo.get(session_id))

    @router.get("/sessions", response_model=List[WritingSessionDTO])
    def list_sessions(workspace_path: str, limit: int = 50):
        if not workspace_path.strip():
            raise HTTPException(status_code=400, detail="workspace_path 必填")
        repo = writing_repo_factory()
        sessions = repo.list_sessions_by_workspace(
            workspace_path.strip(), limit=limit
        )
        return [_session_to_dto(session) for session in sessions]

    def _load_session_or_404(repo, session_id):
        session = repo.get(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="写作会话不存在")
        return session

    def _plan_and_template_section(session, section_id):
        if session.outline is None:
            raise HTTPException(status_code=409, detail="大纲尚未生成")
        plan = next(
            (item for item in session.outline.sections if item.id == section_id),
            None,
        )
        if plan is None:
            raise HTTPException(
                status_code=404, detail=f"章节不在大纲中: {section_id}"
            )
        template_section = None
        if session.template_id:
            try:
                template = get_template(session.template_id)
            except ValueError as exc:
                raise HTTPException(
                    status_code=409, detail=f"模板缺失: {exc}"
                ) from exc
            template_section = template.section_by_id(section_id)
        return plan, template_section

    def _section_inputs(session):
        try:
            return load_writing_inputs(
                ideation_session_id=session.ideation_session_id or "",
                passport_dir=session.passport_dir or "",
                workspace_path=session.workspace_path,
                repository=ideation_repo_factory(),
            )
        except InputError as exc:
            raise HTTPException(
                status_code=exc.status_code, detail=str(exc)
            ) from exc

    def _export_papers(session):
        """导出用文献池：fail-open——无护照/装载失败返回空（References 为空）。"""
        if not session.passport_dir:
            return ()
        try:
            return load_passport(session.passport_dir, session.workspace_path).papers
        except InputError as exc:
            log.warning(
                "导出时护照装载失败，参考文献列表将为空: session=%s err=%s",
                session.id,
                exc,
            )
            return ()

    @router.post(
        "/sessions/{session_id}/sections/{section_id}/generate",
        response_model=SectionStateDTO,
    )
    async def generate_section(
        session_id: uuid.UUID,
        section_id: str,
        body: Optional[GenerateSectionRequest] = None,
    ):
        repo = writing_repo_factory()
        session = _load_session_or_404(repo, session_id)
        if session.status != WritingSessionStatus.WRITING:
            raise HTTPException(
                status_code=409,
                detail=f"分节写作需要 writing 状态，当前为 {session.status.value}",
            )
        plan, template_section = _plan_and_template_section(session, section_id)
        inputs = _section_inputs(session)
        writer = _require_writer()
        from backend.research_writing import agent_writer
        from backend.services import fulltext_retriever

        fulltext_hits = await fulltext_retriever.aretrieve(
            inputs.passport.passport_dir,
            inputs.passport.papers,
            f"{plan.title}\n{plan.summary or ''}",
            allowed_keys=plan.source_keys,
        )
        draft = None
        if agent_writer.agentic_enabled():
            draft = await agent_writer.write_section_with_tools(
                inputs.brief,
                plan,
                template_section=template_section,
                papers=inputs.passport.papers,
                claims=inputs.passport.claims,
                fulltext_hits=fulltext_hits,
                workspace_path=session.workspace_path,
                style_profile=session.style_profile,
                max_iterations_override=(
                    body.max_iterations if body is not None else None
                ),
            )
        if draft is None:
            draft = await writer.generate(
                inputs.brief,
                plan,
                template_section=template_section,
                papers=inputs.passport.papers,
                claims=inputs.passport.claims,
                fulltext_hits=fulltext_hits,
                style_profile=session.style_profile,
            )
        state = SectionState(
            section_id=section_id,
            position=plan.order,
            status=SectionStatus.DRAFTED,
            content=draft.content,
            word_count=draft.word_count,
            verification=draft.verification,
            updated_at=datetime.now(timezone.utc),  # noqa: UP017
        )
        repo.upsert_section(session.id, state)
        repo.update_session(session)
        return _section_to_dto(state, template_section)

    @router.put(
        "/sessions/{session_id}/sections/{section_id}",
        response_model=SectionStateDTO,
    )
    def save_section(
        session_id: uuid.UUID, section_id: str, body: SaveSectionRequest
    ):
        repo = writing_repo_factory()
        session = _load_session_or_404(repo, session_id)
        plan, template_section = _plan_and_template_section(session, section_id)
        content = body.content.strip()
        requires, min_sources = _resolve_citation_requirements(template_section)
        verification = verify_section_citations(
            content,
            plan.source_keys,
            requires_citations=requires,
            min_sources=min_sources,
        )
        state = SectionState(
            section_id=section_id,
            position=plan.order,
            status=SectionStatus.DRAFTED,  # 编辑后回到待确认
            content=content,
            word_count=count_words(content),
            verification=verification,
            updated_at=datetime.now(timezone.utc),  # noqa: UP017
        )
        repo.upsert_section(session.id, state)
        repo.update_session(session)
        return _section_to_dto(state, template_section)

    @router.post(
        "/sessions/{session_id}/sections/{section_id}/confirm",
        response_model=SectionStateDTO,
    )
    def confirm_section(session_id: uuid.UUID, section_id: str):
        repo = writing_repo_factory()
        session = _load_session_or_404(repo, session_id)
        plan, template_section = _plan_and_template_section(session, section_id)
        state = repo.get_section(session_id, section_id)
        if state is None or state.status == SectionStatus.PENDING:
            raise HTTPException(
                status_code=409, detail="章节尚未生成，无法确认"
            )
        requires, min_sources = _resolve_citation_requirements(template_section)
        verification = verify_section_citations(
            state.content,
            plan.source_keys,
            requires_citations=requires,
            min_sources=min_sources,
        )
        if not verification["ok"]:
            raise HTTPException(
                status_code=422,
                detail={"message": "引用核验未通过", "findings": verification},
            )
        confirmed = dataclasses.replace(
            state,
            status=SectionStatus.REVIEWED,
            verification=verification,
            updated_at=datetime.now(timezone.utc),  # noqa: UP017
        )
        repo.upsert_section(session.id, confirmed)
        repo.update_session(session)
        return _section_to_dto(confirmed, template_section)

    @router.post(
        "/sessions/{session_id}/assemble", response_model=WritingSessionDTO
    )
    def assemble_session(session_id: uuid.UUID):
        repo = writing_repo_factory()
        session = _load_session_or_404(repo, session_id)
        try:
            draft = assemble_draft(session)
        except AssemblerError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        updated = dataclasses.replace(
            session,
            draft=draft,
            status=WritingSessionStatus.ASSEMBLED,
            # 重新汇编且草稿变化时旧双语摘要失效（需基于新稿重新生成）。
            bilingual_abstract=(
                session.bilingual_abstract
                if draft == session.draft
                else None
            ),
        )
        repo.update_session(updated)
        return _session_to_dto(repo.get(session_id))

    @router.post(
        "/sessions/{session_id}/export", response_model=ExportSessionResponse
    )
    def export_session(session_id: uuid.UUID, body: ExportRequest):
        repo = writing_repo_factory()
        session = _load_session_or_404(repo, session_id)
        if not (session.draft or "").strip():
            raise HTTPException(status_code=409, detail="稿件尚未汇编，无法导出")
        fmt = (body.format or "docx").strip().lower()
        if fmt not in ("docx", "markdown", "latex"):
            raise HTTPException(
                status_code=400, detail=f"不支持的导出格式: {body.format!r}"
            )
        papers = _export_papers(session)
        stem = _safe_filename_stem(session.title)
        if fmt == "latex":
            try:
                bundle = render_latex_bundle(session.draft, papers, style=body.style)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            return ExportSessionResponse(
                filename=f"{stem}.tex",
                mime="application/x-tex",
                content_base64=base64.b64encode(
                    bundle["tex"].encode("utf-8")
                ).decode("ascii"),
                style=bundle["style"],
                format=fmt,
                reference_count=len(bundle["bib_keys"]),
                unknown_keys=list(bundle["unknown_keys"]),
            )
        try:
            formatted = format_draft_with_references(
                session.draft, papers, body.style
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        if fmt == "markdown":
            payload = formatted.text.encode("utf-8")
            filename = f"{stem}.md"
            mime = MARKDOWN_MIME
        else:
            payload = render_docx(formatted.text)
            filename = f"{stem}.docx"
            mime = DOCX_MIME
        return ExportSessionResponse(
            filename=filename,
            mime=mime,
            content_base64=base64.b64encode(payload).decode("ascii"),
            style=formatted.style,
            format=fmt,
            reference_count=len(formatted.references),
            unknown_keys=list(formatted.unknown_keys),
        )

    router.include_router(
        create_standalone_writing_router(
            outline_agent_factory,
            standalone_papers_provider=standalone_papers_provider,
            llm_resolver=_require_llm,
        )
    )
    router.include_router(
        create_writing_enhancements_router(
            writing_repo_factory, _require_llm, _session_to_dto
        )
    )
    router.include_router(
        create_writing_draft_router(writing_repo_factory, _session_to_dto)
    )
    router.include_router(create_ai_disclosure_router(writing_repo_factory))

    return router


def _safe_filename_stem(title: str) -> str:
    stem = _FILENAME_BAD_RE.sub(" ", (title or "").strip())
    stem = re.sub(r"\s+", " ", stem).strip()
    return stem[:80] or "paper"


def _derive_import_title(draft: str) -> str:
    for raw_line in draft.splitlines():
        line = raw_line.strip()
        if line.startswith("#") and line.lstrip("#").strip():
            return line.lstrip("#").strip()[:120]
    for raw_line in draft.splitlines():
        line = raw_line.strip()
        if line:
            return line[:60]
    return "导入稿件"


def _template_to_dto(template) -> TemplateDTO:
    return TemplateDTO(
        id=template.id,
        name=template.name,
        description=template.description,
        sections=[
            SectionTemplateDTO(
                id=section.id,
                title=section.title,
                order=section.order,
                guidance=section.guidance,
                target_words={
                    "min": section.target_words_min,
                    "max": section.target_words_max,
                },
                requires_citations=section.requires_citations,
                min_sources=section.min_sources,
            )
            for section in template.sections
        ],
    )


def _resolve_citation_requirements(template_section):
    """模板节缺失时按"必须引用"从严处理（核验与质量提示共用同一判定）。"""
    if template_section is None:
        return True, 1
    return (
        template_section.requires_citations,
        template_section.min_sources,
    )


def _section_to_dto(state, template_section=None) -> SectionStateDTO:
    quality = None
    if state.content:
        requires_citations, _min_sources = _resolve_citation_requirements(
            template_section
        )
        quality = check_writing_quality(
            state.content, requires_citations=requires_citations
        ).to_dict()
    return SectionStateDTO(
        section_id=state.section_id,
        position=state.position,
        status=state.status.value,
        content=state.content,
        word_count=state.word_count,
        verification=state.verification,
        quality=quality,
        updated_at=state.updated_at.isoformat() if state.updated_at else "",
    )


def _outline_to_dto(outline: Optional[WritingOutline]) -> Optional[WritingOutlineDTO]:
    if outline is None:
        return None
    return WritingOutlineDTO(
        title=outline.title,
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


def _session_to_dto(session: WritingSession) -> WritingSessionDTO:
    template = None
    if session.template_id:
        try:
            template = get_template(session.template_id)
        except ValueError:
            log.warning(
                "写作会话模板解析失败，引用/质量判定降级: session=%s template=%s",
                session.id,
                session.template_id,
            )
            template = None
    return WritingSessionDTO(
        id=str(session.id),
        workspace_id=session.workspace_id,
        ideation_session_id=session.ideation_session_id,
        passport_dir=session.passport_dir,
        template_id=session.template_id,
        title=session.title,
        status=session.status.value,
        outline=_outline_to_dto(session.outline),
        sections=[
            _section_to_dto(
                state,
                template.section_by_id(state.section_id)
                if template is not None
                else None,
            )
            for state in session.sections
        ],
        draft=session.draft,
        style_profile=session.style_profile,
        bilingual_abstract=session.bilingual_abstract,
        material_gaps=[
            gap.to_dict() for gap in extract_material_gaps(session.draft)
        ],
        created_at=session.created_at.isoformat(),
        updated_at=session.updated_at.isoformat(),
    )
