"""可行性调研报告生成：将研究空白与选题卡片渲染为 Markdown 报告（纯函数，无 I/O）。"""

from __future__ import annotations

<<<<<<< HEAD
from typing import Dict, List

=======
>>>>>>> origin/main
from backend.research_project.models import ResearchGap, TopicCard

_FEASIBILITY_LABEL = {
    "high": "充足",
    "medium": "中等",
    "low": "受限",
}


def _escape_text(text: str) -> str:
    """折叠换行并转义竖线，避免 LLM 自由文本破坏 Markdown 表格/列表结构。"""
    return " ".join(text.splitlines()).replace("|", "\\|")


def render_feasibility_report(
    project_title: str,
<<<<<<< HEAD
    gaps: List[ResearchGap],
    cards: List[TopicCard],
=======
    gaps: list[ResearchGap],
    cards: list[TopicCard],
>>>>>>> origin/main
    literature_summary: str = "",
) -> str:
    sections = [
        f"# 可行性调研报告：{project_title}\n",
        "## 研究背景与问题定义\n",
        literature_summary or "（待补充）\n",
        "\n## 文献现状综合分析\n",
        _render_literature_summary(gaps),
        "\n## 研究空白与机会\n",
        _render_gaps(gaps),
        "\n## 推荐选题方向\n",
        _render_cards(cards),
        "\n## Closest Prior Art 对比表\n",
        _render_prior_art_table(cards),
        "\n## 可行性评估\n",
        _render_feasibility(cards),
    ]
    return "\n".join(sections)


<<<<<<< HEAD
def _render_literature_summary(gaps: List[ResearchGap]) -> str:
    if not gaps:
        return "（暂无文献分析数据）\n"
    themes: Dict[str, List[ResearchGap]] = {}
=======
def _render_literature_summary(gaps: list[ResearchGap]) -> str:
    if not gaps:
        return "（暂无文献分析数据）\n"
    themes: dict[str, list[ResearchGap]] = {}
>>>>>>> origin/main
    for g in gaps:
        themes.setdefault(g.theme, []).append(g)
    lines = []
    for theme, theme_gaps in themes.items():
        lines.append(f"### {_escape_text(theme)}\n")
        for g in theme_gaps:
            refs = ", ".join(g.evidence_refs) if g.evidence_refs else "无引用"
            lines.append(f"- {_escape_text(g.description)}（支撑文献: {refs}）")
        lines.append("")
    return "\n".join(lines)


<<<<<<< HEAD
def _render_gaps(gaps: List[ResearchGap]) -> str:
=======
def _render_gaps(gaps: list[ResearchGap]) -> str:
>>>>>>> origin/main
    if not gaps:
        return "（暂无识别到的研究空白）\n"
    lines = []
    for i, g in enumerate(gaps, 1):
        refs = ", ".join(g.evidence_refs) if g.evidence_refs else "无"
        lines.append(f"**Gap {i}:** {_escape_text(g.description)}")
        lines.append(f"  主题: {_escape_text(g.theme)} | 支撑文献: {refs}\n")
    return "\n".join(lines)


<<<<<<< HEAD
def _render_cards(cards: List[TopicCard]) -> str:
=======
def _render_cards(cards: list[TopicCard]) -> str:
>>>>>>> origin/main
    if not cards:
        return "（暂无选题卡片）\n"
    lines = []
    for i, c in enumerate(cards, 1):
        lines.append(f"### 选题 {i}: {_escape_text(c.title)}\n")
        lines.append(f"**研究问题：** {_escape_text(c.research_question)}\n")
        lines.append(f"**匹配模式：** {c.matched_pattern}\n")
        lines.append("**Gap 证据：**")
        for e in c.gap_evidence:
            lines.append(f"  - {_escape_text(e)}")
        if c.risk_notes:
            lines.append(f"\n**风险提示：** {_escape_text(c.risk_notes)}")
        lines.append("")
    return "\n".join(lines)


<<<<<<< HEAD
def _render_prior_art_table(cards: List[TopicCard]) -> str:
=======
def _render_prior_art_table(cards: list[TopicCard]) -> str:
>>>>>>> origin/main
    if not cards:
        return "（暂无数据）\n"
    lines = ["| 选题 | Closest Prior Art | 关键差异 |", "|---|---|---|"]
    for c in cards:
        prior = (
            "; ".join(_escape_text(p) for p in c.closest_prior_art)
            if c.closest_prior_art
            else "未发现"
        )
        diff = _escape_text(c.risk_notes) or "待分析"
        lines.append(f"| {_escape_text(c.title)} | {prior} | {diff} |")
    return "\n".join(lines) + "\n"


<<<<<<< HEAD
def _render_feasibility(cards: List[TopicCard]) -> str:
=======
def _render_feasibility(cards: list[TopicCard]) -> str:
>>>>>>> origin/main
    if not cards:
        return "（暂无数据）\n"
    lines = ["| 选题 | 数据可及性 | 计算资源 | 专业门槛 | 时间需求 |", "|---|---|---|---|---|"]
    for c in cards:
        f = c.feasibility
        lines.append(
            f"| {_escape_text(c.title)} "
            f"| {_FEASIBILITY_LABEL.get(f.data_access, f.data_access)} "
            f"| {_FEASIBILITY_LABEL.get(f.compute, f.compute)} "
            f"| {_FEASIBILITY_LABEL.get(f.expertise, f.expertise)} "
            f"| {_FEASIBILITY_LABEL.get(f.time, f.time)} |"
        )
    return "\n".join(lines) + "\n"
