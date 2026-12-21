# ruff: noqa: UP006, UP007, UP035, UP045
"""演示文稿实测 QA（P2-4 ②，对标 paper2poster measured-fill 五档）。

python-pptx 读回生成好的 ``.pptx``：对每个带文本框的 shape，按
「字号 × 文本框宽度估算换行行数 → 估算内容高度 / 文本框高度 = fullRatio」
分五档（与 Reel/paper2poster 同阈值）：

| 档      | fullRatio   | 含义                         |
|---------|-------------|------------------------------|
| OVERFLOW| > 1.10      | 内容明显冲出文本框           |
| SPILLAGE| 1.00–1.10   | 轻微超出                     |
| FULL    | 0.90–1.00   | 恰好填满（理想）             |
| SPARSE  | 0.70–0.90   | 明显欠满                     |
| EMPTY   | < 0.70      | 大片留白                     |

估算为确定性近似（CJK 1 em / ASCII 0.55 em；行高 1.2×字号；占位符字号
继承不可读 → 标题 32pt、正文 18pt 缺省），advisory 用途，不替代渲染实测。

typing 一律 Py3.8 原生形态（``Dict`` / ``List`` / ``Optional`` / ``Tuple``）。
"""
from __future__ import annotations

import io
import math
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

BAND_OVERFLOW = "OVERFLOW"
BAND_SPILLAGE = "SPILLAGE"
BAND_FULL = "FULL"
BAND_SPARSE = "SPARSE"
BAND_EMPTY = "EMPTY"
ALL_BANDS: Tuple[str, ...] = (
    BAND_OVERFLOW,
    BAND_SPILLAGE,
    BAND_FULL,
    BAND_SPARSE,
    BAND_EMPTY,
)

OVERFLOW_THRESHOLD = 1.10
SPILLAGE_THRESHOLD = 1.00
FULL_THRESHOLD = 0.90
SPARSE_THRESHOLD = 0.70

EMU_PER_PT = 12700.0
#: 文本框默认左右内边距合计（0.1in × 2 = 14.4pt）
_DEFAULT_HORIZONTAL_INSET_PT = 14.4
TITLE_DEFAULT_FONT_PT = 32.0
BODY_DEFAULT_FONT_PT = 18.0
LINE_HEIGHT_FACTOR = 1.2
PARAGRAPH_GAP_PT = 4.0

_CJK_RE = re.compile(r"[一-鿿]")


def classify_fill_ratio(ratio: Any) -> str:
    """fullRatio → 五档；非法输入按 EMPTY 处理。"""
    try:
        value = float(ratio)
    except (TypeError, ValueError):
        return BAND_EMPTY
    if value > OVERFLOW_THRESHOLD:
        return BAND_OVERFLOW
    if value > SPILLAGE_THRESHOLD:
        return BAND_SPILLAGE
    if value >= FULL_THRESHOLD:
        return BAND_FULL
    if value >= SPARSE_THRESHOLD:
        return BAND_SPARSE
    return BAND_EMPTY


def _char_units(text: str) -> float:
    """显示宽度估算（em）：CJK 1.0、ASCII 0.55。"""
    units = 0.0
    for char in text or "":
        units += 1.0 if _CJK_RE.match(char) else 0.55
    return units


def estimate_paragraph_block(
    paragraphs: Sequence[Tuple[str, Optional[float]]],
    box_width_pt: float,
    default_font_pt: float = BODY_DEFAULT_FONT_PT,
) -> Tuple[float, float]:
    """估算段落块高度（pt）与最大字号；paragraphs=[(text, font_pt|None)]。"""
    total = 0.0
    max_font = default_font_pt
    for text, font_pt in paragraphs:
        font = float(font_pt or default_font_pt)
        max_font = max(max_font, font)
        line_height = font * LINE_HEIGHT_FACTOR
        units = _char_units(text)
        if units <= 0:
            total += line_height
            continue
        capacity = max(box_width_pt / font, 1.0)  # 每行可容纳 em 数
        lines = max(1, int(math.ceil(units / capacity)))
        total += lines * line_height + PARAGRAPH_GAP_PT
    return total, max_font


def evaluate_text_frame(
    paragraphs: Sequence[Tuple[str, Optional[float]]],
    box_width_pt: float,
    box_height_pt: float,
    default_font_pt: float = BODY_DEFAULT_FONT_PT,
) -> Dict[str, Any]:
    """估算单个文本框的 fullRatio 与档位。"""
    est_height, max_font = estimate_paragraph_block(
        paragraphs, box_width_pt, default_font_pt
    )
    ratio = est_height / box_height_pt if box_height_pt > 0 else 0.0
    return {
        "estimated_height_pt": round(est_height, 1),
        "box_height_pt": round(box_height_pt, 1),
        "full_ratio": round(ratio, 3),
        "band": classify_fill_ratio(ratio),
        "font_pt": round(max_font, 1),
    }


def _paragraph_font_pt(paragraph: Any, runs: Sequence[Any]) -> Optional[float]:
    """段落字号：取 runs 最大显式字号 → paragraph.font → None（继承）。"""
    sizes: List[float] = []
    for run in runs:
        size = getattr(getattr(run, "font", None), "size", None)
        if size is not None:
            sizes.append(float(size.pt))
    if sizes:
        return max(sizes)
    para_size = getattr(getattr(paragraph, "font", None), "size", None)
    if para_size is not None:
        return float(para_size.pt)
    return None


def _is_title_shape(shape: Any, slide: Any) -> bool:
    try:
        title = slide.shapes.title
        if title is not None and shape.shape_id == title.shape_id:
            return True
    except Exception:  # noqa: BLE001 — 无标题占位符的版式
        pass
    try:
        return shape.placeholder_format.idx == 0
    except Exception:  # noqa: BLE001 — 普通文本框没有 placeholder_format
        return False


def inspect_pptx_bytes(data: bytes) -> Dict[str, Any]:
    """读回 .pptx 字节流，对每个文本 shape 估算 fullRatio 分档。"""
    try:
        from backend.core.lazy import load_attr

        Presentation = load_attr("pptx", "Presentation", globals())
        prs = Presentation(io.BytesIO(data))
    except Exception as exc:  # noqa: BLE001 — 不可读/依赖缺失 → 显式失败
        return {"ok": False, "error": f"pptx_unreadable: {exc}", "shapes": []}

    shapes_out: List[Dict[str, Any]] = []
    band_counts = {band: 0 for band in ALL_BANDS}
    overflow: List[Dict[str, Any]] = []
    for slide_index, slide in enumerate(prs.slides, start=1):
        for shape in slide.shapes:
            if not getattr(shape, "has_text_frame", False):
                continue
            text_frame = shape.text_frame
            text = (getattr(text_frame, "text", "") or "").strip()
            if not text:
                continue
            width_pt = (
                float(shape.width) / EMU_PER_PT if shape.width else 0.0
            )
            height_pt = (
                float(shape.height) / EMU_PER_PT if shape.height else 0.0
            )
            usable_width = max(
                width_pt - _DEFAULT_HORIZONTAL_INSET_PT, 1.0
            )
            default_font = (
                TITLE_DEFAULT_FONT_PT
                if _is_title_shape(shape, slide)
                else BODY_DEFAULT_FONT_PT
            )
            paragraphs: List[Tuple[str, Optional[float]]] = []
            for paragraph in text_frame.paragraphs:
                runs = list(getattr(paragraph, "runs", []) or [])
                para_text = "".join(
                    getattr(run, "text", "") for run in runs
                ) or (getattr(paragraph, "text", "") or "")
                paragraphs.append(
                    (para_text, _paragraph_font_pt(paragraph, runs))
                )
            evaluated = evaluate_text_frame(
                paragraphs, usable_width, height_pt, default_font
            )
            entry = {
                "slide": slide_index,
                "name": str(getattr(shape, "name", "") or ""),
                "text_chars": len(text),
                **evaluated,
            }
            shapes_out.append(entry)
            band_counts[evaluated["band"]] = (
                band_counts.get(evaluated["band"], 0) + 1
            )
            if evaluated["band"] in (BAND_OVERFLOW, BAND_SPILLAGE):
                overflow.append(
                    {
                        "slide": slide_index,
                        "name": entry["name"],
                        "band": evaluated["band"],
                        "full_ratio": evaluated["full_ratio"],
                    }
                )
    return {
        "ok": not overflow,
        "shape_count": len(shapes_out),
        "bands": band_counts,
        "overflow": overflow,
        "shapes": shapes_out,
    }


__all__ = [
    "ALL_BANDS",
    "BAND_EMPTY",
    "BAND_FULL",
    "BAND_OVERFLOW",
    "BAND_SPARSE",
    "BAND_SPILLAGE",
    "BODY_DEFAULT_FONT_PT",
    "TITLE_DEFAULT_FONT_PT",
    "classify_fill_ratio",
    "estimate_paragraph_block",
    "evaluate_text_frame",
    "inspect_pptx_bytes",
]
