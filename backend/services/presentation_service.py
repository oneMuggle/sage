"""PresentationService — 把一组 SVG 幻灯片编排成原生可编辑 PPTX。

编排流程（全部走 ppt-master 的确定性工程层，不含 AI 创作）：

    入参 SVG 列表
        -> 组装临时 ppt-master 项目（<work>/proj/svg_output/NN.svg）
        -> PptMasterAdapter.quality_check（最终质量门禁，必须通过）
        -> PptMasterAdapter.convert_to_pptx（SVG -> DrawingML，原生可编辑）
        -> 产物复制到目标目录，返回质量摘要

质量门禁不通过时**不转换**，直接返回失败结果与阻塞问题，让调用方修复后重试——
这与 ppt-master 的 "blocking 即停" 纪律一致。

也支持直接转换一份已有的 ppt-master 项目目录（render_project）。
"""

from __future__ import annotations

import shutil
import tempfile
from dataclasses import dataclass, field, replace
from pathlib import Path
<<<<<<< HEAD
from typing import List, Optional, Sequence, Tuple
=======
from typing import List, Optional, Sequence
>>>>>>> origin/main

from backend.services.ppt_master_adapter import (
    MAX_NARRATION_SLIDES,
    ConversionOutcome,
    MotionOptions,
    NarrationOptions,
    PptMasterAdapter,
    PptMasterEnvError,
    PptMasterRunError,
    QualityOutcome,
    RoundtripExportOutcome,
    RoundtripImportOutcome,
)

__all__ = [
    "PresentationService",
    "RenderResult",
    "PresentationInputError",
]

_MAX_SLIDES = 200
_MAX_SLIDE_BYTES = 5 * 1024 * 1024


class PresentationInputError(ValueError):
    """调用方入参非法（幻灯片数量/大小/文件名越界）。"""


@dataclass
class RenderResult:
    """一次渲染的结果。"""

    success: bool
    output_path: Optional[Path] = None
    quality_passed: bool = False
    blocking_errors: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    summary: dict = field(default_factory=dict)
    message: str = ""
    templates_applied: list = field(default_factory=list)
    motion_applied: dict = field(default_factory=dict)
    narration_applied: dict = field(default_factory=dict)
    roundtrip: dict = field(default_factory=dict)


class PresentationService:
    """SVG -> PPTX 编排服务（依赖可注入的 PptMasterAdapter）。"""

    def __init__(self, adapter: Optional[PptMasterAdapter] = None) -> None:
        self._adapter = adapter

    @property
    def adapter(self) -> PptMasterAdapter:
        if self._adapter is None:
            self._adapter = PptMasterAdapter()
        return self._adapter

    # ------------------------------------------------------------------ #
    # 公开 API
    # ------------------------------------------------------------------ #
    def render_from_svgs(
        self,
        svg_slides: Sequence[str],
        output_path: Path,
        template_roots: Sequence[Path] = (),
        motion: Optional[MotionOptions] = None,
        narration: Optional[NarrationOptions] = None,
    ) -> RenderResult:
        """把一组 SVG 字符串（按顺序，每项一页）渲染成一份 PPTX。

        ``template_roots`` 非空时，先安装这些模板库 workspace 再走质量门禁。
        ``motion`` 为 None 时行为与 Phase 1/2 完全一致（不写备注、不加动效参数）。
        ``narration`` 非 None 时要求每页有备注、页数 ≤ 30，合成音频后嵌入 PPTX。
        """
        _validate_svgs(svg_slides)
        if narration is not None:
            _validate_narration(svg_slides, motion)
        output_path = _safe_output_path(output_path)

        work_root = Path(tempfile.mkdtemp(prefix="sage-pptm-"))
        try:
            project_dir = work_root / "proj"
            svg_dir = project_dir / "svg_output"
            svg_dir.mkdir(parents=True, exist_ok=True)
            for idx, svg in enumerate(svg_slides, start=1):
                (svg_dir / f"{idx:02d}.svg").write_text(svg, encoding="utf-8")

            return self._render_project_core(
                project_dir,
                output_path,
                template_roots=template_roots,
                svg_slides=svg_slides,
                motion=motion,
                narration=narration,
            )
        finally:
            shutil.rmtree(work_root, ignore_errors=True)

    def render_project(
        self,
        project_dir: Path,
        output_path: Path,
        template_roots: Sequence[Path] = (),
    ) -> RenderResult:
        """转换一份已有的 ppt-master 项目目录（含 svg_output/*.svg）。

        仅在显式传入 ``template_roots`` 时安装模板，避免默认改写用户项目。
        """
        project_dir = Path(project_dir)
        if not (project_dir / "svg_output").is_dir():
            raise PresentationInputError(f"项目目录缺少 svg_output/：{project_dir}")
        output_path = _safe_output_path(output_path)
        return self._render_project_core(project_dir, output_path, template_roots=template_roots)

    def check_environment(self) -> dict:
        """透传适配器的环境/完整性检查（含 guard）。"""
        return self.adapter.check_environment()

    # ------------------------------------------------------------------ #
    # Layer B：文档 → Markdown → 对话驱动 → SVG → PPTX
    # ------------------------------------------------------------------ #
    def convert_document(
        self,
        workspace_path: Path,
        source_path: Path,
        *,
        source_type: str = "auto",
    ) -> dict:
        """把源文档（PDF/DOCX/...）转为 Markdown，输出到 workspace 的 _source_md/ 子目录。

        返回 dict：markdown_text / markdown_path / source_type / images_dir。
        """
        workspace_path = Path(workspace_path)
        source_path = Path(source_path)
        if not workspace_path.is_dir():
            raise PresentationInputError(f"工作区不存在：{workspace_path}")
        output_dir = workspace_path / "_source_md"
        try:
            outcome = self.adapter.convert_source_to_markdown(
                source_path, output_dir, source_type=source_type
            )
        except PptMasterEnvError as exc:
            raise PresentationInputError(str(exc)) from exc
        except PptMasterRunError as exc:
            raise PresentationInputError(str(exc)) from exc
        return {
            "markdown_text": outcome.markdown_text,
            "markdown_path": str(outcome.markdown_path),
            "source_type": outcome.source_type,
            "images_dir": str(outcome.images_dir) if outcome.images_dir else None,
        }

    # ------------------------------------------------------------------ #
    # Layer A / P3.4：roundtrip（PPTX → 编辑 SVG → PPTX）
    # ------------------------------------------------------------------ #
    def roundtrip_import(
        self,
        workspace_path: Path,
        pptx_path: Path,
    ) -> dict:
        """PPTX → roundtrip 工作区，返回页清单与结构摘要。

        产物落到 ``workspace/_roundtrip/<stem>/``，返回 dict 含：
        ``project_dir`` / ``slide_count`` / ``slides``（每页 ``index``/
        ``file``/``svg_path``（workspace 相对）/ ``text_summary`` / 上游
        计数）/ ``authoring_summary`` / ``manifest``。
        """
        workspace_path = Path(workspace_path)
        pptx_path = Path(pptx_path)
        if not workspace_path.is_dir():
            raise PresentationInputError(f"工作区不存在：{workspace_path}")
        if not pptx_path.is_file():
            raise PresentationInputError(f"PPTX 不存在：{pptx_path}")

        output_dir = workspace_path / "_roundtrip" / pptx_path.stem
        try:
            outcome: RoundtripImportOutcome = self.adapter.import_pptx_for_roundtrip(
                pptx_path, output_dir
            )
        except PptMasterEnvError as exc:
            raise PresentationInputError(str(exc)) from exc

        slides_rel: List[dict] = []
        for slide in outcome.slides:
            svg_abs = slide.get("svg_path") or ""
            try:
                svg_rel = str(Path(svg_abs).relative_to(workspace_path)) if svg_abs else ""
            except ValueError:
                svg_rel = svg_abs
            entry = dict(slide)
            entry["svg_path"] = svg_rel
            slides_rel.append(entry)

        return {
            "project_dir": str(outcome.project_dir),
            "slide_count": outcome.slide_count,
            "slides": slides_rel,
            "authoring_summary": outcome.authoring_summary,
            "manifest": outcome.manifest,
            "sources_path": (
                str(outcome.sources_path) if outcome.sources_path else None
            ),
        }

    def roundtrip_export(
        self,
        workspace_path: Path,
        project_dir: Path,
        output_path: Path,
    ) -> RenderResult:
        """Roundtrip 工作区 → PPTX：刷新 + 质量门禁 + 导出 + 一致性校验。

        导出总是产出文件；质量失败不阻断，但 ``success=False`` 且
        ``quality_passed=False``，调用方据此决定是否要求用户重编辑。
        ``roundtrip`` 字段携带 receipt / quality_gate /
        unchanged_pages_verified / verification，前端可直接显示。
        """
        workspace_path = Path(workspace_path)
        project_dir = Path(project_dir)
        output_path = _safe_output_path(output_path)
        if not workspace_path.is_dir():
            raise PresentationInputError(f"工作区不存在：{workspace_path}")
        if not project_dir.is_dir():
            raise PresentationInputError(f"roundtrip 项目目录不存在：{project_dir}")
        try:
            project_dir.relative_to(workspace_path)
        except ValueError as exc:
            raise PresentationInputError(
                f"project_dir 必须位于 workspace 内：{project_dir}"
            ) from exc

        try:
            outcome: RoundtripExportOutcome = self.adapter.export_roundtrip(
                project_dir, output_path
            )
        except PptMasterEnvError as exc:
            raise PresentationInputError(str(exc)) from exc

        success = outcome.quality_passed and outcome.unchanged_pages_verified
        message = (
            "导出成功"
            if success
            else (
                "导出完成但质量或一致性未通过"
                if outcome.output_path.is_file()
                else "导出失败"
            )
        )
        return RenderResult(
            success=success,
            output_path=outcome.output_path,
            quality_passed=outcome.quality_passed,
            blocking_errors=list(outcome.blocking_errors),
            warnings=list(outcome.warnings),
            message=message,
            roundtrip={
                "receipt": dict(outcome.receipt),
                "quality_gate": outcome.quality_gate,
                "unchanged_pages_verified": outcome.unchanged_pages_verified,
                "verification": dict(outcome.verification),
                "report_path": (
                    str(outcome.report_path) if outcome.report_path else None
                ),
            },
        )

    # ------------------------------------------------------------------ #
    # 内部
    # ------------------------------------------------------------------ #
    def _render_project_core(
        self,
        project_dir: Path,
        output_path: Path,
        template_roots: Sequence[Path] = (),
        svg_slides: Optional[Sequence[str]] = None,
        motion: Optional[MotionOptions] = None,
        narration: Optional[NarrationOptions] = None,
    ) -> RenderResult:
        applied: List[str] = []
        if template_roots:
            try:
                self.adapter.apply_templates(project_dir, template_roots)
            except (PptMasterEnvError, PptMasterRunError) as exc:
                return RenderResult(success=False, message=str(exc))
            applied = [Path(root).name for root in template_roots]

        try:
            quality: QualityOutcome = self.adapter.quality_check(project_dir)
        except (PptMasterEnvError, PptMasterRunError) as exc:
            return RenderResult(success=False, message=str(exc), templates_applied=applied)

        warnings = list(quality.warnings)
        hint = _structured_hint(svg_slides, template_roots)
        if hint:
            warnings.append({"code": "TEMPLATE_STRUCTURE_HINT", "message": hint})

        if not quality.passed:
            return RenderResult(
                success=False,
                quality_passed=False,
                blocking_errors=quality.blocking_errors,
                warnings=warnings,
                summary=quality.summary,
                message=(
                    f"质量门禁未通过：{len(quality.blocking_errors)} 个阻塞问题，" "已中止转换"
                ),
                templates_applied=applied,
            )

        effective_motion, notes_written = _prepare_motion(project_dir, motion, svg_slides)

        narration_applied: dict = {}
        narration_audio_dir = None
        if narration is not None:
            try:
                outcome = self.adapter.synthesize_narration(
                    project_dir,
                    provider=narration.provider,
                    voice=narration.voice,
                    voice_id=narration.voice_id,
                    rate=narration.rate,
                )
                narration_audio_dir = outcome.audio_dir
                narration_applied = _describe_narration(narration, outcome)
            except (PptMasterEnvError, PptMasterRunError) as exc:
                return RenderResult(
                    success=False,
                    quality_passed=True,
                    blocking_errors=quality.blocking_errors,
                    warnings=warnings,
                    summary=quality.summary,
                    message=str(exc),
                    templates_applied=applied,
                    motion_applied=_describe_motion(effective_motion, notes_written),
                )

        try:
            conversion: ConversionOutcome = self.adapter.convert_to_pptx(
                project_dir,
                output_path,
                motion=effective_motion,
                narration_audio_dir=narration_audio_dir,
                use_narration_timings=narration is not None,
            )
        except (PptMasterEnvError, PptMasterRunError) as exc:
            return RenderResult(
                success=False,
                quality_passed=True,
                blocking_errors=quality.blocking_errors,
                warnings=warnings,
                summary=quality.summary,
                message=str(exc),
                templates_applied=applied,
                motion_applied=_describe_motion(effective_motion, notes_written),
                narration_applied=narration_applied,
            )

        return RenderResult(
            success=True,
            output_path=conversion.output_path,
            quality_passed=True,
            blocking_errors=quality.blocking_errors,
            warnings=warnings,
            summary=quality.summary,
            message="生成成功",
            templates_applied=applied,
            motion_applied=_describe_motion(effective_motion, notes_written),
            narration_applied=narration_applied,
        )


def _prepare_motion(
    project_dir: Path,
    motion: Optional[MotionOptions],
    svg_slides: Optional[Sequence[str]],
<<<<<<< HEAD
) -> Tuple[Optional[MotionOptions], int]:
=======
) -> tuple[Optional[MotionOptions], int]:
>>>>>>> origin/main
    """把备注正文落盘为 ``notes/NN.md``，返回（实际传给 adapter 的动效, 写入条数）。

    备注仅支持 SVG 列表路径（需要页数校验）。全空备注不写文件，并从备注元组中
    剔除，避免给 convert 传无谓的 ``--with-notes``。
    """
    if motion is None:
        return None, 0
    if svg_slides is None:
        raise PresentationInputError("动效备注仅支持 render_from_svgs 路径")

    notes = motion.notes
    if notes and len(notes) != len(svg_slides):
        raise PresentationInputError(f"备注条数（{len(notes)}）必须与页数（{len(svg_slides)}）一致")

    notes_dir = Path(project_dir) / "notes"
    written = 0
    for idx, note in enumerate(notes, start=1):
        if not isinstance(note, str):
            raise PresentationInputError(f"第 {idx} 页备注必须为字符串")
        text = note.strip()
        if not text:
            continue
        notes_dir.mkdir(parents=True, exist_ok=True)
        (notes_dir / f"{idx:02d}.md").write_text(text, encoding="utf-8")
        written += 1

    if written == 0 and notes:
        motion = replace(motion, notes=())
    return motion, written


def _describe_motion(motion: Optional[MotionOptions], notes_written: int) -> dict:
    """成功时报告实际生效的动效参数；未启用动效时返回空 dict。"""
    if motion is None:
        return {}
    return {
        "transition": motion.transition,
        "transition_duration": motion.transition_duration,
        "auto_advance": motion.auto_advance,
        "animate_elements": motion.animate_elements,
        "notes_count": notes_written,
    }


def _validate_narration(
    svg_slides: Sequence[str], motion: Optional[MotionOptions]
) -> None:
    """旁白要求每页有备注、页数 ≤ MAX_NARRATION_SLIDES。"""
    if len(svg_slides) > MAX_NARRATION_SLIDES:
        raise PresentationInputError(
            f"旁白页数超限（{len(svg_slides)} > {MAX_NARRATION_SLIDES}）"
        )
    if motion is None or not motion.notes:
        raise PresentationInputError("启用旁白时必须为每页填写备注")
    non_empty = [note for note in motion.notes if note.strip()]
    if len(non_empty) != len(svg_slides):
        raise PresentationInputError(
            f"启用旁白时每页备注不能为空（非空 {len(non_empty)} / 总 {len(svg_slides)}）"
        )


def _describe_narration(narration: NarrationOptions, outcome) -> dict:
    """成功时报告实际生效的旁白参数。"""
    return {
        "provider": narration.provider,
        "voice": narration.voice,
        "voice_id": narration.voice_id,
        "rate": narration.rate,
        "slide_count": outcome.slide_count,
        "audio_dir": str(outcome.audio_dir),
    }


_STRUCTURAL_TEMPLATE_DIRS = frozenset({"layouts", "decks"})
_STRUCTURE_MARKER = "data-pptx-layout"


def _structured_hint(
    svg_slides: Optional[Sequence[str]], template_roots: Sequence[Path]
) -> Optional[str]:
    """选了版式/整套模板但 SVG 无结构化元数据时，返回一条非阻断提示。"""
    if not svg_slides or not template_roots:
        return None
    has_structural = any(
        Path(root).parent.name in _STRUCTURAL_TEMPLATE_DIRS for root in template_roots
    )
    if not has_structural:
        return None
    if any(_STRUCTURE_MARKER in svg for svg in svg_slides):
        return None
    return (
        "所选版式/整套模板依赖页面的结构化元数据（data-pptx-layout 等），"
        "当前 SVG 未检测到，将按扁平方式导出；品牌/风格模板不改变扁平导出的视觉。"
    )


def _validate_svgs(svg_slides: Sequence[str]) -> None:
    if not svg_slides:
        raise PresentationInputError("至少需要一页 SVG")
    if len(svg_slides) > _MAX_SLIDES:
        raise PresentationInputError(f"页数超限（>{_MAX_SLIDES}）")
    for idx, svg in enumerate(svg_slides, start=1):
        if not isinstance(svg, str) or not svg.strip():
            raise PresentationInputError(f"第 {idx} 页 SVG 为空或非字符串")
        if len(svg.encode("utf-8")) > _MAX_SLIDE_BYTES:
            raise PresentationInputError(f"第 {idx} 页 SVG 超过 {_MAX_SLIDE_BYTES} 字节")


def _safe_output_path(output_path: Path) -> Path:
    output_path = Path(output_path)
    name = output_path.name
    if name in {"", ".", ".."} or "/" in name or "\\" in name:
        raise PresentationInputError("输出文件名非法")
    if not name.lower().endswith(".pptx"):
        raise PresentationInputError("输出文件必须以 .pptx 结尾")
    return output_path
