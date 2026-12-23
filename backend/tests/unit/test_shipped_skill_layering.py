"""shipped skill 分层瘦身断言（P2-6）：长 skill 有「按需参考」+ references 被资源索引收录。"""
from __future__ import annotations

import re
from pathlib import Path

from backend.skills.skill_md.resources import build_resource_index

SHIPPED = (
    Path(__file__).resolve().parents[2] / "skills" / "skill_md" / "shipped"
)


def test_long_skills_use_on_demand_references() -> None:
    for name in (
        "paper-writing",
        "cnki-research",
        "academic-search",
        "patent-disclosure",
    ):
        skill_dir = SHIPPED / name
        body = (skill_dir / "SKILL.md").read_text(encoding="utf-8")
        assert "## 按需参考" in body, f"{name} 缺「按需参考」小节"
        index = build_resource_index(skill_dir)
        assert index.references, f"{name} 缺 references/ 资源"
        # SKILL.md 里点到名的 references/xxx.md 必须真实存在（防指针悬空）
        for rel in re.findall(r"references/[A-Za-z0-9_.-]+\.md", body):
            assert (skill_dir / rel).is_file(), f"{name} 指针悬空: {rel}"


def test_long_skills_skill_md_line_budget() -> None:
    """瘦身后的行数上限（防止再膨胀回大块正文）。"""
    budgets = {
        "paper-writing": 100,
        "cnki-research": 90,
        "academic-search": 95,
        "patent-disclosure": 95,
    }
    for name, limit in budgets.items():
        text = (SHIPPED / name / "SKILL.md").read_text(encoding="utf-8")
        lines = text.count("\n") + 1
        assert lines <= limit, f"{name} SKILL.md {lines} 行超过 {limit}"
