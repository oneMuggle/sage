"""P3.4 roundtrip 测试 —— PPTX → SVG → PPTX 工作流。

从 ``test_ppt_master_adapter.py`` 拆出，专注 roundtrip 导入/导出/辅助函数。
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Optional

import pytest

from backend.services.ppt_master_adapter import (
    PptMasterAdapter,
    PptMasterEnvError,
    PptMasterRunError,
)
from backend.services.ppt_master_roundtrip import (
    MAX_ROUNDTRIP_SLIDES,
    _build_roundtrip_roster,
    _extract_svg_text,
    _parse_roundtrip_receipt,
    _verify_unchanged_pages,
)

_PASS_REPORT = {
    "summary": {"total": 1, "passed": 1, "warnings": 1, "errors": 0},
    "categories": {
        "blocking": {"count": 0, "issues": []},
        "introduced": {"count": 1, "issues": [{"code": "W001", "message": "minor"}]},
        "inherited": {"count": 0, "issues": []},
    },
}


def _make_skill(
    tmp_path: Path,
    *,
    guard_exit: int = 0,
    report: Optional[dict] = _PASS_REPORT,
    converter_ok: bool = True,
    converter_delay: float = 0.0,
    apply_ok: bool = True,
) -> Path:
    """构造最小 ppt-master 技能目录，stub 脚本用当前解释器运行。"""
    root = tmp_path / "ppt-master"
    scripts = root / "scripts"
    scripts.mkdir(parents=True)
    header = "import sys\n"
    (scripts / "attribution_guard.py").write_text(
        f"{header}print('OK')\nsys.exit({guard_exit})\n", encoding="utf-8"
    )

    quality_body = "import json\n"
    if report is not None:
        quality_body += (
            f"print(json.dumps({report!r}))\n"
            "from pathlib import Path\n"
            "report_path = Path('validation/svg_quality_report.json')\n"
            "report_path.parent.mkdir(parents=True, exist_ok=True)\n"
            "report_path.write_text(json.dumps(" + repr(report) + "))\n"
        )
    (scripts / "svg_quality_checker.py").write_text(quality_body, encoding="utf-8")

    converter_body = (
        "import time\n"
        f"time.sleep({converter_delay})\n"
        "from pathlib import Path\n"
        "out_idx = sys.argv.index('-o')\n"
        "Path(sys.argv[out_idx + 1]).write_bytes(b'fake')\n"
        "print('OK')\n"
        f"sys.exit(0 if {converter_ok} else 1)\n"
    )
    (scripts / "svg_to_pptx.py").write_text(converter_body, encoding="utf-8")

    apply_body = (
        "from pathlib import Path\n"
        "out_idx = sys.argv.index('-o')\n"
        "Path(sys.argv[out_idx + 1]).write_bytes(b'fake')\n"
        "print('OK')\n"
        f"sys.exit(0 if {apply_ok} else 1)\n"
    )
    (scripts / "apply_ppt_edits.py").write_text(apply_body, encoding="utf-8")

    (scripts / "pptx_to_svg.py").write_text(
        "from pathlib import Path\nout = Path(sys.argv[sys.argv.index('-o') + 1])\n"
        "out.mkdir(parents=True, exist_ok=True)\nprint('OK')\n",
        encoding="utf-8",
    )
    (scripts / "source_to_markdown.py").write_text(
        "from pathlib import Path\nout = Path(sys.argv[2])\n"
        "out.mkdir(parents=True, exist_ok=True)\n"
        "(out / 'doc.md').write_text('# md\\n', encoding='utf-8')\n",
        encoding="utf-8",
    )
    (scripts / "source_extract.py").write_text(
        "from pathlib import Path\nout = Path(sys.argv[sys.argv.index('-o') + 1])\n"
        "out.mkdir(parents=True, exist_ok=True)\n"
        "(out / 'source.md').write_text('# source\\n', encoding='utf-8')\n",
        encoding="utf-8",
    )
    return root


def _adapter(root: Path, **kwargs) -> PptMasterAdapter:
    return PptMasterAdapter(skill_root=root, python_executable=sys.executable, **kwargs)


# --------------------------------------------------------------------------- #
# P3.4 roundtrip：辅助函数
# --------------------------------------------------------------------------- #
def test_extract_svg_text_returns_joined_text(tmp_path: Path):
    svg = tmp_path / "slide.svg"
    svg.write_text(
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">'
        "<text>Hello</text><text>World</text>"
        "</svg>",
        encoding="utf-8",
    )
    result = _extract_svg_text(svg)
    assert result == "Hello · World"


def test_extract_svg_text_truncates_at_max_chars(tmp_path: Path):
    svg = tmp_path / "slide.svg"
    long_text = "A" * 300
    svg.write_text(
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<svg xmlns="http://www.w3.org/2000/svg">'
        f"<text>{long_text}</text>"
        "</svg>",
        encoding="utf-8",
    )
    result = _extract_svg_text(svg, max_chars=50)
    assert len(result) == 50
    assert result.endswith("…")


def test_extract_svg_text_returns_empty_on_missing_file(tmp_path: Path):
    result = _extract_svg_text(tmp_path / "nonexistent.svg")
    assert result == ""


def test_extract_svg_text_returns_empty_on_malformed_xml(tmp_path: Path):
    svg = tmp_path / "bad.svg"
    svg.write_text("<not valid xml <<<<", encoding="utf-8")
    result = _extract_svg_text(svg)
    assert result == ""


def test_parse_roundtrip_receipt_extracts_known_keys():
    stdout = (
        "Some preamble line\n"
        "Round-trip export summary: output_pages=3 passthrough=2 "
        "cloned_passthrough=1 patched=0 rebuilt=1\n"
        "Some postamble\n"
    )
    receipt = _parse_roundtrip_receipt(stdout)
    assert receipt["output_pages"] == 3
    assert receipt["passthrough"] == 2
    assert receipt["cloned_passthrough"] == 1
    assert receipt["patched"] == 0
    assert receipt["rebuilt"] == 1


def test_parse_roundtrip_receipt_missing_keys_default_to_zero():
    stdout = "Round-trip export summary: output_pages=5\n"
    receipt = _parse_roundtrip_receipt(stdout)
    assert receipt["output_pages"] == 5
    assert receipt["passthrough"] == 0
    assert receipt["rebuilt"] == 0


def test_parse_roundtrip_receipt_no_marker_returns_all_zeros():
    receipt = _parse_roundtrip_receipt("no marker here\n")
    assert all(v == 0 for v in receipt.values())


def test_verify_unchanged_pages_all_passthrough():
    report = {
        "source": {
            "authoring_roundtrip": {
                "documents": [
                    {"source_slide": 1, "document_unchanged": True},
                    {"source_slide": 2, "document_unchanged": True},
                    {"source_slide": 3, "document_unchanged": False},
                ],
                "source_slide_passthrough": {"slides": [1, 2]},
            }
        }
    }
    result = _verify_unchanged_pages(report)
    assert result["unchanged_pages"] == [1, 2]
    assert result["missing_pages"] == []
    assert result["verified"] is True


def test_verify_unchanged_pages_missing_passthrough():
    report = {
        "source": {
            "authoring_roundtrip": {
                "documents": [
                    {"source_slide": 1, "document_unchanged": True},
                    {"source_slide": 2, "document_unchanged": True},
                ],
                "source_slide_passthrough": {"slides": [1]},
            }
        }
    }
    result = _verify_unchanged_pages(report)
    assert result["unchanged_pages"] == [1, 2]
    assert result["missing_pages"] == [2]
    assert result["verified"] is False


def test_verify_unchanged_pages_empty_report():
    result = _verify_unchanged_pages({})
    assert result["unchanged_pages"] == []
    assert result["missing_pages"] == []
    assert result["verified"] is True


def test_build_roundtrip_roster_orders_by_index(tmp_path: Path):
    authoring_dir = tmp_path / "authoring-svg-flat"
    authoring_dir.mkdir()
    (authoring_dir / "slide_01.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg"><text>First</text></svg>',
        encoding="utf-8",
    )
    (authoring_dir / "slide_02.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg"><text>Second</text></svg>',
        encoding="utf-8",
    )
    summary = {
        "documents": [
            {"file": "slide_01.svg", "viewBox": "0 0 1280 720", "text_elements": 3, "images": 1},
            {"file": "slide_02.svg", "viewBox": "0 0 1280 720", "text_elements": 5, "images": 0},
        ]
    }
    roster = _build_roundtrip_roster(authoring_dir, summary)
    assert len(roster) == 2
    assert roster[0]["index"] == 1
    assert roster[0]["file"] == "slide_01.svg"
    assert roster[0]["text_summary"] == "First"
    assert roster[0]["text_elements"] == 3
    assert roster[0]["images"] == 1
    assert roster[1]["index"] == 2
    assert roster[1]["text_summary"] == "Second"


def test_build_roundtrip_roster_skips_non_dict_entries(tmp_path: Path):
    authoring_dir = tmp_path / "authoring-svg-flat"
    authoring_dir.mkdir()
    summary = {"documents": [None, {"file": "slide_01.svg"}, "not-a-dict"]}
    roster = _build_roundtrip_roster(authoring_dir, summary)
    assert len(roster) == 1
    # enumerate 计数包含被跳过的非 dict 项，所以 index=2
    assert roster[0]["index"] == 2


# --------------------------------------------------------------------------- #
# P3.4 roundtrip：adapter 方法（子进程 stub）
# --------------------------------------------------------------------------- #
def _make_roundtrip_skill(
    tmp_path: Path,
    *,
    slide_count: int = 2,
    import_exit: int = 0,
    export_exit: int = 0,
    quality_gate: str = "passed",
) -> Path:
    """构造含 roundtrip 脚本的假技能目录。"""
    root = _make_skill(tmp_path)
    scripts = root / "scripts"

    # pptx_to_svg.py stub：创建 authoring-svg-flat/ + sources/ + analysis/
    pptx_to_svg_lines = [
        "import json, sys",
        "from pathlib import Path",
        "args = sys.argv[1:]",
        "out_idx = args.index('-o')",
        "output_dir = Path(args[out_idx + 1])",
        "output_dir.mkdir(parents=True, exist_ok=True)",
        f"if {import_exit} != 0: sys.exit({import_exit})",
        "authoring = output_dir / 'authoring-svg-flat'",
        "authoring.mkdir(parents=True, exist_ok=True)",
    ]
    docs = []
    for i in range(1, slide_count + 1):
        fname = f"slide_{i:02d}.svg"
        svg_content = (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1280 720">'
            f"<text>Page {i} title</text></svg>"
        )
        pptx_to_svg_lines.append(
            f"(authoring / {fname!r}).write_text({svg_content!r}, encoding='utf-8')"
        )
        docs.append(
            {
                "file": fname,
                "viewBox": "0 0 1280 720",
                "text_elements": 1,
                "text_characters": 12,
                "images": 0,
                "semantic_tables": 0,
                "semantic_shapes": 0,
            }
        )
    summary = {"documents": docs, "schema": "ppt-master.svg-authoring-summary.v1"}
    pptx_to_svg_lines.append(
        f"(authoring / 'authoring_summary.json').write_text("
        f"json.dumps({summary!r}), encoding='utf-8')"
    )
    pptx_to_svg_lines.extend(
        [
            "sources = output_dir / 'sources'",
            "sources.mkdir(parents=True, exist_ok=True)",
            "(sources / 'source.pptx').write_bytes(b'PK\\x03\\x04fake')",
            "analysis = output_dir / 'analysis'",
            "analysis.mkdir(parents=True, exist_ok=True)",
            "manifest = {'schema': 'ppt-master.roundtrip-workspace.v1'}",
            "(analysis / 'roundtrip_manifest.json').write_text("
            "json.dumps(manifest), encoding='utf-8')",
        ]
    )
    (scripts / "pptx_to_svg.py").write_text(
        "\n".join(pptx_to_svg_lines) + "\n", encoding="utf-8"
    )

    # svg_authoring_view.py stub：best-effort，什么都不做
    (scripts / "svg_authoring_view.py").write_text(
        "import sys\nsys.exit(0)\n", encoding="utf-8"
    )

    # 覆盖 svg_quality_checker.py：roundtrip 模式写一份报告
    validation_dir_stub = (
        "import json, sys\n"
        "from pathlib import Path\n"
        "proj = Path(sys.argv[1])\n"
        "vdir = proj / 'validation'\n"
        "vdir.mkdir(parents=True, exist_ok=True)\n"
    )
    quality_report = {
        "summary": {"total": slide_count, "passed": slide_count, "warnings": 0, "errors": 0},
        "categories": {
            "blocking": {"count": 0, "issues": []},
            "introduced": {"count": 0, "issues": []},
            "inherited": {"count": 0, "issues": []},
        },
        "checks": {"quality_gate": quality_gate},
    }
    validation_dir_stub += (
        f"(vdir / 'svg_quality_report.json').write_text("
        f"json.dumps({quality_report!r}), encoding='utf-8')\n"
    )
    (scripts / "svg_quality_checker.py").write_text(validation_dir_stub, encoding="utf-8")

    # 覆盖 svg_to_pptx.py：roundtrip 模式输出假 PPTX + receipt + postflight
    converter = (
        "import json, sys\n"
        "from pathlib import Path\n"
        "args = sys.argv[1:]\n"
        f"if {export_exit} != 0: sys.exit({export_exit})\n"
        "out_idx = args.index('-o')\n"
        "out_path = Path(args[out_idx + 1])\n"
        "out_path.parent.mkdir(parents=True, exist_ok=True)\n"
        "out_path.write_bytes(b'PK\\x03\\x04fake')\n"
        f"receipt = 'Round-trip export summary: output_pages={slide_count} "
        f"passthrough={slide_count} cloned_passthrough={slide_count} patched=0 rebuilt=0\\n'\n"
        "sys.stdout.write(receipt)\n"
        "proj = Path(args[0])\n"
        "vdir = proj / 'validation'\n"
        "vdir.mkdir(parents=True, exist_ok=True)\n"
    )
    postflight = {
        "schema": "ppt-master.pptx-postflight-report.v1",
        "checks": {"quality_gate": quality_gate},
        "source": {
            "authoring_roundtrip": {
                "documents": [
                    {"source_slide": i + 1, "document_unchanged": True}
                    for i in range(slide_count)
                ],
                "source_slide_passthrough": {
                    "slides": list(range(1, slide_count + 1))
                },
            }
        },
    }
    converter += (
        "stem = out_path.stem\n"
        f"(vdir / (stem + '.report.json')).write_text("
        f"json.dumps({postflight!r}), encoding='utf-8')\n"
    )
    (scripts / "svg_to_pptx.py").write_text(converter, encoding="utf-8")

    return root


def test_import_pptx_for_roundtrip_success(tmp_path: Path):
    adapter = _adapter(_make_roundtrip_skill(tmp_path, slide_count=2))
    pptx = tmp_path / "deck.pptx"
    pptx.write_bytes(b"PK\x03\x04fake")
    output_dir = tmp_path / "ws" / "_roundtrip" / "deck"

    outcome = adapter.import_pptx_for_roundtrip(pptx, output_dir)

    assert outcome.slide_count == 2
    assert outcome.project_dir == output_dir
    assert len(outcome.slides) == 2
    assert outcome.slides[0]["index"] == 1
    assert outcome.slides[0]["file"] == "slide_01.svg"
    assert outcome.slides[0]["text_summary"] == "Page 1 title"
    assert outcome.sources_path is not None
    assert outcome.sources_path.is_file()
    assert outcome.authoring_summary.get("schema") == "ppt-master.svg-authoring-summary.v1"


def test_import_pptx_for_roundtrip_pptx_missing(tmp_path: Path):
    adapter = _adapter(_make_roundtrip_skill(tmp_path))
    with pytest.raises(PptMasterEnvError, match="PPTX 不存在"):
        adapter.import_pptx_for_roundtrip(tmp_path / "missing.pptx", tmp_path / "ws")


def test_import_pptx_for_roundtrip_missing_script(tmp_path: Path):
    root = _make_roundtrip_skill(tmp_path)
    (root / "scripts" / "pptx_to_svg.py").unlink()
    pptx = tmp_path / "deck.pptx"
    pptx.write_bytes(b"PK\x03\x04fake")
    adapter = _adapter(root)
    with pytest.raises(PptMasterEnvError, match="缺少 roundtrip 入口脚本"):
        adapter.import_pptx_for_roundtrip(pptx, tmp_path / "ws")


def test_import_pptx_for_roundtrip_script_failure(tmp_path: Path):
    adapter = _adapter(_make_roundtrip_skill(tmp_path, import_exit=2))
    pptx = tmp_path / "deck.pptx"
    pptx.write_bytes(b"PK\x03\x04fake")
    with pytest.raises(PptMasterRunError, match="roundtrip 导入失败"):
        adapter.import_pptx_for_roundtrip(pptx, tmp_path / "ws")


def test_import_pptx_for_roundtrip_page_limit(tmp_path: Path):
    """超过 MAX_ROUNDTRIP_SLIDES 时抛 PptMasterRunError。"""
    adapter = _adapter(_make_roundtrip_skill(tmp_path, slide_count=MAX_ROUNDTRIP_SLIDES + 1))
    pptx = tmp_path / "big.pptx"
    pptx.write_bytes(b"PK\x03\x04fake")
    with pytest.raises(PptMasterRunError, match="超过上限"):
        adapter.import_pptx_for_roundtrip(pptx, tmp_path / "ws")


def test_export_roundtrip_success(tmp_path: Path):
    adapter = _adapter(_make_roundtrip_skill(tmp_path, slide_count=2))
    # 先 import（构造工作区）
    pptx = tmp_path / "deck.pptx"
    pptx.write_bytes(b"PK\x03\x04fake")
    project_dir = tmp_path / "ws" / "_roundtrip" / "deck"
    adapter.import_pptx_for_roundtrip(pptx, project_dir)

    output_path = tmp_path / "out" / "deck_edited.pptx"
    outcome = adapter.export_roundtrip(project_dir, output_path)

    assert output_path.is_file()
    assert outcome.output_path == output_path
    assert outcome.receipt["output_pages"] == 2
    assert outcome.receipt["passthrough"] == 2
    assert outcome.receipt["rebuilt"] == 0
    assert outcome.unchanged_pages_verified is True


def test_export_roundtrip_missing_authoring_dir(tmp_path: Path):
    adapter = _adapter(_make_roundtrip_skill(tmp_path))
    empty_project = tmp_path / "empty"
    empty_project.mkdir()
    with pytest.raises(PptMasterEnvError, match="缺失 authoring 目录"):
        adapter.export_roundtrip(empty_project, tmp_path / "out.pptx")


def test_export_roundtrip_export_failure(tmp_path: Path):
    adapter = _adapter(_make_roundtrip_skill(tmp_path, export_exit=3))
    pptx = tmp_path / "deck.pptx"
    pptx.write_bytes(b"PK\x03\x04fake")
    project_dir = tmp_path / "ws" / "_roundtrip" / "deck"
    adapter.import_pptx_for_roundtrip(pptx, project_dir)
    with pytest.raises(PptMasterRunError, match="Roundtrip 导出失败"):
        adapter.export_roundtrip(project_dir, tmp_path / "out.pptx")


def test_export_roundtrip_quality_failed(tmp_path: Path):
    adapter = _adapter(_make_roundtrip_skill(tmp_path, quality_gate="failed"))
    pptx = tmp_path / "deck.pptx"
    pptx.write_bytes(b"PK\x03\x04fake")
    project_dir = tmp_path / "ws" / "_roundtrip" / "deck"
    adapter.import_pptx_for_roundtrip(pptx, project_dir)
    output_path = tmp_path / "out" / "deck.pptx"
    outcome = adapter.export_roundtrip(project_dir, output_path)
    # 导出仍然成功（文件存在），但 quality_passed 为 False
    assert output_path.is_file()
    assert outcome.quality_gate == "failed"
    assert outcome.quality_passed is False
