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
        "manifest = {'schema': 'ppt-master.narration.v1', 'provider': 'edge'}\n"
        "(audio_dir / 'manifest.json').write_text(json.dumps(manifest), encoding='utf-8')\n"
        "(proj / 'narration_args.json').write_text("
        "json.dumps({'argv': sys.argv[1:]}), encoding='utf-8')\n"
        "for s in svgs:\n"
        "    (audio_dir / f'{s.stem}.mp3').write_bytes(b'fake')\n"
    )
    (scripts / "notes_to_audio.py").write_text(notes_to_audio, encoding="utf-8")

    # Layer B：source_to_md.py stub — 把 argv 写到 <output>.args.json，然后生成一份假 md
    source_to_md = (
        "import json, sys\n"
        "from pathlib import Path\n"
        "args = sys.argv[1:]\n"
        "# 解析 -o 参数拿到输出路径\n"
        "out_path = None\n"
        "for i, a in enumerate(args):\n"
        "    if a == '-o' and i + 1 < len(args):\n"
        "        out_path = Path(args[i + 1])\n"
        "        break\n"
        "if out_path is None:\n"
        "    sys.exit(4)\n"
        "out_path.parent.mkdir(parents=True, exist_ok=True)\n"
        "out_path.write_text('# 假文档\\n\\n源文件：' + args[0] + '\\n', encoding='utf-8')\n"
        "(out_path.parent / (out_path.name + '.args.json')).write_text("
        "json.dumps({'argv': args}), encoding='utf-8')\n"
    )
    (scripts / "source_to_md.py").write_text(source_to_md, encoding="utf-8")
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
<<<<<<< HEAD
@pytest.mark.skipif(
    sys.version_info < (3, 9), reason="技能脚本要求 Python >= 3.9，py38 下环境检查按设计拒绝"
)
=======
>>>>>>> origin/main
def test_check_environment_ok(tmp_path: Path):
    root = _make_skill(tmp_path)
    info = _adapter(root).check_environment()
    assert info["skill_root"] == str(root.resolve())
    assert info["python"] == sys.executable
<<<<<<< HEAD
    assert info["python_version"].startswith(f"{sys.version_info[0]}.")
    assert "narration_ready" in info


@pytest.mark.skipif(
    sys.version_info >= (3, 9), reason="仅在低于技能最低版本的解释器上验证拒绝分支"
)
def test_check_environment_rejects_old_python(tmp_path: Path):
    root = _make_skill(tmp_path)
    with pytest.raises(PptMasterEnvError, match="需要 Python >="):
        _adapter(root).check_environment()


=======
    assert "narration_ready" in info


>>>>>>> origin/main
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
<<<<<<< HEAD
@pytest.mark.skipif(
    sys.version_info < (3, 9), reason="技能脚本要求 Python >= 3.9，py38 下环境检查按设计拒绝"
)
=======
>>>>>>> origin/main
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
    assert outcome.manifest.get("schema") == "ppt-master.narration.v1"


def test_synthesize_narration_manifest_mismatch(tmp_path: Path):
    """audio mp3 数量与 svg_output 不一致时抛 PptMasterRunError。"""
    root = tmp_path / "skill"
    scripts = root / "scripts"
    scripts.mkdir(parents=True)
    # guard
    (scripts / "attribution_guard.py").write_text("import sys\nsys.exit(0)\n", encoding="utf-8")
    # 只写 1 个 mp3 文件，但项目里有 2 个 SVG
    bad_notes_to_audio = (
        "import json, sys\n"
        "from pathlib import Path\n"
        "proj = Path(sys.argv[1])\n"
        "audio_dir = proj / 'audio'\n"
        "audio_dir.mkdir(parents=True, exist_ok=True)\n"
        "manifest = {'schema': 'ppt-master.narration.v1'}\n"
        "(audio_dir / 'manifest.json').write_text(json.dumps(manifest), encoding='utf-8')\n"
        "(audio_dir / '01.mp3').write_bytes(b'fake')\n"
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

    with pytest.raises(PptMasterRunError, match="audio 页数"):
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


# --------------------------------------------------------------------------- #
# 多 TTS provider（Layer C）
# --------------------------------------------------------------------------- #
def _narration_project(tmp_path: Path) -> Path:
    """构造一个最小可合成旁白的项目（2 页 SVG + 2 页备注）。"""
    project = tmp_path / "proj"
    svg_dir = project / "svg_output"
    svg_dir.mkdir(parents=True)
    (svg_dir / "01.svg").write_text("<svg/>", encoding="utf-8")
    (svg_dir / "02.svg").write_text("<svg/>", encoding="utf-8")
    notes_dir = project / "notes"
    notes_dir.mkdir(parents=True)
    (notes_dir / "01.md").write_text("第一页", encoding="utf-8")
    (notes_dir / "02.md").write_text("第二页", encoding="utf-8")
    return project


def _read_narration_argv(tmp_path: Path) -> list:
    import json as _json

    return _json.loads((tmp_path / "proj" / "narration_args.json").read_text(encoding="utf-8"))[
        "argv"
    ]


def test_synthesize_narration_cosyvoice_passes_provider_and_voice_id(tmp_path: Path):
    """非 edge provider：argv 须含 --provider cosyvoice + --voice-id，不带 --rate。"""
    adapter = _adapter(_make_skill(tmp_path))
    project = _narration_project(tmp_path)

    adapter.synthesize_narration(
        project, provider="cosyvoice", voice_id="longxiaochun"
    )

    argv = _read_narration_argv(tmp_path)
    assert "--provider" in argv
    assert argv[argv.index("--provider") + 1] == "cosyvoice"
    assert "--voice-id" in argv
    assert argv[argv.index("--voice-id") + 1] == "longxiaochun"
    assert "--voice" not in argv
    assert "--rate" not in argv


def test_synthesize_narration_edge_uses_voice_and_rate(tmp_path: Path):
    """edge provider：argv 须含 --voice 与 --rate，不带 --voice-id。"""
    adapter = _adapter(_make_skill(tmp_path))
    project = _narration_project(tmp_path)

    adapter.synthesize_narration(
        project, provider="edge", voice="zh-CN-YunxiNeural", rate="+20%"
    )

    argv = _read_narration_argv(tmp_path)
    assert argv[argv.index("--provider") + 1] == "edge"
    assert "--voice" in argv
    assert argv[argv.index("--voice") + 1] == "zh-CN-YunxiNeural"
    assert "--rate" in argv
    assert argv[argv.index("--rate") + 1] == "+20%"
    assert "--voice-id" not in argv


def test_synthesize_narration_voice_id_takes_precedence_over_voice(tmp_path: Path):
    """同时传 voice_id 与 voice 时，argv 仅带 --voice-id（voice_id 优先）。"""
    adapter = _adapter(_make_skill(tmp_path))
    project = _narration_project(tmp_path)

    adapter.synthesize_narration(
        project,
        provider="elevenlabs",
        voice="ignored-named-voice",
        voice_id="21m00Tcm4TlvDq8ikWAM",
    )

    argv = _read_narration_argv(tmp_path)
    assert argv[argv.index("--provider") + 1] == "elevenlabs"
    assert "--voice-id" in argv
    assert argv[argv.index("--voice-id") + 1] == "21m00Tcm4TlvDq8ikWAM"
    assert "--voice" not in argv


def test_synthesize_narration_unsupported_provider_raises(tmp_path: Path):
    """未注册的 provider 在 adapter 层直接抛 PptMasterRunError，不发起 subprocess。"""
    adapter = _adapter(_make_skill(tmp_path))
    project = _narration_project(tmp_path)

    with pytest.raises(PptMasterRunError, match="不支持的 TTS provider"):
        adapter.synthesize_narration(project, provider="nonexistent-tts")


def test_check_tts_providers_reflects_edge_and_api_keys(tmp_path: Path, monkeypatch):
    """check_tts_providers：edge 反映 narration_ready；其他按 env 变量判定。"""
    adapter = _adapter(_make_skill(tmp_path))
    monkeypatch.delenv("ELEVENLABS_API_KEY", raising=False)
    monkeypatch.delenv("MINIMAX_API_KEY", raising=False)
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    providers = adapter.check_tts_providers()

    # edge 是 bool（取决于 edge_tts 是否装）；其他 provider 因 env 缺失全 false
    assert isinstance(providers["edge"], bool)
    assert providers["elevenlabs"] is False
    assert providers["minimax"] is False
    assert providers["openai"] is False
    # cosyvoice / qwen 共享 DASHSCOPE_API_KEY
    assert providers["cosyvoice"] is False
    assert providers["qwen"] is False

    monkeypatch.setenv("OPENAI_API_KEY", "sk-synthetic-for-test")
    providers_with_key = adapter.check_tts_providers()
    assert providers_with_key["openai"] is True
    # 其他未设置的仍 false
    assert providers_with_key["elevenlabs"] is False


# --------------------------------------------------------------------------- #
# 文档 → Markdown（Layer B）
# --------------------------------------------------------------------------- #
def test_convert_source_to_markdown_success(tmp_path: Path):
    """PDF 文档走 source_to_md.py 成功，产出 md 文件且 argv 含 -t / -o。"""
    import json

    adapter = _adapter(_make_skill(tmp_path))
    source = tmp_path / "paper.pdf"
    source.write_bytes(b"%PDF-1.4 fake")
    out_dir = tmp_path / "md_out"

    outcome = adapter.convert_source_to_markdown(source, out_dir, source_type="pdf")

    assert outcome.markdown_path == out_dir / "paper.md"
    assert outcome.markdown_path.is_file()
    assert "# 假文档" in outcome.markdown_text
    assert outcome.source_type == "pdf"
    # argv 记录
    argv = json.loads(
        (out_dir / "paper.md.args.json").read_text(encoding="utf-8")
    )["argv"]
    assert "-t" in argv
    assert argv[argv.index("-t") + 1] == "pdf"
    assert "-o" in argv
    assert argv[argv.index("-o") + 1] == str(out_dir / "paper.md")


def test_convert_source_to_markdown_auto_detects_type(tmp_path: Path):
    """source_type 默认 'auto'，不指定时 argv 带 -t auto。"""
    import json

    adapter = _adapter(_make_skill(tmp_path))
    source = tmp_path / "report.docx"
    source.write_bytes(b"PK\x03\x04fake")
    out_dir = tmp_path / "md_out"

    outcome = adapter.convert_source_to_markdown(source, out_dir)

    assert outcome.source_type == "auto"
    argv = json.loads(
        (out_dir / "report.md.args.json").read_text(encoding="utf-8")
    )["argv"]
    assert argv[argv.index("-t") + 1] == "auto"


def test_convert_source_to_markdown_unsupported_type_raises(tmp_path: Path):
    """不支持的 source_type 在 adapter 层直接抛 PptMasterRunError。"""
    adapter = _adapter(_make_skill(tmp_path))
    source = tmp_path / "whatever.xyz"
    source.write_text("nope", encoding="utf-8")

    with pytest.raises(PptMasterRunError, match="不支持的源类型"):
        adapter.convert_source_to_markdown(
            source, tmp_path / "md_out", source_type="xyz"
        )


def test_convert_source_to_markdown_missing_source_raises(tmp_path: Path):
    """源文件不存在时抛 PptMasterRunError。"""
    adapter = _adapter(_make_skill(tmp_path))

    with pytest.raises(PptMasterRunError, match="源文件不存在"):
        adapter.convert_source_to_markdown(
            tmp_path / "does_not_exist.pdf", tmp_path / "md_out"
        )
