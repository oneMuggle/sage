"""PptMasterAdapter 单元测试 —— 用假技能目录驱动真实子进程，不依赖外部网络。

策略：在 tmp_path 下伪造一个"技能目录"（scripts/attribution_guard.py 等），
让被测适配器用当前解释器真实 subprocess 调用这些一次性脚本，从而覆盖
命令组装、报告解析、超时/缺解释器等分支，而不需要真的安装 ppt-master。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from backend.services import ppt_master_adapter as ppm
from backend.services.ppt_master_adapter import (
    PptMasterAdapter,
    PptMasterEnvError,
    PptMasterRunError,
    _interpret_quality,
)

_PASS_REPORT = {
    "summary": {"total": 1, "passed": 1, "warnings": 1, "errors": 0},
    "categories": {
        "blocking": {"count": 0, "issues": []},
        "introduced": {"count": 1, "issues": [{"code": "W001", "message": "minor"}]},
        "inherited": {"count": 0, "issues": []},
    },
}

_FAIL_REPORT = {
    "summary": {"total": 1, "passed": 0, "warnings": 0, "errors": 2},
    "categories": {
        "blocking": {"count": 2, "issues": [{"code": "E1"}, {"code": "E2"}]},
        "introduced": {"count": 0, "issues": []},
        "inherited": {"count": 0, "issues": []},
    },
}


def _make_skill(
    tmp_path: Path,
    *,
    guard_exit: int = 0,
    report: dict | None = _PASS_REPORT,
    converter_ok: bool = True,
    converter_delay: float = 0.0,
    apply_ok: bool = True,
) -> Path:
    root = tmp_path / "skill"
    scripts = root / "scripts"
    scripts.mkdir(parents=True)

    (scripts / "attribution_guard.py").write_text(
        f"import sys\nsys.exit({guard_exit})\n", encoding="utf-8"
    )

    if report is None:
        # 不写报告的检查器（模拟脚本崩溃/未产出）
        checker = "import sys\nsys.exit(0)\n"
    else:
        import json

        payload = json.dumps(report)
        checker = (
            "import json, sys\n"
            "from pathlib import Path\n"
            "proj = Path(sys.argv[1])\n"
            "(proj / 'validation').mkdir(parents=True, exist_ok=True)\n"
            f"(proj / 'validation' / 'svg_quality_report.json').write_text({payload!r}, encoding='utf-8')\n"
        )
    (scripts / "svg_quality_checker.py").write_text(checker, encoding="utf-8")

    converter = (
        "import json, sys, time\n" "from pathlib import Path\n" f"time.sleep({converter_delay})\n"
    )
    if converter_ok:
        converter += (
            "args = sys.argv[1:]\n"
            "out = Path(args[args.index('-o') + 1])\n"
            "out.parent.mkdir(parents=True, exist_ok=True)\n"
            "out.write_bytes(b'PK\\x03\\x04fake')\n"
            "(out.parent / 'convert_args.json').write_text("
            "json.dumps({'argv': args}), encoding='utf-8')\n"
        )
    else:
        converter += "sys.exit(2)\n"
    (scripts / "svg_to_pptx.py").write_text(converter, encoding="utf-8")

    apply_script = (
        "import json, sys\n"
        "from pathlib import Path\n"
        "proj = Path(sys.argv[1])\n"
        "proj.mkdir(parents=True, exist_ok=True)\n"
        "(proj / 'template_install_args.json').write_text("
        "json.dumps({'argv': sys.argv[1:]}), encoding='utf-8')\n"
    )
    if not apply_ok:
        apply_script += "sys.exit(3)\n"
    (scripts / "apply_template.py").write_text(apply_script, encoding="utf-8")

    notes_to_audio = (
        "import json, sys\n"
        "from pathlib import Path\n"
        "proj = Path(sys.argv[1])\n"
        "svg_dir = proj / 'svg_output'\n"
        "svgs = sorted(svg_dir.glob('*.svg')) if svg_dir.is_dir() else []\n"
        "audio_dir = proj / 'audio'\n"
        "audio_dir.mkdir(parents=True, exist_ok=True)\n"
        "slides = [{'index': i+1, 'audio_file': str(audio_dir / f'{i+1:02d}.mp3'), "
        "'duration': 1.0} for i in range(len(svgs))]\n"
        "manifest = {'slides': slides}\n"
        "(audio_dir / 'manifest.json').write_text(json.dumps(manifest), encoding='utf-8')\n"
        "for s in svgs:\n"
        "    (audio_dir / f'{s.stem}.mp3').write_bytes(b'fake')\n"
    )
    (scripts / "notes_to_audio.py").write_text(notes_to_audio, encoding="utf-8")
    return root


def _adapter(root: Path, **kwargs) -> PptMasterAdapter:
    return PptMasterAdapter(skill_root=root, python_executable=sys.executable, **kwargs)


# --------------------------------------------------------------------------- #
# 技能目录解析
# --------------------------------------------------------------------------- #
def test_resolve_skill_root_uses_explicit(tmp_path: Path):
    root = _make_skill(tmp_path)
    assert _adapter(root).skill_root == root.resolve()


def test_resolve_skill_root_missing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("SAGE_PPT_MASTER_ROOT", raising=False)
    monkeypatch.setattr(ppm.Path, "home", classmethod(lambda cls: tmp_path))
    if Path("/opt/agent-skills/ppt-master").exists():
        pytest.skip("/opt/agent-skills/ppt-master 存在，无法构造缺失场景")
    with pytest.raises(PptMasterEnvError):
        PptMasterAdapter(skill_root=None)


# --------------------------------------------------------------------------- #
# 环境 / 完整性
# --------------------------------------------------------------------------- #
@pytest.mark.skipif(
    sys.version_info < (3, 9), reason="技能脚本要求 Python >= 3.9，py38 下环境检查按设计拒绝"
)
def test_check_environment_ok(tmp_path: Path):
    root = _make_skill(tmp_path)
    info = _adapter(root).check_environment()
    assert info["skill_root"] == str(root.resolve())
    assert info["python"] == sys.executable
    assert info["python_version"].startswith(f"{sys.version_info[0]}.")
    assert "narration_ready" in info


@pytest.mark.skipif(
    sys.version_info >= (3, 9), reason="仅在低于技能最低版本的解释器上验证拒绝分支"
)
def test_check_environment_rejects_old_python(tmp_path: Path):
    root = _make_skill(tmp_path)
    with pytest.raises(PptMasterEnvError, match="需要 Python >="):
        _adapter(root).check_environment()


def test_check_environment_guard_failure(tmp_path: Path):
    root = _make_skill(tmp_path, guard_exit=3)
    with pytest.raises(PptMasterEnvError, match="完整性校验失败"):
        _adapter(root).check_environment()


def test_check_environment_missing_script(tmp_path: Path):
    root = _make_skill(tmp_path)
    (root / "scripts" / "svg_to_pptx.py").unlink()
    with pytest.raises(PptMasterEnvError, match="缺少必需脚本"):
        _adapter(root).check_environment()


# --------------------------------------------------------------------------- #
# 质量门禁
# --------------------------------------------------------------------------- #
def test_quality_check_passed(tmp_path: Path):
    adapter = _adapter(_make_skill(tmp_path))
    project = tmp_path / "proj"
    outcome = adapter.quality_check(project)
    assert outcome.passed is True
    assert outcome.blocking_errors == []
    assert len(outcome.warnings) == 1
    assert outcome.report_path is not None
    assert outcome.report_path.is_file()


def test_quality_check_blocking(tmp_path: Path):
    adapter = _adapter(_make_skill(tmp_path, report=_FAIL_REPORT))
    outcome = adapter.quality_check(tmp_path / "proj")
    assert outcome.passed is False
    assert len(outcome.blocking_errors) == 2


def test_quality_check_missing_report(tmp_path: Path):
    adapter = _adapter(_make_skill(tmp_path, report=None))
    with pytest.raises(PptMasterRunError, match="未产出"):
        adapter.quality_check(tmp_path / "proj")


def test_interpret_quality_falls_back_to_summary_errors(tmp_path: Path):
    report = {"summary": {"errors": 1, "warnings": 0}, "categories": {}}
    outcome = _interpret_quality(report, tmp_path / "r.json")
    assert outcome.passed is False


# --------------------------------------------------------------------------- #
# 转换
# --------------------------------------------------------------------------- #
def test_convert_success(tmp_path: Path):
    adapter = _adapter(_make_skill(tmp_path))
    out = tmp_path / "nested" / "deck.pptx"
    outcome = adapter.convert_to_pptx(tmp_path / "proj", out)
    assert out.is_file()
    assert outcome.output_path == out


def test_convert_failure(tmp_path: Path):
    adapter = _adapter(_make_skill(tmp_path, converter_ok=False))
    out = tmp_path / "deck.pptx"
    with pytest.raises(PptMasterRunError, match="转换失败"):
        adapter.convert_to_pptx(tmp_path / "proj", out)
    assert not out.exists()


def _convert_argv(out: Path) -> list[str]:
    import json

    return json.loads((out.parent / "convert_args.json").read_text(encoding="utf-8"))["argv"]


def test_convert_default_argv_unchanged(tmp_path: Path):
    """不传 motion 时 argv 与 Phase 1/2 完全一致（默认行为不变）。"""
    adapter = _adapter(_make_skill(tmp_path))
    out = tmp_path / "deck.pptx"
    project = tmp_path / "proj"
    adapter.convert_to_pptx(project, out)

    assert _convert_argv(out) == [str(project), "--quick-generate", "-o", str(out)]


def test_convert_maps_motion_flags(tmp_path: Path):
    adapter = _adapter(_make_skill(tmp_path))
    out = tmp_path / "deck.pptx"
    motion = ppm.MotionOptions(
        transition="morph",
        transition_duration=0.8,
        auto_advance=5.0,
        notes=("第一页备注", "第二页备注"),
    )
    adapter.convert_to_pptx(tmp_path / "proj", out, motion=motion)

    argv = _convert_argv(out)
    assert argv[argv.index("-t") + 1] == "morph"
    assert argv[argv.index("--transition-duration") + 1] == "0.8"
    assert argv[argv.index("--auto-advance") + 1] == "5"
    assert "--with-notes" in argv


def test_convert_maps_animate_elements_to_auto(tmp_path: Path):
    """对象动画已在 quick-generate 下实测可用（M5 spike），映射为 ``-a auto``。"""
    adapter = _adapter(_make_skill(tmp_path))
    out = tmp_path / "deck.pptx"
    adapter.convert_to_pptx(tmp_path / "proj", out, motion=ppm.MotionOptions(animate_elements=True))

    argv = _convert_argv(out)
    assert argv[argv.index("-a") + 1] == "auto"


def test_convert_without_animate_elements_omits_animation(tmp_path: Path):
    adapter = _adapter(_make_skill(tmp_path))
    out = tmp_path / "deck.pptx"
    adapter.convert_to_pptx(tmp_path / "proj", out, motion=ppm.MotionOptions(transition="fade"))

    argv = _convert_argv(out)
    assert "-a" not in argv
    assert "--animation" not in argv


def test_convert_motion_without_notes_omits_with_notes(tmp_path: Path):
    adapter = _adapter(_make_skill(tmp_path))
    out = tmp_path / "deck.pptx"
    adapter.convert_to_pptx(tmp_path / "proj", out, motion=ppm.MotionOptions(transition="fade"))

    argv = _convert_argv(out)
    assert argv[argv.index("-t") + 1] == "fade"
    assert "--with-notes" not in argv
    assert "--transition-duration" not in argv
    assert "--auto-advance" not in argv


def test_motion_options_rejects_unknown_transition():
    with pytest.raises(ValueError, match="转场"):
        ppm.MotionOptions(transition="bogus")


def test_motion_options_rejects_duration_out_of_range():
    with pytest.raises(ValueError, match="转场时长"):
        ppm.MotionOptions(transition_duration=10.0)
    with pytest.raises(ValueError, match="转场时长"):
        ppm.MotionOptions(transition_duration=0.0)


def test_motion_options_rejects_negative_auto_advance():
    with pytest.raises(ValueError, match="自动换片"):
        ppm.MotionOptions(auto_advance=-1.0)


# --------------------------------------------------------------------------- #
# 模板安装
# --------------------------------------------------------------------------- #
def test_apply_templates_passes_roots_and_skip_validation(tmp_path: Path):
    import json

    adapter = _adapter(_make_skill(tmp_path))
    project = tmp_path / "proj"
    root_a = tmp_path / "lib" / "brands" / "acme"
    root_b = tmp_path / "lib" / "layouts" / "brief"
    adapter.apply_templates(project, [root_a, root_b])

    receipt = json.loads((project / "template_install_args.json").read_text(encoding="utf-8"))
    argv = receipt["argv"]
    assert argv[0] == str(project)
    assert argv[argv.index("--root") + 1] == str(root_a)
    assert argv[argv.index("--root", argv.index("--root") + 1) + 1] == str(root_b)
    assert "--skip-validation" in argv


def test_apply_templates_empty_roots_is_noop(tmp_path: Path):
    root = _make_skill(tmp_path)
    (root / "scripts" / "apply_template.py").unlink()
    # 无模板时不应触碰脚本（即便技能里没有 apply_template.py）
    _adapter(root).apply_templates(tmp_path / "proj", [])


def test_apply_templates_missing_script(tmp_path: Path):
    root = _make_skill(tmp_path)
    (root / "scripts" / "apply_template.py").unlink()
    with pytest.raises(PptMasterEnvError, match="模板安装脚本"):
        _adapter(root).apply_templates(tmp_path / "proj", [tmp_path / "lib" / "brands" / "x"])


def test_apply_templates_failure(tmp_path: Path):
    adapter = _adapter(_make_skill(tmp_path, apply_ok=False))
    with pytest.raises(PptMasterRunError, match="模板安装失败"):
        adapter.apply_templates(tmp_path / "proj", [tmp_path / "lib" / "brands" / "x"])


# --------------------------------------------------------------------------- #
# 子进程边界
# --------------------------------------------------------------------------- #
def test_run_missing_interpreter(tmp_path: Path):
    root = _make_skill(tmp_path)
    adapter = PptMasterAdapter(skill_root=root, python_executable="/nonexistent/python-xyz")
    with pytest.raises(PptMasterEnvError, match="解释器不可用"):
        adapter.check_environment()


def test_run_timeout(tmp_path: Path):
    adapter = _adapter(_make_skill(tmp_path, converter_delay=5), timeout_s=0.2)
    with pytest.raises(PptMasterRunError, match="超时"):
        adapter.convert_to_pptx(tmp_path / "proj", tmp_path / "deck.pptx")


# --------------------------------------------------------------------------- #
# 旁白（P3.2）
# --------------------------------------------------------------------------- #
@pytest.mark.skipif(
    sys.version_info < (3, 9), reason="技能脚本要求 Python >= 3.9，py38 下环境检查按设计拒绝"
)
def test_check_environment_includes_narration_ready(tmp_path: Path):
    root = _make_skill(tmp_path)
    info = _adapter(root).check_environment()
    # edge-tts 是否安装取决于运行环境，只验证字段存在且为布尔值
    assert isinstance(info["narration_ready"], bool)


def test_synthesize_narration_success(tmp_path: Path):
    adapter = _adapter(_make_skill(tmp_path))
    project = tmp_path / "proj"
    svg_dir = project / "svg_output"
    svg_dir.mkdir(parents=True)
    (svg_dir / "01.svg").write_text("<svg/>", encoding="utf-8")
    (svg_dir / "02.svg").write_text("<svg/>", encoding="utf-8")
    notes_dir = project / "notes"
    notes_dir.mkdir(parents=True)
    (notes_dir / "01.md").write_text("第一页", encoding="utf-8")
    (notes_dir / "02.md").write_text("第二页", encoding="utf-8")

    outcome = adapter.synthesize_narration(project, voice="zh-CN-YunxiNeural", rate="+10%")

    assert outcome.slide_count == 2
    assert outcome.audio_dir == project / "audio"
    assert len(outcome.manifest["slides"]) == 2


def test_synthesize_narration_manifest_mismatch(tmp_path: Path):
    """manifest slides 数量与 svg_output 不一致时抛 PptMasterRunError。"""
    root = tmp_path / "skill"
    scripts = root / "scripts"
    scripts.mkdir(parents=True)
    # guard
    (scripts / "attribution_guard.py").write_text("import sys\nsys.exit(0)\n", encoding="utf-8")
    # 写一份只有 1 条 slide 的 manifest，但项目里有 2 个 SVG
    bad_notes_to_audio = (
        "import json, sys\n"
        "from pathlib import Path\n"
        "proj = Path(sys.argv[1])\n"
        "audio_dir = proj / 'audio'\n"
        "audio_dir.mkdir(parents=True, exist_ok=True)\n"
        "manifest = {'slides': [{'index': 1, 'audio_file': '01.mp3', 'duration': 1.0}]}\n"
        "(audio_dir / 'manifest.json').write_text(json.dumps(manifest), encoding='utf-8')\n"
    )
    (scripts / "notes_to_audio.py").write_text(bad_notes_to_audio, encoding="utf-8")
    (scripts / "svg_to_pptx.py").write_text("import sys\n", encoding="utf-8")
    (scripts / "svg_quality_checker.py").write_text("import sys\n", encoding="utf-8")

    adapter = _adapter(root)
    project = tmp_path / "proj"
    svg_dir = project / "svg_output"
    svg_dir.mkdir(parents=True)
    (svg_dir / "01.svg").write_text("<svg/>", encoding="utf-8")
    (svg_dir / "02.svg").write_text("<svg/>", encoding="utf-8")

    with pytest.raises(PptMasterRunError, match="manifest 页数"):
        adapter.synthesize_narration(project)


def test_convert_with_narration_argv(tmp_path: Path):
    """带旁白时 convert argv 必须包含 --narration-audio-dir 和 --use-narration-timings。"""
    import json

    adapter = _adapter(_make_skill(tmp_path))
    project = tmp_path / "proj"
    project.mkdir(parents=True)
    audio_dir = project / "audio"
    audio_dir.mkdir()
    out = tmp_path / "deck.pptx"

    adapter.convert_to_pptx(
        project, out, narration_audio_dir=audio_dir, use_narration_timings=True
    )

    # converter stub 把 argv 写到 out.parent/convert_args.json
    argv = json.loads((tmp_path / "convert_args.json").read_text(encoding="utf-8"))["argv"]
    assert "--narration-audio-dir" in argv
    idx = argv.index("--narration-audio-dir")
    assert argv[idx + 1] == str(audio_dir)
    assert "--use-narration-timings" in argv
