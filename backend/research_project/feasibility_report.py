"""可行性调研报告生成：将研究空白与选题卡片渲染为 Markdown 报告（纯函数，无 I/O）。"""

from __future__ import annotations

from backend.research_project.models import ResearchGap, TopicCard

_FEASIBILITY_LABEL = {
    "high": "充足",
    "medium": "中等",
    "low": "受限",
}


def render_feasibility_report(
    project_title: str,
    gaps: list[ResearchGap],
    cards: list[TopicCard],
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


def _render_literature_summary(gaps: list[ResearchGap]) -> str:
    if not gaps:
        return "（暂无文献分析数据）\n"
    themes: dict[str, list[ResearchGap]] = {}
    for g in gaps:
        themes.setdefault(g.theme, []).append(g)
    lines = []
    for theme, theme_gaps in themes.items():
        lines.append(f"### {theme}\n")
        for g in theme_gaps:
            refs = ", ".join(g.evidence_refs) if g.evidence_refs else "无引用"
            lines.append(f"- {g.description}（支撑文献: {refs}）")
        lines.append("")
    return "\n".join(lines)


def _render_gaps(gaps: list[ResearchGap]) -> str:
    if not gaps:
        return "（暂无识别到的研究空白）\n"
    lines = []
    for i, g in enumerate(gaps, 1):
        refs = ", ".join(g.evidence_refs) if g.evidence_refs else "无"
        lines.append(f"**Gap {i}:** {g.description}")
        lines.append(f"  主题: {g.theme} | 支撑文献: {refs}\n")
    return "\n".join(lines)


def _render_cards(cards: list[TopicCard]) -> str:
    if not cards:
        return "（暂无选题卡片）\n"
    lines = []
    for i, c in enumerate(cards, 1):
        lines.append(f"### 选题 {i}: {c.title}\n")
        lines.append(f"**研究问题：** {c.research_question}\n")
        lines.append(f"**匹配模式：** {c.matched_pattern}\n")
        lines.append("**Gap 证据：**")
        for e in c.gap_evidence:
            lines.append(f"  - {e}")
        if c.risk_notes:
            lines.append(f"\n**风险提示：** {c.risk_notes}")
        lines.append("")
    return "\n".join(lines)


def _render_prior_art_table(cards: list[TopicCard]) -> str:
    if not cards:
        return "（暂无数据）\n"
    lines = ["| 选题 | Closest Prior Art | 关键差异 |", "|---|---|---|"]
    for c in cards:
        prior = "; ".join(c.closest_prior_art) if c.closest_prior_art else "未发现"
        diff = c.risk_notes or "待分析"
        lines.append(f"| {c.title} | {prior} | {diff} |")
    return "\n".join(lines) + "\n"


def _render_feasibility(cards: list[TopicCard]) -> str:
    if not cards:
        return "（暂无数据）\n"
    lines = ["| 选题 | 数据可及性 | 计算资源 | 专业门槛 | 时间需求 |", "|---|---|---|---|---|"]
    for c in cards:
        f = c.feasibility
        lines.append(
            f"| {c.title} "
            f"| {_FEASIBILITY_LABEL.get(f.data_access, f.data_access)} "
            f"| {_FEASIBILITY_LABEL.get(f.compute, f.compute)} "
            f"| {_FEASIBILITY_LABEL.get(f.expertise, f.expertise)} "
            f"| {_FEASIBILITY_LABEL.get(f.time, f.time)} |"
        )
    return "\n".join(lines) + "\n"
