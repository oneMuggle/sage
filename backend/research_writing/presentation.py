"""定稿演示文稿：从已汇编稿件抽取演示大纲（LLM 严格 JSON）并确定性构建 PPTX。

- 幻灯片大纲由 LLM 生成（严格 JSON：``title`` + ``slides[{title, bullets[], notes}]``），
  只依据稿件内容、不得编造数据；两种 kind：
  - ``talk``（汇报 PPT）：3–20 页——标题页 / 背景与问题 / 研究缺口 / 方法 / 主要结果 /
    讨论 / 局限 / 结论（按稿件实际内容取舍，目标 6–12 页）；
  - ``poster``（海报 PPT）：单页——标题 + 4–6 条分区要点（背景 / 方法 / 主要结果 / 结论）。
- 大纲解析后确定性构建 ``.pptx``：复用 ``backend.office.ppt.generate_ppt`` 的
  ``PptSlideSpec`` / ``PptLayoutName``（talk 首页 ``title``、其余 ``title_content``；
  poster 单页 ``title_content``；要点 / 备注按约束截断）。
- 设计边界：不做 SVG / AI 绘图（ppt-master 的确定性 SVG→PPTX 链路保持不变）；本模块只负责
  文本型演示大纲 + 原生可编辑 PPTX 文本 / 备注。

typing 一律 Py3.8 原生形态（``Dict`` / ``List`` / ``Optional`` / ``Tuple``）。
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Tuple

PPTX_MIME = (
    "application/vnd.openxmlformats-officedocument.presentationml.presentation"
)

PRESENTATION_KINDS: Tuple[str, ...] = ("talk", "poster")

MIN_TALK_SLIDES = 3
MAX_TALK_SLIDES = 20
POSTER_SLIDES = 1
MAX_OUTLINE_TITLE_CHARS = 200
MAX_SLIDE_TITLE_CHARS = 200
MAX_BULLETS = 8
MAX_BULLET_CHARS = 200
MAX_NOTES_CHARS = 1500

_FENCE_PREFIX_RE = re.compile(r"^```\s*(?:json)?\s*", re.IGNORECASE)
_FENCE_SUFFIX_RE = re.compile(r"\s*```\s*$")
_FILENAME_BAD_RE = re.compile(r'[\\/:*?"<>|\x00-\x1f\x7f]+')


class PresentationParseError(ValueError):
    """演示大纲输出不合法（严格 JSON 协议）。"""


_TALK_SYSTEM = (
    "你是一位资深学术报告设计者。根据给定的论文稿件，为学术会议/组会汇报设计演示文稿大纲。\n"
    "硬约束：\n"
    "1. 只依据稿件内容，不得编造稿件中没有的数据、结论或引用\n"
    "2. 目标 6–12 页（至少 3 页）：通常包含 标题页、背景与问题、研究缺口、方法、"
    "主要结果、讨论、局限、结论（按稿件实际内容取舍）\n"
    "3. 标题页的 bullets 写副标题/作者/单位等作品信息（可 1–2 条）；每页 bullets 不超过 6 条，"
    "每条一句话、尽量 ≤60 字\n"
    "4. 每页 notes 写 1–3 句演讲者备注（口语化提示，不要重复 bullets 原文）\n"
    "5. 严格 JSON（不要 markdown 代码块，不要额外解释）：\n"
    '{"title": "<演示总标题>", "slides": [{"title": "<页标题>", '
    '"bullets": ["<要点>", "..."], "notes": "<演讲者备注>"}]}\n'
)

_POSTER_SYSTEM = (
    "你是一位资深学术海报设计者。根据给定的论文稿件，为学术海报设计单页大纲。\n"
    "硬约束：\n"
    "1. 只依据稿件内容，不得编造稿件中没有的数据、结论或引用\n"
    "2. slides 恰好 1 页；该页 bullets 用 4–6 条分区要点概括：研究问题、方法、"
    "主要结果（含关键数字，若稿件给出）、结论与意义，每条以分区名开头（如「方法：…」）\n"
    "3. notes 可留空字符串\n"
    "4. 严格 JSON（不要 markdown 代码块，不要额外解释）：\n"
    '{"title": "<海报总标题>", "slides": [{"title": "<海报标题>", '
    '"bullets": ["研究问题：…", "方法：…", "结果：…", "结论：…"], "notes": ""}]}\n'
)


def normalize_presentation_kind(raw: Any) -> str:
    """校验并规范化 kind（talk / poster）。"""
    kind = str(raw or "").strip().lower()
    if kind not in PRESENTATION_KINDS:
        raise ValueError(
            "不支持的 kind: {!r}（支持: {}）".format(
                raw, "/".join(PRESENTATION_KINDS)
            )
        )
    return kind


def build_presentation_messages(
    draft: str, kind: str = "talk"
) -> List[Dict[str, str]]:
    """构造演示大纲抽取的 messages。"""
    normalized = normalize_presentation_kind(kind)
    system = _POSTER_SYSTEM if normalized == "poster" else _TALK_SYSTEM
    user = "论文稿件：\n\n" + (draft or "").strip()
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]


def _strip_json_fence(text: str) -> str:
    stripped = (text or "").strip()
    stripped = _FENCE_PREFIX_RE.sub("", stripped)
    stripped = _FENCE_SUFFIX_RE.sub("", stripped)
    return stripped.strip()


def _parse_slide(raw: Any, index: int) -> Dict[str, Any]:
    if not isinstance(raw, dict):
        raise PresentationParseError(f"slides[{index}] 必须是对象")
    title = raw.get("title")
    if not isinstance(title, str) or not title.strip():
        raise PresentationParseError(
            f"slides[{index}].title 不能为空"
        )
    title_text = title.strip()[:MAX_SLIDE_TITLE_CHARS]
    bullets_raw = raw.get("bullets")
    if bullets_raw is None:
        bullets_raw = []
    if not isinstance(bullets_raw, list):
        raise PresentationParseError(
            f"slides[{index}].bullets 必须是字符串数组"
        )
    bullets: List[str] = []
    for item in bullets_raw:
        if not isinstance(item, str):
            continue
        text = item.strip()
        if not text:
            continue
        bullets.append(text[:MAX_BULLET_CHARS])
        if len(bullets) >= MAX_BULLETS:
            break
    notes_raw = raw.get("notes")
    notes = (
        notes_raw.strip()[:MAX_NOTES_CHARS] if isinstance(notes_raw, str) else ""
    )
    return {"title": title_text, "bullets": bullets, "notes": notes}


def parse_presentation_outline(raw: str, kind: str = "talk") -> Dict[str, Any]:
    """严格 JSON 解析演示大纲（容忍 ```json 围栏）。

    非法 kind 抛 ``ValueError``（``normalize_presentation_kind``）；JSON / 形状不合法
    （含 poster 空要点、talk 内容页缺要点）抛 ``PresentationParseError``。
    """
    normalized = normalize_presentation_kind(kind)
    text = _strip_json_fence(raw)
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, TypeError) as exc:
        raise PresentationParseError(
            f"演示大纲 JSON 解析失败: {exc}"
        ) from exc
    if not isinstance(data, dict):
        raise PresentationParseError("演示大纲 JSON 必须是对象")
    title = data.get("title")
    if not isinstance(title, str) or not title.strip():
        raise PresentationParseError("title 必须是非空字符串")
    slides_raw = data.get("slides")
    if not isinstance(slides_raw, list) or not slides_raw:
        raise PresentationParseError("slides 必须是非空数组")
    slides = [
        _parse_slide(item, index) for index, item in enumerate(slides_raw)
    ]
    if normalized == "poster":
        if len(slides) != POSTER_SLIDES:
            raise PresentationParseError(
                f"poster 需要恰好 {POSTER_SLIDES} 页，实际 {len(slides)} 页"
            )
        if not slides[0]["bullets"]:
            raise PresentationParseError("poster 至少需要 1 条要点")
    else:
        if len(slides) < MIN_TALK_SLIDES or len(slides) > MAX_TALK_SLIDES:
            raise PresentationParseError(
                f"talk 需要 {MIN_TALK_SLIDES}-{MAX_TALK_SLIDES} 页，实际 {len(slides)} 页"
            )
        # 首页（标题页）允许无要点；其余内容页至少 1 条要点，防空白页。
        for index, slide in enumerate(slides[1:], start=1):
            if not slide["bullets"]:
                raise PresentationParseError(f"talk 第 {index + 1} 页缺少要点")
    return {
        "kind": normalized,
        "title": title.strip()[:MAX_OUTLINE_TITLE_CHARS],
        "slides": slides,
    }


async def generate_presentation_outline(
    llm: Any, draft: str, kind: str = "talk"
) -> Dict[str, Any]:
    """调用 LLM 抽取演示大纲；非法 kind 抛 ValueError，LLM 失败抛 RuntimeError，
    解析失败抛 PresentationParseError。"""
    normalized = normalize_presentation_kind(kind)
    messages = build_presentation_messages(draft, normalized)
    try:
        response = await llm.chat(messages=messages)
    except Exception as exc:  # noqa: BLE001 — LLM 调用失败统一转 RuntimeError
        raise RuntimeError(f"演示大纲生成失败: {exc}") from exc
    content = getattr(response, "content", None)
    if not isinstance(content, str) or not content.strip():
        raise RuntimeError("演示大纲生成失败: LLM 空响应")
    try:
        return parse_presentation_outline(content, normalized)
    except PresentationParseError as exc:
        raise PresentationParseError(f"演示大纲解析失败: {exc}") from exc


def build_pptx_from_outline(outline: Dict[str, Any], *, output_dir: str) -> Any:
    """由解析后的大纲确定性构建 .pptx（复用 office.ppt.generate_ppt）；返回输出路径。"""
    from backend.office.models import (
        OfficePptGenerateRequest,
        PptLayoutName,
        PptSlideSpec,
    )
    from backend.office.ppt import generate_ppt

    slides = []
    is_poster = outline.get("kind") == "poster"
    for index, slide in enumerate(outline.get("slides") or []):
        # poster 单页要承载 4–6 条分区要点：用 title_content（正文占位符），
        # 避免要点被写进 title 版式的小号副标题占位符。
        layout = (
            PptLayoutName.TITLE
            if index == 0 and not is_poster
            else PptLayoutName.TITLE_CONTENT
        )
        slides.append(
            PptSlideSpec(
                title=slide["title"],
                bullets=list(slide.get("bullets") or []),
                notes=(slide.get("notes") or None),
                layout=layout,
            )
        )
    request = OfficePptGenerateRequest(
        workspace_path=output_dir,
        filename="presentation.pptx",
        slides=slides,
    )
    return generate_ppt(request, output_dir=output_dir)


def presentation_filename(title: str, kind: str = "talk") -> str:
    """响应下载文件名：安全化标题 + ``-slides`` / ``-poster`` 后缀。"""
    normalized = normalize_presentation_kind(kind)
    stem = _FILENAME_BAD_RE.sub(" ", (title or "").strip())
    stem = re.sub(r"\s+", " ", stem).strip()[:60].strip() or "presentation"
    suffix = "poster" if normalized == "poster" else "slides"
    return f"{stem}-{suffix}.pptx"


__all__ = [
    "MAX_BULLETS",
    "MAX_BULLET_CHARS",
    "MAX_NOTES_CHARS",
    "MAX_SLIDE_TITLE_CHARS",
    "MAX_TALK_SLIDES",
    "MIN_TALK_SLIDES",
    "POSTER_SLIDES",
    "PRESENTATION_KINDS",
    "PPTX_MIME",
    "PresentationParseError",
    "build_presentation_messages",
    "build_pptx_from_outline",
    "generate_presentation_outline",
    "normalize_presentation_kind",
    "parse_presentation_outline",
    "presentation_filename",
]
