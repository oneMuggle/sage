"""Presentation API routes — 把 SVG 幻灯片/ppt-master 项目转成原生可编辑 PPTX。

端点：

    GET  /presentation/environment     环境与技能完整性自检（guard）
    GET  /presentation/templates       模板库列表（可按 kind 过滤）
    POST /presentation/templates/refresh  重扫模板库并重写索引
    POST /presentation/render-svgs     一组 SVG 字符串 -> PPTX
    POST /presentation/render-project  已有 ppt-master 项目目录 -> PPTX
    POST /presentation/convert-document  源文档（PDF/DOCX/...）→ Markdown（Layer B）

设计要点：

- 同步 def 端点，FastAPI 放入线程池执行，避免阻塞事件循环（子进程调用是阻塞的）；
- workspace 用 backend.office.storage.validate_workspace 校验，产物路径用
  resolve_within 做容器约束；
- 质量门禁不通过是**正常业务结果**（200 + success=false + blocking_errors），
  不是 HTTP 错误；仅入参非法（400）与环境不可用（503）走异常。
"""

from __future__ import annotations

from pathlib import Path
from typing import List, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from backend.office.errors import OfficePathError
from backend.office.path_safety import resolve_within
from backend.office.storage import validate_workspace
from backend.services.ppt_master_adapter import (
    SUPPORTED_SOURCE_TYPES,
    SUPPORTED_TTS_PROVIDERS,
    TTS_PROVIDER_API_KEY_ENV,
    MotionOptions,
    NarrationOptions,
    PptMasterEnvError,
    PptMasterRunError,
)
from backend.services.presentation_service import (
    PresentationInputError,
    PresentationService,
    RenderResult,
)
from backend.services.presentation_template_registry import (
    PresentationTemplateRegistry,
    TemplateEntry,
)

router = APIRouter(prefix="/presentation", tags=["presentation"])

_service = PresentationService()
_registry = PresentationTemplateRegistry()


class MotionPayload(BaseModel):
    """P3.1 动效参数（服务端白名单 + 范围校验，非法返回 400）。"""

    transition: Optional[str] = None
    transition_duration: Optional[float] = None
    auto_advance: Optional[float] = None
    animate_elements: bool = False
    notes: List[str] = Field(default_factory=list)


class NarrationPayload(BaseModel):
    """P3.2 旁白参数（provider 支持 edge/elevenlabs/minimax/qwen/cosyvoice/openai）。"""

    provider: str = "edge"
    voice: str = "zh-CN-XiaoxiaoNeural"
    voice_id: str = ""
    rate: str = "+0%"
    auto_advance_by_audio: bool = True


class RenderSvgRequest(BaseModel):
    workspace_path: str = Field(..., min_length=1)
    filename: str = Field(..., min_length=1)
    svg_slides: List[str] = Field(..., min_length=1)
    template_ids: List[str] = Field(default_factory=list)
    motion: Optional[MotionPayload] = None
    narration: Optional[NarrationPayload] = None


class RenderProjectRequest(BaseModel):
    workspace_path: str = Field(..., min_length=1)
    filename: str = Field(..., min_length=1)
    project_path: str = Field(..., min_length=1)
    template_ids: List[str] = Field(default_factory=list)


class RenderResponse(BaseModel):
    success: bool
    output_path: Optional[str] = None
    quality_passed: bool
    blocking_errors: list = Field(default_factory=list)
    warnings: list = Field(default_factory=list)
    summary: dict = Field(default_factory=dict)
    message: str = ""
    templates_applied: List[str] = Field(default_factory=list)
    motion_applied: dict = Field(default_factory=dict)
    narration_applied: dict = Field(default_factory=dict)
    roundtrip: dict = Field(default_factory=dict)


class EnvironmentResponse(BaseModel):
    ready: bool
    skill_root: Optional[str] = None
    python: Optional[str] = None
    error: Optional[str] = None
    narration_ready: Optional[bool] = None
    tts_providers: Optional[dict] = None


class TemplateItem(BaseModel):
    kind: str
    template_id: str
    name: str
    summary: str = ""
    primary_color: Optional[str] = None
    canvas_format: Optional[str] = None
    page_count: Optional[int] = None
    page_types: List[str] = Field(default_factory=list)
    root_path: str


class TemplateListResponse(BaseModel):
    available: bool
    error: Optional[str] = None
    templates: List[TemplateItem] = Field(default_factory=list)


class TemplateRefreshResponse(BaseModel):
    available: bool
    count: int = 0
    error: Optional[str] = None


class ConvertDocumentRequest(BaseModel):
    """Layer B：源文档转 Markdown 请求。

    两种来源二选一：

    - ``file_base64``：前端上传的文件内容（Dialog 面板用）；
    - ``source_path``：工作区内的相对路径（Agent 规程用，聊天附件已在工作区）。
    """

    workspace_path: str
    filename: str = ""
    file_base64: Optional[str] = None
    source_path: Optional[str] = None
    source_type: str = "auto"


class ConvertDocumentResponse(BaseModel):
    """Layer B：文档 → Markdown 转换结果。"""

    markdown_text: str
    markdown_path: str
    source_type: str
    images_dir: Optional[str] = None


def _resolve_output(workspace_path: str, filename: str) -> Path:
    """校验 workspace 并解析产物绝对路径，确保落在 workspace 内。"""
    try:
        workspace = validate_workspace(Path(workspace_path))
        return resolve_within(workspace, workspace / filename)
    except OfficePathError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _resolve_motion(payload: Optional[MotionPayload], slide_count: int) -> Optional[MotionOptions]:
    """把请求动效载荷校验成 MotionOptions；非法值一律 400。"""
    if payload is None:
        return None
    if payload.notes and len(payload.notes) != slide_count:
        raise HTTPException(
            status_code=400,
            detail=f"备注条数（{len(payload.notes)}）必须与页数（{slide_count}）一致",
        )
    try:
        return MotionOptions(
            transition=payload.transition,
            transition_duration=payload.transition_duration,
            auto_advance=payload.auto_advance,
            animate_elements=payload.animate_elements,
            notes=tuple(payload.notes),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _to_response(result: RenderResult) -> RenderResponse:
    return RenderResponse(
        success=result.success,
        output_path=str(result.output_path) if result.output_path else None,
        quality_passed=result.quality_passed,
        blocking_errors=result.blocking_errors,
        warnings=result.warnings,
        summary=result.summary,
        message=result.message,
        templates_applied=list(result.templates_applied),
        motion_applied=dict(result.motion_applied),
        narration_applied=dict(result.narration_applied),
        roundtrip=dict(result.roundtrip),
    )


def _to_template_item(entry: TemplateEntry) -> TemplateItem:
    return TemplateItem(
        kind=entry.kind,
        template_id=entry.template_id,
        name=entry.name,
        summary=entry.summary,
        primary_color=entry.primary_color,
        canvas_format=entry.canvas_format,
        page_count=entry.page_count,
        page_types=list(entry.page_types),
        root_path=entry.root_path,
    )


def _resolve_template_roots(template_ids: List[str]) -> List[Path]:
    """把 ``kind:id`` 选择解析成模板安装根；非法选择一律 400。

    只接受库内条目标识，客户端无法借路径参数安装任意目录。
    """
    try:
        return _registry.resolve_roots(template_ids)
    except PresentationInputError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/environment", response_model=EnvironmentResponse)
def get_environment() -> EnvironmentResponse:
    try:
        info = _service.check_environment()
    except (PptMasterEnvError, PptMasterRunError) as exc:
        return EnvironmentResponse(ready=False, error=str(exc))
    return EnvironmentResponse(
        ready=True,
        skill_root=info.get("skill_root"),
        python=info.get("python"),
        narration_ready=info.get("narration_ready"),
        tts_providers=info.get("tts_providers"),
    )


@router.get("/templates", response_model=TemplateListResponse)
def list_templates_endpoint(kind: Optional[str] = None) -> TemplateListResponse:
    """模板库列表；首次访问惰性扫描一次。技能目录缺失时 200 + available=false。"""
    try:
        _registry.ensure_fresh()
        entries = _registry.list_templates(kind)
    except PptMasterEnvError as exc:
        return TemplateListResponse(available=False, error=str(exc))
    except PresentationInputError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return TemplateListResponse(
        available=True,
        templates=[_to_template_item(entry) for entry in entries],
    )


@router.post("/templates/refresh", response_model=TemplateRefreshResponse)
def refresh_templates_endpoint() -> TemplateRefreshResponse:
    """手动重扫模板库（技能目录更新后由前端触发）。"""
    try:
        count = _registry.refresh()
    except PptMasterEnvError as exc:
        return TemplateRefreshResponse(available=False, error=str(exc))
    return TemplateRefreshResponse(available=True, count=count)


@router.post("/render-svgs", response_model=RenderResponse)
def render_svgs_endpoint(req: RenderSvgRequest) -> RenderResponse:
<<<<<<< HEAD
    if not req.svg_slides:
        # pydantic v1 的 min_length 不作用于 list，这里显式拒绝以对齐 v2 的 422。
        raise HTTPException(status_code=422, detail="svg_slides 不能为空")
=======
>>>>>>> origin/main
    output_path = _resolve_output(req.workspace_path, req.filename)
    template_roots = _resolve_template_roots(req.template_ids)
    motion = _resolve_motion(req.motion, len(req.svg_slides))
    narration = _resolve_narration(req.narration)
    try:
        result = _service.render_from_svgs(
            req.svg_slides,
            output_path,
            template_roots=template_roots,
            motion=motion,
            narration=narration,
        )
    except PresentationInputError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _to_response(result)


def _resolve_narration(payload: Optional[NarrationPayload]) -> Optional[NarrationOptions]:
    """把请求旁白载荷校验成 NarrationOptions；非法值一律 400。"""
    if payload is None:
        return None
    if payload.provider not in SUPPORTED_TTS_PROVIDERS:
        raise HTTPException(
            status_code=400,
            detail=f"不支持的 TTS provider：{payload.provider}（支持：{sorted(SUPPORTED_TTS_PROVIDERS)}）",
        )
    # 非 edge provider 需要对应 API key
    api_key_env = TTS_PROVIDER_API_KEY_ENV.get(payload.provider)
    if api_key_env:
        import os
        if not os.environ.get(api_key_env):
            raise HTTPException(
                status_code=400,
                detail=f"TTS provider '{payload.provider}' 需要环境变量 {api_key_env}",
            )
    return NarrationOptions(
        provider=payload.provider,
        voice=payload.voice,
        voice_id=payload.voice_id,
        rate=payload.rate,
    )


@router.post("/render-project", response_model=RenderResponse)
def render_project_endpoint(req: RenderProjectRequest) -> RenderResponse:
    try:
        workspace = validate_workspace(Path(req.workspace_path))
        project_dir = resolve_within(workspace, Path(req.project_path))
    except OfficePathError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    output_path = _resolve_output(req.workspace_path, req.filename)
    template_roots = _resolve_template_roots(req.template_ids)
    try:
        result = _service.render_project(project_dir, output_path, template_roots=template_roots)
    except PresentationInputError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _to_response(result)


@router.post("/convert-document", response_model=ConvertDocumentResponse)
def convert_document_endpoint(req: ConvertDocumentRequest) -> ConvertDocumentResponse:
    """Layer B：源文档（PDF/DOCX/PPTX/...）→ Markdown。

    文件来源二选一：``file_base64``（前端上传）或 ``source_path``
    （工作区内已存在的文件，Agent 规程走这条）。转换产物落在
    workspace/_source_md/，返回 Markdown 内容与路径，供用户确认后
    复制到对话中驱动 AI 生成幻灯片。
    """
    if req.source_type not in SUPPORTED_SOURCE_TYPES:
        raise HTTPException(
            status_code=400,
            detail=f"不支持的源类型 '{req.source_type}'；支持：{sorted(SUPPORTED_SOURCE_TYPES)}",
        )
    try:
        workspace = validate_workspace(Path(req.workspace_path))
    except OfficePathError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if req.file_base64:
        import base64

        incoming_dir = workspace / "_source_md" / "in"
        incoming_dir.mkdir(parents=True, exist_ok=True)
        safe_name = Path(req.filename).name
        if not safe_name:
            raise HTTPException(status_code=400, detail="缺少文件名")
        source_path = incoming_dir / safe_name
        try:
            raw = base64.b64decode(req.file_base64, validate=True)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"文件 base64 解码失败：{exc}") from exc
        source_path.write_bytes(raw)
    elif req.source_path:
        try:
            source_path = resolve_within(workspace, workspace / req.source_path)
        except OfficePathError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if not source_path.is_file():
            raise HTTPException(status_code=400, detail=f"源文件不存在：{req.source_path}")
    else:
        raise HTTPException(status_code=400, detail="需要提供 file_base64 或 source_path 之一")

    try:
        outcome = _service.convert_document(
            workspace, source_path, source_type=req.source_type
        )
    except PresentationInputError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return ConvertDocumentResponse(**outcome)


# --------------------------------------------------------------------------- #
# P3.4：roundtrip（PPTX → 编辑 SVG → PPTX）
# --------------------------------------------------------------------------- #
class RoundtripImportRequest(BaseModel):
    """Layer A / P3.4：导入 PPTX 至 roundtrip 工作区。

    与 convert-document 类似支持两种来源：``file_base64``（前端上传）
    或 ``source_path``（工作区内已存在的 PPTX，Agent 规程用）。
    """

    workspace_path: str
    filename: str = ""
    file_base64: Optional[str] = None
    source_path: Optional[str] = None


class SlideRosterItem(BaseModel):
    """一页 SVG 的摘要（前端渲染页清单用）。"""

    index: int
    file: str
    svg_path: str
    text_summary: str = ""
    viewBox: Optional[str] = None  # noqa: N815  # 与上游 ppt-master schema 对齐
    text_elements: int = 0
    text_characters: int = 0
    images: int = 0
    semantic_tables: int = 0
    semantic_shapes: int = 0


class RoundtripImportResponse(BaseModel):
    """Layer A / P3.4：roundtrip 导入结果。"""

    project_dir: str
    slide_count: int
    slides: List[SlideRosterItem] = Field(default_factory=list)
    authoring_summary: dict = Field(default_factory=dict)
    manifest: dict = Field(default_factory=dict)
    sources_path: Optional[str] = None


class RoundtripExportRequest(BaseModel):
    """Layer A / P3.4：导出 PPTX。"""

    workspace_path: str
    project_path: str
    filename: str


@router.post("/roundtrip-import", response_model=RoundtripImportResponse)
def roundtrip_import_endpoint(req: RoundtripImportRequest) -> RoundtripImportResponse:
    """PPTX → roundtrip 工作区（解析出可编辑 SVG + 页清单）。

    前端上传 ``file_base64`` 或传入工作区内相对路径 ``source_path``。
    产物落到 ``workspace/_roundtrip/<stem>/``，返回每页 SVG 路径
    （workspace 相对）与摘要，供前端展示编辑面板。
    """
    try:
        workspace = validate_workspace(Path(req.workspace_path))
    except OfficePathError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if req.file_base64:
        import base64

        incoming_dir = workspace / "_roundtrip" / "in"
        incoming_dir.mkdir(parents=True, exist_ok=True)
        safe_name = Path(req.filename).name
        if not safe_name or not safe_name.lower().endswith(".pptx"):
            raise HTTPException(status_code=400, detail="缺少 .pptx 文件名")
        pptx_path = incoming_dir / safe_name
        try:
            raw = base64.b64decode(req.file_base64, validate=True)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"文件 base64 解码失败：{exc}") from exc
        pptx_path.write_bytes(raw)
    elif req.source_path:
        try:
            pptx_path = resolve_within(workspace, workspace / req.source_path)
        except OfficePathError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if not pptx_path.is_file():
            raise HTTPException(status_code=400, detail=f"PPTX 不存在：{req.source_path}")
    else:
        raise HTTPException(
            status_code=400, detail="需要提供 file_base64 或 source_path 之一"
        )

    try:
        outcome = _service.roundtrip_import(workspace, pptx_path)
    except PresentationInputError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return RoundtripImportResponse(**outcome)


@router.post("/roundtrip-export", response_model=RenderResponse)
def roundtrip_export_endpoint(req: RoundtripExportRequest) -> RenderResponse:
    """Roundtrip 工作区 → PPTX（编辑后导出）。

    质量失败不阻断导出（ppt-master 仍然产出文件），但 ``success=false``
    且 ``roundtrip.quality_gate`` 反映实际状态，前端据此提示用户修复。
    """
    try:
        workspace = validate_workspace(Path(req.workspace_path))
        project_dir = resolve_within(workspace, Path(req.project_path))
    except OfficePathError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    output_path = _resolve_output(req.workspace_path, req.filename)
    try:
        result = _service.roundtrip_export(workspace, project_dir, output_path)
    except PresentationInputError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _to_response(result)
