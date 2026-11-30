"""PptMasterAdapter — 原位调用官方 ppt-master 技能脚本的确定性工程层。

只负责 ppt-master 的"工程转换"部分，不含 AI 创作：

    svg_output/*.svg
        -> svg_quality_checker.py（质量门禁，写 validation/svg_quality_report.json）
        -> svg_to_pptx.py --quick-generate（SVG -> 原生可编辑 DrawingML PPTX）

为什么"原位调用"而不是把脚本拷进仓：

    scripts/attribution_guard.py 会相对技能根目录校验 SKILL.md 元数据、
    LICENSE 的 sha256、SPONSORS 文件与各闸门脚本；把脚本拷到别处会让
    守卫失败（exit != 0），脚本拒绝运行。因此本适配器必须指向一份完整的
    官方技能目录（含 scripts/ 与 SKILL.md），通过 subprocess 调用，禁止拷贝。

安全约束：
    - 无 shell，参数以 list 传入，杜绝命令注入；
    - 每次调用带超时；
    - 文本统一以 UTF-8 解码、errors="replace"，避免 Windows 控制台编码炸。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import xml.etree.ElementTree as ET  # noqa: N817
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

__all__ = [
    "PptMasterAdapter",
    "PptMasterEnvError",
    "PptMasterRunError",
    "QualityOutcome",
    "ConversionOutcome",
    "MotionOptions",
    "NarrationOptions",
    "NarrationOutcome",
    "SourceConversionOutcome",
    "RoundtripImportOutcome",
    "RoundtripExportOutcome",
    "SUPPORTED_TTS_PROVIDERS",
    "TTS_PROVIDER_API_KEY_ENV",
    "SUPPORTED_SOURCE_TYPES",
    "MAX_ROUNDTRIP_SLIDES",
]

_DEFAULT_TIMEOUT_S = 180.0
_NARRATION_TIMEOUT_S = 600.0
_ROUNDTRIP_TIMEOUT_S = 600.0
_GUARD_MARKER = "attribution_guard.py"

# svg_to_pptx.py -t/--transition 的常用子集（原生转场键，全部由技能支持）。
SUPPORTED_TRANSITIONS = frozenset({"none", "fade", "push", "wipe", "split", "morph", "cut", "zoom"})
MIN_TRANSITION_DURATION = 0.1
MAX_TRANSITION_DURATION = 3.0

# 旁白（P3.2）：edge-tts 在线合成 + 按音频时长自动换片；页数硬限避免大文档长时间阻塞。
MAX_NARRATION_SLIDES = 30

# Layer C：多 TTS 后端支持（ppt-master 的 notes_to_audio.py 已实现 6 种 provider）
SUPPORTED_TTS_PROVIDERS = frozenset({
    "edge", "elevenlabs", "minimax", "qwen", "cosyvoice", "openai"
})
# provider → 必需的环境变量名（edge 不需要 API key）
TTS_PROVIDER_API_KEY_ENV = {
    "elevenlabs": "ELEVENLABS_API_KEY",
    "minimax": "MINIMAX_API_KEY",
    "qwen": "DASHSCOPE_API_KEY",
    "cosyvoice": "DASHSCOPE_API_KEY",
    "openai": "OPENAI_API_KEY",
}

# Layer B：文档直转 Markdown（source_to_md.py 支持的类型）
SUPPORTED_SOURCE_TYPES = frozenset({"auto", "pdf", "doc", "excel", "pptx", "web", "markdown", "text"})

# Layer A / P3.4：roundtrip（PPTX → 可编辑 SVG → PPTX）。页数硬限，避免超大文件
# 把桌面端内存与导出时间拖垮。
MAX_ROUNDTRIP_SLIDES = 60

#: 导出回执里固定的计数字段（ppt-master stdout: "Round-trip export summary: ..."）。
_ROUNDTRIP_RECEIPT_KEYS = (
    "output_pages",
    "passthrough",
    "cloned_passthrough",
    "patched",
    "rebuilt",
)

#: roundtrip 工作区里由 ppt-master 固定写出的目录名。
_ROUNDTRIP_AUTHORING_DIR = "authoring-svg-flat"
_ROUNDTRIP_MANIFEST_REL = "analysis/roundtrip_manifest.json"
_ROUNDTRIP_SUMMARY_REL = "authoring-svg-flat/authoring_summary.json"
_ROUNDTRIP_SOURCE_REL = "sources/source.pptx"

_SVG_NS = "{http://www.w3.org/2000/svg}"
_TEXT_SUMMARY_MAX_CHARS = 200


class PptMasterEnvError(RuntimeError):
    """ppt-master 运行环境不可用（技能目录缺失 / 完整性校验失败 / 解释器缺失）。"""


class PptMasterRunError(RuntimeError):
    """脚本实际运行但失败（非零退出或报告不可解析）。"""


@dataclass
class QualityOutcome:
    """一次质量检查的结果。"""

    passed: bool
    blocking_errors: list
    warnings: list
    summary: dict
    report_path: Optional[Path]
    raw: dict = field(default_factory=dict)


@dataclass
class ConversionOutcome:
    """一次 SVG->PPTX 转换的结果。"""

    output_path: Path
    postflight_report_path: Optional[Path]
    stdout: str


@dataclass(frozen=True)
class MotionOptions:
    """P3.1 动效参数。

    adapter 只消费 ``transition`` / ``transition_duration`` /
    ``auto_advance`` / ``animate_elements`` / ``notes``（非空 -> ``--with-notes``）；
    ``notes`` 的正文由服务层写进项目 ``notes/NN.md``，adapter 不读取其内容。
    ``animate_elements`` 映射为 ``-a auto``：M5 spike 已实测 quick-generate
    扁平导出下对顶层 ``<g id>`` 分组产出原生对象动画。
    """

    transition: Optional[str] = None
    transition_duration: Optional[float] = None
    auto_advance: Optional[float] = None
    animate_elements: bool = False
    notes: Tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.transition is not None and self.transition not in SUPPORTED_TRANSITIONS:
            raise ValueError(f"不支持的转场：{self.transition}")
        duration = self.transition_duration
        if duration is not None and not (
            MIN_TRANSITION_DURATION <= duration <= MAX_TRANSITION_DURATION
        ):
            raise ValueError(
                f"转场时长需在 {MIN_TRANSITION_DURATION}–"
                f"{MAX_TRANSITION_DURATION} 秒之间：{duration}"
            )
        if self.auto_advance is not None and self.auto_advance <= 0:
            raise ValueError(f"自动换片秒数必须大于 0：{self.auto_advance}")


@dataclass(frozen=True)
class NarrationOptions:
    """P3.2 旁白参数。

    voice 与 rate 直接传给 ``notes_to_audio.py --voice/--rate``；
    provider 指定 TTS 后端（edge/elevenlabs/minimax/qwen/cosyvoice/openai）；
    voice_id 用于 provider-specific 的语音 ID（如 ElevenLabs 的 voice_id）。
    """

    provider: str = "edge"
    voice: str = "zh-CN-XiaoxiaoNeural"
    voice_id: str = ""
    rate: str = "+0%"

    def __post_init__(self) -> None:
        if self.provider not in SUPPORTED_TTS_PROVIDERS:
            raise ValueError(f"不支持的 TTS provider：{self.provider}")


@dataclass
class NarrationOutcome:
    """一次旁白合成的结果。"""

    audio_dir: Path
    manifest: dict
    slide_count: int


@dataclass
class SourceConversionOutcome:
    """Layer B：一次文档 → Markdown 转换的结果。"""

    markdown_path: Path
    markdown_text: str
    source_type: str
    images_dir: Optional[Path]


@dataclass
class RoundtripImportOutcome:
    """Layer A / P3.4：一次 PPTX → roundtrip 工作区 导入的结果。

    ``slides`` 是页清单：每项带 SVG 相对/绝对路径、可见文字摘要，以及
    ppt-master ``authoring_summary.json`` 里的结构计数（文本元素、图片、
    表格、语义形状）。上游摘要**只有计数、没有文字正文**，所以文字摘要
    由 sage 自己从 SVG 的 ``<text>`` 抽取。
    """

    project_dir: Path
    slide_count: int
    slides: List[Dict[str, object]] = field(default_factory=list)
    authoring_summary: Dict[str, object] = field(default_factory=dict)
    manifest: Dict[str, object] = field(default_factory=dict)
    sources_path: Optional[Path] = None


@dataclass
class RoundtripExportOutcome:
    """Layer A / P3.4：一次 roundtrip 工作区 → PPTX 导出的结果。

    ``receipt`` 是 ppt-master 的导出回执（output_pages / passthrough /
    cloned_passthrough / patched / rebuilt）。``unchanged_pages_verified``
    表示"没动过的页是否全部走了 passthrough（原 XML 原样保留）"。
    """

    output_path: Path
    receipt: Dict[str, int] = field(default_factory=dict)
    quality_gate: str = "not-provided"
    quality_passed: bool = False
    blocking_errors: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    unchanged_pages_verified: bool = False
    verification: Dict[str, object] = field(default_factory=dict)
    report_path: Optional[Path] = None
    stdout: str = ""


def _resolve_skill_root(explicit: Optional[Path]) -> Path:
    """定位 skills/ppt-master 目录（含 scripts/attribution_guard.py）。

    优先级：显式参数 > 环境变量 SAGE_PPT_MASTER_ROOT > 常见默认位置。
    环境变量/默认位置允许指向技能目录本身，或其上层仓库根（自动加
    skills/ppt-master）。
    """
    candidates: list[Path] = []
    if explicit is not None:
        candidates.append(Path(explicit))

    env_root = os.environ.get("SAGE_PPT_MASTER_ROOT")
    if env_root:
        candidates.append(Path(env_root))

    candidates.extend(
        [
            Path.home() / "project" / "ppt-master" / "skills" / "ppt-master",
            Path("/opt/agent-skills/ppt-master"),
        ]
    )

    for candidate in candidates:
        for base in (candidate, candidate / "skills" / "ppt-master"):
            guard = base / "scripts" / _GUARD_MARKER
            if guard.is_file():
                return base.resolve()

    raise PptMasterEnvError(
        "未找到 ppt-master 技能目录（需含 scripts/attribution_guard.py）。"
        "请设置环境变量 SAGE_PPT_MASTER_ROOT 指向技能目录或其仓库根。"
    )


class PptMasterAdapter:
    """封装对官方 ppt-master 技能脚本的子进程调用。"""

    def __init__(
        self,
        skill_root: Optional[Path] = None,
        python_executable: Optional[str] = None,
        timeout_s: float = _DEFAULT_TIMEOUT_S,
    ) -> None:
        self.skill_root = _resolve_skill_root(skill_root)
        self.python_executable = (
            python_executable or os.environ.get("SAGE_PPT_MASTER_PYTHON") or sys.executable
        )
        self.timeout_s = timeout_s

    # ------------------------------------------------------------------ #
    # 环境 / 完整性
    # ------------------------------------------------------------------ #
    def check_environment(self) -> dict:
        """校验技能完整性（attribution_guard）与脚本存在性。

        返回描述性 dict；任何问题抛 PptMasterEnvError。
        ``narration_ready`` 标记 edge-tts 是否可用（不影响 ready 本身）。
        ``tts_providers`` 标记各 TTS provider 是否可用（API key 是否存在）。
        """
        guard = self.skill_root / "scripts" / _GUARD_MARKER
        converter = self.skill_root / "scripts" / "svg_to_pptx.py"
        checker = self.skill_root / "scripts" / "svg_quality_checker.py"
        notes_to_audio = self.skill_root / "scripts" / "notes_to_audio.py"
        for required in (guard, converter, checker, notes_to_audio):
            if not required.is_file():
                raise PptMasterEnvError(f"技能目录缺少必需脚本：{required}")

        result = self._run([self.python_executable, str(guard)])
        if result.returncode != 0:
            raise PptMasterEnvError(
                "ppt-master 完整性校验失败（attribution_guard 非零退出）："
                f"{result.stderr.strip() or result.stdout.strip()}"
            )
        return {
            "skill_root": str(self.skill_root),
            "python": self.python_executable,
            "narration_ready": self.check_narration_ready(),
            "tts_providers": self.check_tts_providers(),
        }

    def check_narration_ready(self) -> bool:
        """旁白能力探测：edge-tts 是否可在当前后端环境 import。

        不影响 ``ready`` 本身（无旁白时仍能走 Phase 1/2/3.1 流程）。
        """
        try:
            import edge_tts  # noqa: F401
        except ImportError:
            return False
        return True

    def check_tts_providers(self) -> dict:
        """探测各 TTS provider 是否可用。

        edge 总是可用（无需 API key）；其他 provider 检查对应环境变量是否存在。
        """
        edge_ready = self.check_narration_ready()
        providers = {"edge": edge_ready}
        for provider, env_var in TTS_PROVIDER_API_KEY_ENV.items():
            providers[provider] = bool(os.environ.get(env_var))
        return providers

    def synthesize_narration(
        self,
        project_dir: Path,
        *,
        provider: str = "edge",
        voice: str = "zh-CN-XiaoxiaoNeural",
        voice_id: str = "",
        rate: str = "+0%",
    ) -> NarrationOutcome:
        """调用 ``notes_to_audio.py`` 把 ``notes/NN.md`` 合成为音频。

        前置条件：服务层已把备注写入 ``<proj>/notes/NN.md``，且至少有一条非空。
        脚本产出 ``<proj>/audio/manifest.json`` 与音频文件；校验 manifest 条目数
        与 ``svg_output/*.svg`` 页数一致，不一致视为失败。

        provider 支持 edge/elevenlabs/minimax/qwen/cosyvoice/openai；
        非 edge provider 需要对应 API key 环境变量（由路由层校验）。
        voice_id 用于 provider-specific 的语音 ID（如 ElevenLabs），
        非空时优先于 voice 参数。
        """
        project_dir = Path(project_dir)
        script = self.skill_root / "scripts" / "notes_to_audio.py"
        if not script.is_file():
            raise PptMasterEnvError(f"技能目录缺少旁白脚本：{script}")
        if provider not in SUPPORTED_TTS_PROVIDERS:
            raise PptMasterRunError(f"不支持的 TTS provider：{provider}")
        argv = [
            self.python_executable,
            str(script),
            str(project_dir),
            "--provider",
            provider,
        ]
        # voice_id 优先于 voice（provider-specific ID）
        if voice_id:
            argv.extend(["--voice-id", voice_id])
        elif voice:
            argv.extend(["--voice", voice])
        # rate 参数仅对 edge provider 有效
        if provider == "edge":
            argv.extend(["--rate", rate])
        result = self._run_with_timeout(argv, timeout_s=_NARRATION_TIMEOUT_S)
        if result.returncode != 0:
            raise PptMasterRunError(
                "旁白合成失败。"
                f"退出码={result.returncode} "
                f"stdout={result.stdout.strip()} stderr={result.stderr.strip()}"
            )
        manifest_path = project_dir / "audio" / "manifest.json"
        manifest = _load_json(manifest_path)
        if manifest is None:
            raise PptMasterRunError(
                f"旁白脚本未产出可解析的 manifest：{manifest_path}"
            )
        audio_dir = project_dir / "audio"
        svg_count = len(list((project_dir / "svg_output").glob("*.svg")))
        audio_count = len(list(audio_dir.glob("*.mp3")))
        if audio_count != svg_count:
            raise PptMasterRunError(
                f"audio 页数（{audio_count}）与 SVG 页数（{svg_count}）不一致"
            )
        return NarrationOutcome(audio_dir=audio_dir, manifest=manifest, slide_count=svg_count)

    # ------------------------------------------------------------------ #
    # 文档 → Markdown（Layer B）
    # ------------------------------------------------------------------ #
    def convert_source_to_markdown(
        self,
        source_path: Path,
        output_dir: Path,
        *,
        source_type: str = "auto",
    ) -> SourceConversionOutcome:
        """调用 ``source_to_md.py`` 把源文档（PDF/DOCX/PPTX/...）转为 Markdown。

        输出写到 ``<output_dir>/<stem>.md``；提取的图片落在同级
        ``<output_dir>/<stem>_images/``（若脚本产出）。
        """
        source_path = Path(source_path)
        output_dir = Path(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)
        if not source_path.is_file():
            raise PptMasterRunError(f"源文件不存在：{source_path}")
        if source_type not in SUPPORTED_SOURCE_TYPES:
            raise PptMasterRunError(f"不支持的源类型：{source_type}")
        script = self.skill_root / "scripts" / "source_to_md.py"
        if not script.is_file():
            raise PptMasterEnvError(f"技能目录缺少 source_to_md.py：{script}")
        md_path = output_dir / f"{source_path.stem}.md"
        argv = [
            self.python_executable,
            str(script),
            str(source_path),
            "-t", source_type,
            "-o", str(md_path),
        ]
        result = self._run_with_timeout(argv, timeout_s=_NARRATION_TIMEOUT_S)
        if result.returncode != 0:
            raise PptMasterRunError(
                "文档 → Markdown 转换失败。"
                f"退出码={result.returncode} "
                f"stdout={result.stdout.strip()} stderr={result.stderr.strip()}"
            )
        if not md_path.is_file():
            raise PptMasterRunError(f"source_to_md.py 未产出 Markdown：{md_path}")
        markdown_text = md_path.read_text(encoding="utf-8", errors="replace")
        images_dir = output_dir / f"{source_path.stem}_images"
        return SourceConversionOutcome(
            markdown_path=md_path,
            markdown_text=markdown_text,
            source_type=source_type,
            images_dir=images_dir if images_dir.is_dir() else None,
        )

    # ------------------------------------------------------------------ #
    # 质量门禁
    # ------------------------------------------------------------------ #
    def quality_check(self, project_dir: Path) -> QualityOutcome:
        """对 quick 导出运行最终质量门禁，写入并解析 validation 报告。

        quick 导出路径无需 spec_lock.md；报告固定落在
        ``<project>/validation/svg_quality_report.json``（convert 步骤会读取它）。
        """
        project_dir = Path(project_dir)
        checker = self.skill_root / "scripts" / "svg_quality_checker.py"
        result = self._run(
            [
                self.python_executable,
                str(checker),
                str(project_dir),
                "--quick-generate",
                "--canonical-authoring",
                "--stage",
                "final",
                "--json",
            ]
        )
        report_path = project_dir / "validation" / "svg_quality_report.json"
        report = _load_json(report_path)
        if report is None:
            raise PptMasterRunError(
                "质量检查未产出可解析的 JSON 报告。"
                f"退出码={result.returncode} stderr={result.stderr.strip()}"
            )
        return _interpret_quality(report, report_path)

    # ------------------------------------------------------------------ #
    # 转换
    # ------------------------------------------------------------------ #
    def convert_to_pptx(
        self,
        project_dir: Path,
        output_path: Path,
        *,
        motion: Optional[MotionOptions] = None,
        narration_audio_dir: Optional[Path] = None,
        use_narration_timings: bool = False,
    ) -> ConversionOutcome:
        """把 project/svg_output/*.svg 转成原生可编辑 PPTX。

        前置条件：质量门禁已通过且报告写在默认路径（convert 会校验它）。
        ``motion`` 为 None 时 argv 与 Phase 1/2 完全一致（不加任何动效参数）。
        ``narration_audio_dir`` 非空时追加 ``--narration-audio-dir``；搭配
        ``use_narration_timings=True`` 追加 ``--use-narration-timings``。
        """
        project_dir = Path(project_dir)
        output_path = Path(output_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        converter = self.skill_root / "scripts" / "svg_to_pptx.py"
        argv = [
            self.python_executable,
            str(converter),
            str(project_dir),
            "--quick-generate",
            "-o",
            str(output_path),
        ]
        argv.extend(_motion_args(motion))
        argv.extend(_narration_args(narration_audio_dir, use_narration_timings))
        result = self._run(argv)
        if result.returncode != 0 or not output_path.is_file():
            raise PptMasterRunError(
                "SVG->PPTX 转换失败。"
                f"退出码={result.returncode} "
                f"stdout={result.stdout.strip()} stderr={result.stderr.strip()}"
            )
        postflight = project_dir / "validation" / f"{output_path.stem}.report.json"
        return ConversionOutcome(
            output_path=output_path,
            postflight_report_path=postflight if postflight.is_file() else None,
            stdout=result.stdout,
        )

    # ------------------------------------------------------------------ #
    # P3.4：roundtrip（导入 PPTX → 编辑 SVG → 导出 PPTX）
    # ------------------------------------------------------------------ #
    def import_pptx_for_roundtrip(
        self, pptx_path: Path, output_dir: Path
    ) -> RoundtripImportOutcome:
        """PPTX → roundtrip 工作区：SVG + 结构 + 页清单。

        调用 ``pptx_to_svg.py <pptx> -o <output_dir> --inheritance-mode both
        --roundtrip``，产出：

        - ``sources/source.pptx``（原文件副本）
        - ``authoring-svg-flat/slide_XX.svg``（可编辑 SVG，一页一文件）
        - ``authoring-svg-flat/authoring_summary.json``（结构计数，无文字内容）
        - ``analysis/roundtrip_manifest.json``（页序、sha256、part 映射）

        sage 自己从 SVG 抽 ``<text>`` 作为每页文字摘要。页数超过
        ``MAX_ROUNDTRIP_SLIDES`` 时直接拒绝（避免大文件拖垮桌面端）。
        """
        pptx_path = Path(pptx_path)
        output_dir = Path(output_dir)
        if not pptx_path.is_file():
            raise PptMasterEnvError(f"PPTX 不存在：{pptx_path}")
        output_dir.mkdir(parents=True, exist_ok=True)

        script = self.skill_root / "scripts" / "pptx_to_svg.py"
        if not script.is_file():
            raise PptMasterEnvError(f"技能目录缺少 roundtrip 入口脚本：{script}")

        argv = [
            self.python_executable,
            str(script),
            str(pptx_path),
            "-o",
            str(output_dir),
            "--inheritance-mode",
            "both",
            "--roundtrip",
        ]
        result = self._run_with_timeout(argv, timeout_s=_ROUNDTRIP_TIMEOUT_S)
        if result.returncode != 0:
            raise PptMasterRunError(
                "PPTX→SVG roundtrip 导入失败。"
                f"退出码={result.returncode} "
                f"stdout={result.stdout.strip()} stderr={result.stderr.strip()}"
            )

        authoring_dir = output_dir / _ROUNDTRIP_AUTHORING_DIR
        summary_path = authoring_dir / "authoring_summary.json"
        manifest_path = output_dir / _ROUNDTRIP_MANIFEST_REL.lstrip("/")
        sources_path = output_dir / _ROUNDTRIP_SOURCE_REL.lstrip("/")

        summary = _load_json(summary_path) or {}
        manifest = _load_json(manifest_path) or {}
        documents = list(summary.get("documents") or [])

        if len(documents) > MAX_ROUNDTRIP_SLIDES:
            raise PptMasterRunError(
                f"PPTX 页数 {len(documents)} 超过上限 {MAX_ROUNDTRIP_SLIDES}。"
            )

        roster = _build_roundtrip_roster(authoring_dir, summary)
        return RoundtripImportOutcome(
            project_dir=output_dir,
            slide_count=len(documents),
            slides=roster,
            authoring_summary=summary,
            manifest=manifest,
            sources_path=sources_path if sources_path.is_file() else None,
        )

    def export_roundtrip(
        self, project_dir: Path, output_path: Path
    ) -> RoundtripExportOutcome:
        """Roundtrip 工作区 → PPTX：先刷新摘要 + 质量检查 + 导出。

        调用顺序（与上游 ``workflows/edit-native-pptx.md`` 一致）：

        1. ``svg_authoring_view.py <authoring-svg-flat> --refresh-summary``
           （best-effort；脚本缺失或失败不阻断）
        2. ``svg_quality_checker.py <project_dir> --roundtrip --json``
        3. ``svg_to_pptx.py <project_dir> --roundtrip -o <output_path>``

        导出总是产出文件；质量失败不阻断，但会通过 ``quality_passed=False``
        与 ``blocking_errors`` 返回。调用方（service）决定是否允许继续。

        导出后解析 stdout 的 receipt 行（``Round-trip export summary: ...``）
        与 ``validation/<stem>.report.json`` 里的 ``authoring_roundtrip`` 结构，
        做一致性校验：未改动的页必须全部在
        ``source_slide_passthrough.slides[]``。
        """
        project_dir = Path(project_dir)
        output_path = Path(output_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        authoring_dir = project_dir / _ROUNDTRIP_AUTHORING_DIR
        if not authoring_dir.is_dir():
            raise PptMasterEnvError(
                f"roundtrip 工作区缺失 authoring 目录：{authoring_dir}"
            )

        refresh_script = self.skill_root / "scripts" / "svg_authoring_view.py"
        if refresh_script.is_file():
            self._run_with_timeout(
                [
                    self.python_executable,
                    str(refresh_script),
                    str(authoring_dir),
                    "--refresh-summary",
                ],
                timeout_s=_ROUNDTRIP_TIMEOUT_S,
            )

        quality_script = self.skill_root / "scripts" / "svg_quality_checker.py"
        quality_report_path: Optional[Path] = None
        quality_report: dict = {}
        if quality_script.is_file():
            self._run_with_timeout(
                [
                    self.python_executable,
                    str(quality_script),
                    str(project_dir),
                    "--roundtrip",
                    "--json",
                ],
                timeout_s=_ROUNDTRIP_TIMEOUT_S,
            )
            candidate = project_dir / "validation" / "svg_quality_report.json"
            if candidate.is_file():
                quality_report_path = candidate
                quality_report = _load_json(candidate) or {}

        quality_outcome = (
            _interpret_quality(quality_report, quality_report_path)
            if quality_report_path is not None
            else QualityOutcome(
                passed=True,
                blocking_errors=[],
                warnings=[],
                summary={},
                report_path=None,
                raw={},
            )
        )

        checks = (
            quality_report.get("checks")
            if isinstance(quality_report.get("checks"), dict)
            else {}
        )
        quality_gate = (
            checks.get("quality_gate")
            if isinstance(checks.get("quality_gate"), str)
            else "not-provided"
        )

        converter = self.skill_root / "scripts" / "svg_to_pptx.py"
        argv = [
            self.python_executable,
            str(converter),
            str(project_dir),
            "--roundtrip",
            "-o",
            str(output_path),
        ]
        result = self._run_with_timeout(argv, timeout_s=_ROUNDTRIP_TIMEOUT_S)
        if result.returncode != 0 or not output_path.is_file():
            raise PptMasterRunError(
                "Roundtrip 导出失败。"
                f"退出码={result.returncode} "
                f"stdout={result.stdout.strip()} stderr={result.stderr.strip()}"
            )

        receipt = _parse_roundtrip_receipt(result.stdout)
        report_path = project_dir / "validation" / f"{output_path.stem}.report.json"
        postflight = _load_json(report_path) or {}

        postflight_checks = (
            postflight.get("checks")
            if isinstance(postflight.get("checks"), dict)
            else {}
        )
        if isinstance(postflight_checks.get("quality_gate"), str):
            quality_gate = postflight_checks["quality_gate"]
        quality_passed = (
            quality_gate in {"passed", "not-provided"}
            and quality_outcome.passed
        )

        verification = _verify_unchanged_pages(postflight)

        return RoundtripExportOutcome(
            output_path=output_path,
            receipt=receipt,
            quality_gate=quality_gate,
            quality_passed=quality_passed,
            blocking_errors=list(quality_outcome.blocking_errors),
            warnings=list(quality_outcome.warnings),
            unchanged_pages_verified=bool(verification.get("verified")),
            verification=verification,
            report_path=report_path if report_path.is_file() else None,
            stdout=result.stdout,
        )

    # ------------------------------------------------------------------ #
    # 模板安装
    # ------------------------------------------------------------------ #
    def apply_templates(self, project_dir: Path, roots: Sequence[Path]) -> None:
        """把模板库 workspace 安装进项目（转换前调用）。

        每个 root 是一个模板库条目目录（含 ``templates/design_spec.md``）。
        使用 ``--skip-validation``：内置模板随技能发布时已由上游校验，避免
        每次渲染重复跑一遍质量检查。失败抛 PptMasterRunError。
        """
        roots = [Path(root) for root in roots]
        if not roots:
            return
        project_dir = Path(project_dir)
        script = self.skill_root / "scripts" / "apply_template.py"
        if not script.is_file():
            raise PptMasterEnvError(f"技能目录缺少模板安装脚本：{script}")
        argv = [self.python_executable, str(script), str(project_dir)]
        for root in roots:
            argv.extend(["--root", str(root)])
        argv.append("--skip-validation")
        result = self._run(argv)
        if result.returncode != 0:
            raise PptMasterRunError(
                "模板安装失败。"
                f"退出码={result.returncode} "
                f"stdout={result.stdout.strip()} stderr={result.stderr.strip()}"
            )

    # ------------------------------------------------------------------ #
    # 内部
    # ------------------------------------------------------------------ #
    def _run(self, argv: Sequence[str]) -> subprocess.CompletedProcess:
        return self._run_with_timeout(argv, timeout_s=self.timeout_s)

    def _run_with_timeout(
        self, argv: Sequence[str], *, timeout_s: float
    ) -> subprocess.CompletedProcess:
        try:
            return subprocess.run(
                list(argv),
                cwd=str(self.skill_root),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_s,
                check=False,
            )
        except FileNotFoundError as exc:
            raise PptMasterEnvError(f"解释器不可用：{argv[0]}（{exc}）") from exc
        except subprocess.TimeoutExpired as exc:
            raise PptMasterRunError(
                f"ppt-master 调用超时（>{timeout_s}s）：{argv[1]}"
            ) from exc


def _motion_args(motion: Optional[MotionOptions]) -> list[str]:
    """把动效参数映射为 svg_to_pptx.py 的 argv 片段（None 时为空）。"""
    if motion is None:
        return []
    argv: list[str] = []
    if motion.transition is not None:
        argv.extend(["-t", motion.transition])
    if motion.transition_duration is not None:
        argv.extend(["--transition-duration", _format_seconds(motion.transition_duration)])
    if motion.auto_advance is not None:
        argv.extend(["--auto-advance", _format_seconds(motion.auto_advance)])
    if motion.animate_elements:
        argv.extend(["-a", "auto"])
    if motion.notes:
        argv.append("--with-notes")
    return argv


def _narration_args(
    audio_dir: Optional[Path], use_narration_timings: bool
) -> list[str]:
    """把旁白参数映射为 svg_to_pptx.py 的 argv 片段（无旁白时为空）。"""
    if audio_dir is None:
        return []
    argv: list[str] = ["--narration-audio-dir", str(audio_dir)]
    if use_narration_timings:
        argv.append("--use-narration-timings")
    return argv


def _format_seconds(value: float) -> str:
    return f"{value:g}"


def _load_json(path: Path) -> Optional[dict]:
    try:
        with path.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _interpret_quality(report: dict, report_path: Path) -> QualityOutcome:
    """把质量报告归一为 passed / blocking / warnings。

    pass/fail 以 ``categories.blocking.count`` 为准（非阻塞 warning 不影响通过），
    回退到 ``summary.errors``。
    """
    categories = report.get("categories") if isinstance(report.get("categories"), dict) else {}
    blocking = categories.get("blocking") if isinstance(categories.get("blocking"), dict) else {}
    blocking_issues = list(blocking.get("issues") or [])
    summary = report.get("summary") if isinstance(report.get("summary"), dict) else {}

    blocking_count = blocking.get("count")
    if not isinstance(blocking_count, int):
        blocking_count = summary.get("errors", 0) if isinstance(summary.get("errors"), int) else 0

    introduced = (
        categories.get("introduced") if isinstance(categories.get("introduced"), dict) else {}
    )
    inherited = categories.get("inherited") if isinstance(categories.get("inherited"), dict) else {}
    warnings = list(introduced.get("issues") or []) + list(inherited.get("issues") or [])

    return QualityOutcome(
        passed=blocking_count == 0,
        blocking_errors=blocking_issues,
        warnings=warnings,
        summary=summary,
        report_path=report_path,
        raw=report,
    )


def _extract_svg_text(
    svg_path: Path, *, max_chars: int = _TEXT_SUMMARY_MAX_CHARS
) -> str:
    """从 SVG 的 ``<text>`` 元素里抽出可见文字，截断到 ``max_chars``。

    上游 ``authoring_summary.json`` 只有计数没有正文，sage 用这个函数自
    行从 SVG 抽文字给前端当预览摘要。解析失败返回空字符串（不抛异常，
    摘要缺失不阻断导入）。
    """
    try:
        tree = ET.parse(svg_path)
    except (OSError, ET.ParseError):
        return ""
    root = tree.getroot()
    chunks: List[str] = []
    total = 0
    for text_el in root.iter(f"{_SVG_NS}text"):
        piece = "".join(text_el.itertext()).strip()
        if not piece:
            continue
        chunks.append(piece)
        total += len(piece)
        if total >= max_chars:
            break
    joined = " · ".join(chunks) if chunks else ""
    if len(joined) > max_chars:
        return joined[: max_chars - 1] + "…"
    return joined


def _build_roundtrip_roster(
    authoring_dir: Path, summary: dict
) -> List[Dict[str, object]]:
    """按 ``authoring_summary.json`` 的 ``documents[]`` 顺序构造页清单。

    每页字段：

    - ``index``：1-based 页序（与上游 ``source_slide`` 对齐）
    - ``file``：SVG 文件名（``slide_01.svg``）
    - ``svg_path``：绝对路径（service 层再转工作区相对路径）
    - ``text_summary``：前 ``_TEXT_SUMMARY_MAX_CHARS`` 个字符
    - ``viewBox`` / ``text_elements`` / ``text_characters`` / ``images``
      / ``semantic_tables`` / ``semantic_shapes``：直接来自上游 summary
    """
    documents = list(summary.get("documents") or [])
    roster: List[Dict[str, object]] = []
    for i, doc in enumerate(documents, start=1):
        if not isinstance(doc, dict):
            continue
        file_name = str(doc.get("file") or "")
        svg_path = authoring_dir / file_name if file_name else None
        text_summary = (
            _extract_svg_text(svg_path)
            if svg_path is not None and svg_path.is_file()
            else ""
        )
        roster.append(
            {
                "index": i,
                "file": file_name,
                "svg_path": str(svg_path) if svg_path is not None else "",
                "text_summary": text_summary,
                "viewBox": doc.get("viewBox"),
                "text_elements": int(doc.get("text_elements") or 0),
                "text_characters": int(doc.get("text_characters") or 0),
                "images": int(doc.get("images") or 0),
                "semantic_tables": int(doc.get("semantic_tables") or 0),
                "semantic_shapes": int(doc.get("semantic_shapes") or 0),
            }
        )
    return roster


def _parse_roundtrip_receipt(stdout: str) -> Dict[str, int]:
    """从 stdout 中提取 ``Round-trip export summary: ...`` 行的键值对。

    上游导出固定输出一行形如
    ``Round-trip export summary: output_pages=2 passthrough=1 ...``，
    只提取 ``_ROUNDTRIP_RECEIPT_KEYS`` 中声明的字段，缺失的填 0。
    """
    receipt: Dict[str, int] = {key: 0 for key in _ROUNDTRIP_RECEIPT_KEYS}
    for line in stdout.splitlines():
        marker = "Round-trip export summary:"
        idx = line.find(marker)
        if idx < 0:
            continue
        tail = line[idx + len(marker) :]
        for token in tail.split():
            if "=" not in token:
                continue
            key, _, raw = token.partition("=")
            if key in _ROUNDTRIP_RECEIPT_KEYS:
                try:
                    receipt[key] = int(raw)
                except ValueError:
                    receipt[key] = 0
        break
    return receipt


def _verify_unchanged_pages(report: dict) -> Dict[str, object]:
    """校验"未改动的页"一致性。

    规则：``source.authoring_roundtrip.documents[]`` 中
    ``document_unchanged=True`` 的每一条，其 ``source_slide`` 必须出现在
    ``source_slide_passthrough.slides[]`` 中。返回
    ``{unchanged_pages, passthrough_pages, missing_pages, verified}``。
    """
    source = report.get("source") if isinstance(report.get("source"), dict) else {}
    ar = (
        source.get("authoring_roundtrip")
        if isinstance(source.get("authoring_roundtrip"), dict)
        else {}
    )
    documents = list(ar.get("documents") or [])
    passthrough = (
        ar.get("source_slide_passthrough")
        if isinstance(ar.get("source_slide_passthrough"), dict)
        else {}
    )
    passthrough_slides = set(passthrough.get("slides") or [])

    unchanged_pages: List[int] = []
    missing_pages: List[int] = []
    for doc in documents:
        if not isinstance(doc, dict):
            continue
        if not doc.get("document_unchanged"):
            continue
        slide_idx = doc.get("source_slide")
        if not isinstance(slide_idx, int):
            continue
        unchanged_pages.append(slide_idx)
        if slide_idx not in passthrough_slides:
            missing_pages.append(slide_idx)

    return {
        "unchanged_pages": unchanged_pages,
        "passthrough_pages": sorted(passthrough_slides),
        "missing_pages": missing_pages,
        "verified": not missing_pages,
    }
