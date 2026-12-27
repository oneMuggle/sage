"""PresentationService 编排逻辑测试（用假适配器，不调用真实子进程）。"""

from __future__ import annotations

from pathlib import Path
from typing import Dict, List, Optional, Tuple

import pytest

from backend.services.ppt_master_adapter import (
    ConversionOutcome,
    MotionOptions,
    NarrationOptions,
    NarrationOutcome,
    PptMasterEnvError,
    PptMasterRunError,
    QualityOutcome,
)
from backend.services.presentation_service import (
    PresentationInputError,
    PresentationService,
    _safe_output_path,
    _validate_svgs,
)


class FakeAdapter:
    """记录调用次数并模拟质量/转换结果的替身。"""

    def __init__(
        self,
        quality: Optional[QualityOutcome] = None,
        convert_error: Optional[Exception] = None,
        quality_error: Optional[Exception] = None,
        apply_error: Optional[Exception] = None,
        narration_error: Optional[Exception] = None,
    ) -> None:
        self._quality = quality or _passed_quality()
        self._convert_error = convert_error
        self._quality_error = quality_error
        self._apply_error = apply_error
        self._narration_error = narration_error
        self.quality_calls: List[Path] = []
        self.convert_calls: List[Tuple[Path, Path]] = []
        self.convert_motions: List[Optional[MotionOptions]] = []
        self.convert_narration: List[Tuple[object, bool]] = []
        self.apply_calls: List[Tuple[Path, List[Path]]] = []
        self.narration_calls: List[Tuple[Path, str, str, str, str]] = []
        self.seen_svgs: List[str] = []
        # 质量门禁时刻 / 转换时刻的 notes 目录快照（用于验证写入时机）
        self.notes_at_quality: Optional[Dict[str, str]] = None
        self.notes_at_convert: Optional[Dict[str, str]] = None

    @staticmethod
    def _read_notes(project_dir: Path) -> Dict[str, str]:
        notes_dir = Path(project_dir) / "notes"
        if not notes_dir.is_dir():
            return {}
        return {p.name: p.read_text(encoding="utf-8") for p in sorted(notes_dir.glob("*.md"))}

    def apply_templates(self, project_dir: Path, roots) -> None:
        if self._apply_error is not None:
            raise self._apply_error
        self.apply_calls.append((Path(project_dir), [Path(r) for r in roots]))

    def quality_check(self, project_dir: Path) -> QualityOutcome:
        if self._quality_error is not None:
            raise self._quality_error
        project_dir = Path(project_dir)
        self.quality_calls.append(project_dir)
        self.notes_at_quality = self._read_notes(project_dir)
        self.seen_svgs = sorted(p.name for p in (project_dir / "svg_output").glob("*.svg"))
        return self._quality

    def convert_to_pptx(
        self,
        project_dir: Path,
        output_path: Path,
        *,
        motion: Optional[MotionOptions] = None,
        narration_audio_dir=None,
        use_narration_timings: bool = False,
    ) -> ConversionOutcome:
        if self._convert_error is not None:
            raise self._convert_error
        output_path = Path(output_path)
        self.convert_calls.append((Path(project_dir), output_path))
        self.convert_motions.append(motion)
        self.convert_narration.append((narration_audio_dir, use_narration_timings))
        self.notes_at_convert = self._read_notes(project_dir)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(b"PK\\x03\\x04fake")
        return ConversionOutcome(output_path=output_path, postflight_report_path=None, stdout="")

    def synthesize_narration(
        self,
        project_dir: Path,
        *,
        provider: str = "edge",
        voice: str = "zh-CN-XiaoxiaoNeural",
        voice_id: str = "",
        rate: str = "+0%",
    ) -> NarrationOutcome:
        if self._narration_error is not None:
            raise self._narration_error
        project_dir = Path(project_dir)
        self.narration_calls.append((project_dir, provider, voice, voice_id, rate))
        svg_count = len(self.seen_svgs)
        return NarrationOutcome(
            audio_dir=project_dir / "audio",
            manifest={"slides": [{"index": i + 1} for i in range(svg_count)]},
            slide_count=svg_count,
        )


def _passed_quality() -> QualityOutcome:
    return QualityOutcome(
        passed=True,
        blocking_errors=[],
        warnings=[{"code": "W1"}],
        summary={"total": 1, "passed": 1},
        report_path=Path("/tmp/report.json"),
    )


def _blocked_quality() -> QualityOutcome:
    return QualityOutcome(
        passed=False,
        blocking_errors=[{"code": "E1"}, {"code": "E2"}],
        warnings=[],
        summary={"total": 1, "passed": 0, "errors": 2},
        report_path=Path("/tmp/report.json"),
    )


# --------------------------------------------------------------------------- #
# render_from_svgs
# --------------------------------------------------------------------------- #
def test_render_from_svgs_success(tmp_path: Path):
    adapter = FakeAdapter()
    out = tmp_path / "deck.pptx"
    result = PresentationService(adapter).render_from_svgs(["<svg>1</svg>", "<svg>2</svg>"], out)

    assert result.success is True
    assert result.output_path == out
    assert adapter.seen_svgs == ["01.svg", "02.svg"]
    # 临时项目目录在返回前已清理
    assert not adapter.quality_calls[0].exists()


def test_render_from_svgs_blocks_on_quality_failure(tmp_path: Path):
    adapter = FakeAdapter(quality=_blocked_quality())
    result = PresentationService(adapter).render_from_svgs(["<svg/>"], tmp_path / "deck.pptx")

    assert result.success is False
    assert result.quality_passed is False
    assert len(result.blocking_errors) == 2
    assert adapter.convert_calls == []  # 门禁未过 -> 不转换
    assert "中止" in result.message


def test_render_from_svgs_convert_error(tmp_path: Path):
    adapter = FakeAdapter(convert_error=PptMasterRunError("boom"))
    result = PresentationService(adapter).render_from_svgs(["<svg/>"], tmp_path / "deck.pptx")

    assert result.success is False
    assert result.quality_passed is True
    assert result.message == "boom"


def test_render_from_svgs_quality_env_error(tmp_path: Path):
    adapter = FakeAdapter(quality_error=PptMasterEnvError("no skill"))
    result = PresentationService(adapter).render_from_svgs(["<svg/>"], tmp_path / "deck.pptx")

    assert result.success is False
    assert result.message == "no skill"


# --------------------------------------------------------------------------- #
# render_project
# --------------------------------------------------------------------------- #
def test_render_project_requires_svg_output(tmp_path: Path):
    project = tmp_path / "proj"
    project.mkdir()
    with pytest.raises(PresentationInputError, match="svg_output"):
        PresentationService(FakeAdapter()).render_project(project, tmp_path / "deck.pptx")


def test_render_project_success(tmp_path: Path):
    project = tmp_path / "proj"
    (project / "svg_output").mkdir(parents=True)
    (project / "svg_output" / "01.svg").write_text("<svg/>", encoding="utf-8")
    out = tmp_path / "deck.pptx"
    result = PresentationService(FakeAdapter()).render_project(project, out)
    assert result.success is True
    assert out.is_file()


# --------------------------------------------------------------------------- #
# 模板安装
# --------------------------------------------------------------------------- #
def _layout_root(tmp_path: Path) -> Path:
    root = tmp_path / "library" / "layouts" / "brief"
    root.mkdir(parents=True)
    return root


def test_templates_installed_before_quality_gate(tmp_path: Path):
    adapter = FakeAdapter()
    root = _layout_root(tmp_path)
    result = PresentationService(adapter).render_from_svgs(
        ["<svg><rect data-pptx-layout='cover'/></svg>"],
        tmp_path / "deck.pptx",
        template_roots=[root],
    )

    assert result.success is True
    assert adapter.apply_calls[0][1] == [root]
    # 安装发生在质量门禁之前，且作用于同一个临时项目目录
    assert adapter.apply_calls[0][0] == adapter.quality_calls[0]
    assert result.templates_applied == ["brief"]


def test_template_install_failure_aborts_before_gate(tmp_path: Path):
    adapter = FakeAdapter(apply_error=PptMasterRunError("apply boom"))
    root = _layout_root(tmp_path)
    result = PresentationService(adapter).render_from_svgs(
        ["<svg/>"], tmp_path / "deck.pptx", template_roots=[root]
    )

    assert result.success is False
    assert result.message == "apply boom"
    assert adapter.quality_calls == []
    assert adapter.convert_calls == []


def test_structural_template_without_marker_emits_hint(tmp_path: Path):
    adapter = FakeAdapter()
    root = _layout_root(tmp_path)
    result = PresentationService(adapter).render_from_svgs(
        ["<svg><rect/></svg>"], tmp_path / "deck.pptx", template_roots=[root]
    )

    assert result.success is True
    codes = [w.get("code") for w in result.warnings if isinstance(w, dict)]
    assert "TEMPLATE_STRUCTURE_HINT" in codes


def test_structural_template_with_marker_has_no_hint(tmp_path: Path):
    adapter = FakeAdapter()
    root = _layout_root(tmp_path)
    result = PresentationService(adapter).render_from_svgs(
        ["<svg><rect data-pptx-layout='cover'/></svg>"],
        tmp_path / "deck.pptx",
        template_roots=[root],
    )

    codes = [w.get("code") for w in result.warnings if isinstance(w, dict)]
    assert "TEMPLATE_STRUCTURE_HINT" not in codes


def test_brand_template_has_no_structural_hint(tmp_path: Path):
    adapter = FakeAdapter()
    root = tmp_path / "library" / "brands" / "acme"
    root.mkdir(parents=True)
    result = PresentationService(adapter).render_from_svgs(
        ["<svg/>"], tmp_path / "deck.pptx", template_roots=[root]
    )

    codes = [w.get("code") for w in result.warnings if isinstance(w, dict)]
    assert "TEMPLATE_STRUCTURE_HINT" not in codes


def test_no_template_roots_skips_install(tmp_path: Path):
    adapter = FakeAdapter()
    result = PresentationService(adapter).render_from_svgs(["<svg/>"], tmp_path / "deck.pptx")

    assert result.success is True
    assert adapter.apply_calls == []
    assert result.templates_applied == []


# --------------------------------------------------------------------------- #
# 动效与备注（P3.1）
# --------------------------------------------------------------------------- #
def test_default_render_has_no_motion(tmp_path: Path):
    """不传 motion 时行为与 Phase 1/2 完全一致：无 notes 目录、无动效参数。"""
    adapter = FakeAdapter()
    result = PresentationService(adapter).render_from_svgs(["<svg/>"], tmp_path / "deck.pptx")

    assert result.success is True
    assert result.motion_applied == {}
    assert adapter.convert_motions == [None]
    assert adapter.notes_at_quality == {}
    assert adapter.notes_at_convert == {}


def test_notes_written_after_gate_before_convert(tmp_path: Path):
    adapter = FakeAdapter()
    motion = MotionOptions(notes=("第一页备注", "第二页备注"))
    result = PresentationService(adapter).render_from_svgs(
        ["<svg>1</svg>", "<svg>2</svg>"], tmp_path / "deck.pptx", motion=motion
    )

    assert result.success is True
    # 门禁时还没有备注文件；转换时已按 NN.md 落盘
    assert adapter.notes_at_quality == {}
    assert adapter.notes_at_convert == {"01.md": "第一页备注", "02.md": "第二页备注"}
    assert adapter.convert_motions == [motion]


def test_blank_notes_are_skipped(tmp_path: Path):
    adapter = FakeAdapter()
    motion = MotionOptions(transition="fade", notes=("第一页", "   ", ""))
    result = PresentationService(adapter).render_from_svgs(
        ["<svg>1</svg>", "<svg>2</svg>", "<svg>3</svg>"], tmp_path / "deck.pptx", motion=motion
    )

    assert adapter.notes_at_convert == {"01.md": "第一页"}
    assert result.motion_applied["notes_count"] == 1


def test_all_blank_notes_drop_with_notes(tmp_path: Path):
    """全空备注时不带 notes 给 adapter（避免无谓 --with-notes）。"""
    adapter = FakeAdapter()
    motion = MotionOptions(transition="fade", notes=("  ", ""))
    result = PresentationService(adapter).render_from_svgs(
        ["<svg>1</svg>", "<svg>2</svg>"], tmp_path / "deck.pptx", motion=motion
    )

    assert adapter.notes_at_convert == {}
    passed = adapter.convert_motions[0]
    assert passed is not None
    assert passed.transition == "fade"
    assert passed.notes == ()
    assert result.motion_applied["notes_count"] == 0


def test_motion_applied_reports_effective_params(tmp_path: Path):
    adapter = FakeAdapter()
    motion = MotionOptions(
        transition="push",
        transition_duration=0.6,
        auto_advance=4.0,
        animate_elements=False,
        notes=("p1",),
    )
    result = PresentationService(adapter).render_from_svgs(
        ["<svg/>"], tmp_path / "deck.pptx", motion=motion
    )

    assert result.motion_applied == {
        "transition": "push",
        "transition_duration": 0.6,
        "auto_advance": 4.0,
        "animate_elements": False,
        "notes_count": 1,
    }


def test_notes_length_mismatch_is_input_error(tmp_path: Path):
    motion = MotionOptions(notes=("only one",))
    with pytest.raises(PresentationInputError, match="备注"):
        PresentationService(FakeAdapter()).render_from_svgs(
            ["<svg>1</svg>", "<svg>2</svg>"], tmp_path / "deck.pptx", motion=motion
        )


def test_blocked_quality_never_writes_notes(tmp_path: Path):
    adapter = FakeAdapter(quality=_blocked_quality())
    motion = MotionOptions(notes=("不会落盘",))
    result = PresentationService(adapter).render_from_svgs(
        ["<svg/>"], tmp_path / "deck.pptx", motion=motion
    )

    assert result.success is False
    assert result.motion_applied == {}
    assert adapter.convert_calls == []
    # 门禁时刻快照即证明：门禁前未写备注
    assert adapter.notes_at_quality == {}


def test_convert_error_reports_empty_motion_applied(tmp_path: Path):
    adapter = FakeAdapter(convert_error=PptMasterRunError("boom"))
    motion = MotionOptions(transition="fade", notes=("p1",))
    result = PresentationService(adapter).render_from_svgs(
        ["<svg/>"], tmp_path / "deck.pptx", motion=motion
    )

    assert result.success is False
    # 转换失败时 motion_applied 仍反映已写入的备注（notes 已落盘，只是 convert 抛了）
    assert result.motion_applied["transition"] == "fade"
    assert result.motion_applied["notes_count"] == 1


# --------------------------------------------------------------------------- #
# 入参校验
# --------------------------------------------------------------------------- #
def test_validate_svgs_empty():
    with pytest.raises(PresentationInputError, match="至少"):
        _validate_svgs([])


def test_validate_svgs_too_many():
    with pytest.raises(PresentationInputError, match="页数超限"):
        _validate_svgs(["<svg/>"] * 201)


def test_validate_svgs_blank_item():
    with pytest.raises(PresentationInputError, match="第 2 页"):
        _validate_svgs(["<svg/>", "   "])


def test_validate_svgs_oversized():
    big = "x" * (5 * 1024 * 1024 + 1)
    with pytest.raises(PresentationInputError, match="超过"):
        _validate_svgs([big])


def test_safe_output_path_accepts_absolute_pptx(tmp_path: Path):
    out = tmp_path / "sub" / "deck.pptx"
    assert _safe_output_path(out) == out


def test_safe_output_path_rejects_non_pptx(tmp_path: Path):
    with pytest.raises(PresentationInputError, match=".pptx"):
        _safe_output_path(tmp_path / "deck.txt")


def test_safe_output_path_rejects_backslash_name():
    # 跨平台：文件名含反斜杠一律拒绝（不受 str(绝对路径) 在 Windows 上
    # 天然带反斜杠影响——旧实现会误杀所有 Windows 绝对路径）。
    with pytest.raises(PresentationInputError, match="非法"):
        _safe_output_path(Path("evil\\name.pptx"))


# --------------------------------------------------------------------------- #
# 旁白（P3.2）
# --------------------------------------------------------------------------- #
def test_narration_called_with_correct_voice_rate(tmp_path: Path):
    adapter = FakeAdapter()
    narration = NarrationOptions(voice="zh-CN-YunxiNeural", rate="+20%")
    motion = MotionOptions(notes=("第一页", "第二页"))
    PresentationService(adapter).render_from_svgs(
        ["<svg>1</svg>", "<svg>2</svg>"],
        tmp_path / "deck.pptx",
        motion=motion,
        narration=narration,
    )
    assert len(adapter.narration_calls) == 1
    _, provider, voice, voice_id, rate = adapter.narration_calls[0]
    assert provider == "edge"
    assert voice == "zh-CN-YunxiNeural"
    assert voice_id == ""
    assert rate == "+20%"


def test_narration_passes_provider_and_voice_id(tmp_path: Path):
    adapter = FakeAdapter()
    narration = NarrationOptions(
        provider="elevenlabs", voice="ignored", voice_id="voice_abc", rate="+0%"
    )
    motion = MotionOptions(notes=("p1", "p2"))
    PresentationService(adapter).render_from_svgs(
        ["<svg>1</svg>", "<svg>2</svg>"],
        tmp_path / "deck.pptx",
        motion=motion,
        narration=narration,
    )
    _, provider, _voice, voice_id, _rate = adapter.narration_calls[0]
    assert provider == "elevenlabs"
    assert voice_id == "voice_abc"


def test_narration_passes_audio_dir_to_convert(tmp_path: Path):
    adapter = FakeAdapter()
    narration = NarrationOptions()
    motion = MotionOptions(notes=("p1", "p2"))
    PresentationService(adapter).render_from_svgs(
        ["<svg>1</svg>", "<svg>2</svg>"],
        tmp_path / "deck.pptx",
        motion=motion,
        narration=narration,
    )
    audio_dir, use_timings = adapter.convert_narration[0]
    assert audio_dir is not None
    assert use_timings is True


def test_narration_without_notes_is_error(tmp_path: Path):
    with pytest.raises(PresentationInputError, match="启用旁白时必须为每页填写备注"):
        PresentationService(FakeAdapter()).render_from_svgs(
            ["<svg>1</svg>"],
            tmp_path / "deck.pptx",
            narration=NarrationOptions(),
        )


def test_narration_exceeds_slide_limit(tmp_path: Path):
    from backend.services.ppt_master_adapter import MAX_NARRATION_SLIDES

    svgs = [f"<svg>{i}</svg>" for i in range(MAX_NARRATION_SLIDES + 1)]
    notes = tuple(f"note{i}" for i in range(MAX_NARRATION_SLIDES + 1))
    with pytest.raises(PresentationInputError, match="旁白页数超限"):
        PresentationService(FakeAdapter()).render_from_svgs(
            svgs, tmp_path / "deck.pptx", motion=MotionOptions(notes=notes),
            narration=NarrationOptions(),
        )


def test_narration_response_includes_applied(tmp_path: Path):
    adapter = FakeAdapter()
    narration = NarrationOptions(voice="zh-CN-XiaoxiaoNeural", rate="+0%")
    motion = MotionOptions(notes=("p1",))
    result = PresentationService(adapter).render_from_svgs(
        ["<svg>1</svg>"], tmp_path / "deck.pptx", motion=motion, narration=narration
    )
    assert result.success is True
    assert result.narration_applied["voice"] == "zh-CN-XiaoxiaoNeural"
    assert result.narration_applied["slide_count"] == 1
