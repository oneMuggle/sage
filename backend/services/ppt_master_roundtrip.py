"""ppt-master roundtrip：PPTX → 可编辑 SVG → PPTX。

从 ``ppt_master_adapter`` 拆出，专注 P3.4 roundtrip 工作流：

- 导入：``pptx_to_svg.py <pptx> -o <ws> --inheritance-mode both --roundtrip``
- 刷新：``svg_authoring_view.py <ws>/authoring-svg-flat --refresh-summary``
- 质量：``svg_quality_checker.py <ws> --roundtrip --json``
- 导出：``svg_to_pptx.py <ws> --roundtrip -o <out.pptx>``

导出后解析 stdout 回执（``Round-trip export summary: ...``）与 postflight
报告，做一致性校验：未改动的页必须全部在 ``source_slide_passthrough.slides[]``。
"""

from __future__ import annotations

import xml.etree.ElementTree as ET  # noqa: N817
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

from backend.services.ppt_master_adapter import (
    PptMasterEnvError,
    PptMasterRunError,
    QualityOutcome,
    _interpret_quality,
    _load_json,
)

__all__ = [
    "RoundtripImportOutcome",
    "RoundtripExportOutcome",
    "MAX_ROUNDTRIP_SLIDES",
    "roundtrip_import",
    "roundtrip_export",
]

# --------------------------------------------------------------------------- #
# 常量
# --------------------------------------------------------------------------- #

#: Layer A / P3.4：roundtrip 页数硬限，避免超大文件拖垮桌面端。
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

_ROUNDTRIP_TIMEOUT_S = 600.0

_SVG_NS = "{http://www.w3.org/2000/svg}"
_TEXT_SUMMARY_MAX_CHARS = 200


# --------------------------------------------------------------------------- #
# 数据类
# --------------------------------------------------------------------------- #


@dataclass
class RoundtripImportOutcome:
    """PPTX → roundtrip 工作区导入的结果。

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
    """Roundtrip 工作区 → PPTX 导出的结果。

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


# --------------------------------------------------------------------------- #
# 辅助函数
# --------------------------------------------------------------------------- #


def _extract_svg_text(
    svg_path: Path, *, max_chars: int = _TEXT_SUMMARY_MAX_CHARS
) -> str:
    """从 SVG 的 ``<text>`` 元素里抽出可见文字，截断到 ``max_chars``。

    多个 ``<text>`` 用 ``" · "`` 拼接（与 ppt-master 的摘要格式一致）。
    文件不存在或 XML 解析失败返回空串。
    """
    if not svg_path.is_file():
        return ""
    try:
        tree = ET.parse(str(svg_path))
    except ET.ParseError:
        return ""
    root = tree.getroot()
<<<<<<< HEAD
    texts: List[str] = []
=======
    texts: list[str] = []
>>>>>>> origin/main
    for elem in root.iter(f"{_SVG_NS}text"):
        t = (elem.text or "").strip()
        if t:
            texts.append(t)
    joined = " · ".join(texts)
    if len(joined) <= max_chars:
        return joined
    return joined[: max_chars - 1] + "…"


def _build_roundtrip_roster(
    authoring_dir: Path, summary: dict
) -> List[Dict[str, object]]:
    """按 ``summary.documents[]`` 顺序构造页清单。

    每项包含：

    - ``index``（1-based）
    - ``file``（SVG 文件名）
    - ``svg_path`` / ``svg_abs_path``（相对/绝对路径）
    - ``text_summary``（从 SVG ``<text>`` 抽取）
    - 结构计数：``text_elements`` / ``images`` / ``semantic_tables`` /
      ``semantic_shapes``
    """
    documents = list(summary.get("documents") or [])
    roster: List[Dict[str, object]] = []
    for idx, doc in enumerate(documents, start=1):
        if not isinstance(doc, dict):
            continue
        fname = doc.get("file") or f"slide_{idx:02d}.svg"
        svg_path = authoring_dir / fname
        text_summary = _extract_svg_text(svg_path)
        roster.append(
            {
                "index": idx,
                "file": fname,
                "svg_path": str(svg_path),
                "svg_abs_path": str(svg_path.resolve()),
                "text_summary": text_summary,
                "text_elements": doc.get("text_elements", 0),
                "images": doc.get("images", 0),
                "semantic_tables": doc.get("semantic_tables", 0),
                "semantic_shapes": doc.get("semantic_shapes", 0),
            }
        )
    return roster


def _parse_roundtrip_receipt(stdout: str) -> Dict[str, int]:
    """从 ppt-master 导出 stdout 里解析回执。

    回执格式：``Round-trip export summary: output_pages=3 passthrough=2 ...``。
    没找到标记行返回全 0。
    """
    receipt: Dict[str, int] = {k: 0 for k in _ROUNDTRIP_RECEIPT_KEYS}
    for line in stdout.splitlines():
        if "Round-trip export summary:" not in line:
            continue
        _, _, payload = line.partition("Round-trip export summary:")
        for token in payload.split():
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


# --------------------------------------------------------------------------- #
# 入口函数
# --------------------------------------------------------------------------- #


def roundtrip_import(
    *,
    pptx_path: Path,
    output_dir: Path,
    skill_root: Path,
    python_executable: str,
    run_fn,
) -> RoundtripImportOutcome:
    """PPTX → roundtrip 工作区：SVG + 结构 + 页清单。

    ``run_fn(argv, timeout_s=...)`` 由 adapter 注入（绑定到
    ``adapter._run_with_timeout``），避免本模块直接持有 adapter 实例。
    """
    pptx_path = Path(pptx_path)
    output_dir = Path(output_dir)
    if not pptx_path.is_file():
        raise PptMasterEnvError(f"PPTX 不存在：{pptx_path}")
    output_dir.mkdir(parents=True, exist_ok=True)

    script = skill_root / "scripts" / "pptx_to_svg.py"
    if not script.is_file():
        raise PptMasterEnvError(f"技能目录缺少 roundtrip 入口脚本：{script}")

    argv = [
        python_executable,
        str(script),
        str(pptx_path),
        "-o",
        str(output_dir),
        "--inheritance-mode",
        "both",
        "--roundtrip",
    ]
    result = run_fn(argv, timeout_s=_ROUNDTRIP_TIMEOUT_S)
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


def roundtrip_export(
    *,
    project_dir: Path,
    output_path: Path,
    skill_root: Path,
    python_executable: str,
    run_fn,
) -> RoundtripExportOutcome:
    """Roundtrip 工作区 → PPTX：先刷新摘要 + 质量检查 + 导出。

    调用顺序（与上游 ``workflows/edit-native-pptx.md`` 一致）：

    1. ``svg_authoring_view.py <authoring-svg-flat> --refresh-summary``
       （best-effort；脚本缺失或失败不阻断）
    2. ``svg_quality_checker.py <project_dir> --roundtrip --json``
    3. ``svg_to_pptx.py <project_dir> --roundtrip -o <output_path>``

    导出总是产出文件；质量失败不阻断，但会通过 ``quality_passed=False``
    与 ``blocking_errors`` 返回。调用方（service）决定是否允许继续。
    """
    project_dir = Path(project_dir)
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    authoring_dir = project_dir / _ROUNDTRIP_AUTHORING_DIR
    if not authoring_dir.is_dir():
        raise PptMasterEnvError(
            f"roundtrip 工作区缺失 authoring 目录：{authoring_dir}"
        )

    refresh_script = skill_root / "scripts" / "svg_authoring_view.py"
    if refresh_script.is_file():
        run_fn(
            [
                python_executable,
                str(refresh_script),
                str(authoring_dir),
                "--refresh-summary",
            ],
            timeout_s=_ROUNDTRIP_TIMEOUT_S,
        )

    quality_script = skill_root / "scripts" / "svg_quality_checker.py"
    quality_report_path: Optional[Path] = None
    quality_report: dict = {}
    if quality_script.is_file():
        run_fn(
            [
                python_executable,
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

    converter = skill_root / "scripts" / "svg_to_pptx.py"
    argv = [
        python_executable,
        str(converter),
        str(project_dir),
        "--roundtrip",
        "-o",
        str(output_path),
    ]
    result = run_fn(argv, timeout_s=_ROUNDTRIP_TIMEOUT_S)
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
