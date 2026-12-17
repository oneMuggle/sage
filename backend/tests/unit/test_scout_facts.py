"""事实侦察清单解析器单测（2026-11-27）。"""
from __future__ import annotations

import json

from backend.orchestration.scout_facts import (
    SCOUT_CLIENT_META_MAX_BYTES,
    SCOUT_FACTS_MAX_ITEMS,
    build_client_meta_json,
    parse_scout_facts,
    parse_structured_scout,
    to_detail,
)


def test_empty_input_yields_no_facts():
    assert parse_scout_facts("") == []
    assert parse_scout_facts("   \n  \n") == []


def test_strips_common_bullet_prefixes():
    raw = (
        "- 第一条事实内容足够长可以判定\n"
        "* 第二条事实内容足够长可以判定\n"
        "• 第三条事实内容足够长可以判定\n"
        "1. 第四条事实内容足够长可以判定\n"
        "2) 第五条事实内容足够长可以判定\n"
        "① 第六条事实内容足够长可以判定\n"
    )
    facts = parse_scout_facts(raw)
    assert [f["text"] for f in facts] == [
        "第一条事实内容足够长可以判定",
        "第二条事实内容足够长可以判定",
        "第三条事实内容足够长可以判定",
        "第四条事实内容足够长可以判定",
        "第五条事实内容足够长可以判定",
        "第六条事实内容足够长可以判定",
    ]
    assert all(f["source"] == "" for f in facts)


def test_splits_parenthesised_source():
    facts = parse_scout_facts("- 某框架在 2024 年发布（来源：官方博客）")
    assert facts == [
        {"text": "某框架在 2024 年发布", "source": "官方博客"},
    ]


def test_splits_ascii_bracket_source():
    facts = parse_scout_facts("[来源: 论文 A] 某方法在基准上领先")
    assert facts == [{"text": "某方法在基准上领先", "source": "论文 A"}]


def test_splits_trailing_plain_source():
    facts = parse_scout_facts("- 某组件默认启用并发 来源：README 第三章")
    assert facts == [
        {"text": "某组件默认启用并发", "source": "README 第三章"},
    ]


def test_keeps_line_when_source_cannot_be_split_confidently():
    """正文太短说明拆错了（整行几乎只有来源）—— 保守地整行保留。"""
    facts = parse_scout_facts("根据来源：某文献")
    assert facts == [{"text": "根据来源：某文献", "source": ""}]


def test_keeps_line_when_source_too_long():
    long_source = "超长来源" * 60
    facts = parse_scout_facts(f"- 事实正文在这里（来源：{long_source}）")
    assert len(facts) == 1
    assert facts[0]["source"] == ""
    assert long_source in facts[0]["text"]


def test_plain_text_without_bullets_splits_by_line():
    raw = "事实甲的内容在这里可以判定\n事实乙的内容在这里可以判定"
    facts = parse_scout_facts(raw)
    assert [f["text"] for f in facts] == [
        "事实甲的内容在这里可以判定",
        "事实乙的内容在这里可以判定",
    ]


def test_single_blob_without_bullets_becomes_one_fact():
    raw = "只有一段没有分点的文字内容在这里"
    facts = parse_scout_facts(raw)
    assert facts == [{"text": "只有一段没有分点的文字内容在这里", "source": ""}]


def test_long_single_fact_body_is_preserved_intact():
    """上游 raw 已被截到 4000 字符；单条事实即使占满整段也必须完整保留，
    不得因单条上限而静默丢字（SCOUT_FACT_MAX_CHARS 与上游同值）。"""
    body = "长" * 3900
    facts = parse_scout_facts(body)
    assert len(facts) == 1
    assert facts[0]["text"] == body
    assert "…" not in facts[0]["text"]


def test_skips_leading_intro_line():
    raw = "以下是侦察到的事实：\n- 事实一的内容在这里\n- 事实二的内容在这里"
    facts = parse_scout_facts(raw)
    assert [f["text"] for f in facts] == [
        "事实一的内容在这里",
        "事实二的内容在这里",
    ]


def test_intro_line_kept_when_it_is_the_only_line():
    raw = "以下是侦察到的事实："
    facts = parse_scout_facts(raw)
    assert len(facts) == 1
    assert facts[0]["text"] == "以下是侦察到的事实："


def test_drops_empty_and_bullet_only_lines():
    raw = "- 有效事实内容在这里\n\n-\n   \n* 另一条有效事实内容"
    facts = parse_scout_facts(raw)
    assert [f["text"] for f in facts] == ["有效事实内容在这里", "另一条有效事实内容"]


def test_to_detail_reports_count_and_truncation():
    detail = to_detail("- 事实一的内容在这里\n- 事实二的内容在这里")
    assert detail["fact_count"] == 2
    assert detail["truncated"] is False
    assert len(detail["facts"]) == 2


def test_to_detail_truncates_beyond_item_cap():
    raw = "\n".join(f"- 事实编号{i}的内容在这里" for i in range(SCOUT_FACTS_MAX_ITEMS + 5))
    detail = to_detail(raw)
    assert len(detail["facts"]) == SCOUT_FACTS_MAX_ITEMS
    assert detail["fact_count"] == SCOUT_FACTS_MAX_ITEMS
    assert detail["truncated"] is True


def test_build_client_meta_json_shape():
    detail = to_detail("- 事实一的内容在这里（来源：X）")
    payload = build_client_meta_json(detail)
    assert payload is not None
    parsed = json.loads(payload)
    assert set(parsed) == {"scout_facts"}
    assert parsed["scout_facts"]["facts"] == [
        {"text": "事实一的内容在这里", "source": "X"}
    ]
    assert parsed["scout_facts"]["fact_count"] == 1


def test_build_client_meta_json_returns_none_for_empty_detail():
    assert build_client_meta_json(None) is None
    assert build_client_meta_json({}) is None
    assert build_client_meta_json({"facts": []}) is None
    assert build_client_meta_json({"facts": "not-a-list"}) is None


def test_build_client_meta_json_drops_oversized_payload():
    detail = {
        "facts": [{"text": "超长事实" * 5000, "source": ""}],
        "fact_count": 1,
        "truncated": False,
    }
    assert build_client_meta_json(detail) is None
    # 边界内仍可写入
    small = {"facts": [{"text": "短事实", "source": ""}], "fact_count": 1}
    assert build_client_meta_json(small) is not None
    assert SCOUT_CLIENT_META_MAX_BYTES == 32768


# ---- P1-4（2026-12-10）：结构化小节解析 ----


def test_parse_structured_sections_and_file_sources():
    raw = (
        "## 相关文件\n"
        "- backend/orchestration/plan_preflight.py:120 — 侦察派发入口\n"
        "- backend/tools/agent_tool.py — 只读注册表\n"
        "\n"
        "## 关键事实\n"
        "- 侦察发生在 run 之前（来源：plan_preflight.py）\n"
        "\n"
        "## 架构与结构\n"
        "- Planner 之前有 preflight 阶段\n"
        "\n"
        "## 建议起点\n"
        "- 先看 run_plan_preflight\n"
    )
    out = parse_structured_scout(raw)
    assert out is not None
    assert [s["title"] for s in out["sections"]] == [
        "相关文件",
        "关键事实",
        "架构与结构",
        "建议起点",
    ]
    files = out["sections"][0]["items"]
    assert files[0] == {
        "text": "侦察派发入口",
        "source": "backend/orchestration/plan_preflight.py:120",
    }
    # facts 合并顺序：关键事实在前，相关文件随后。
    assert out["facts"][0]["text"].startswith("侦察发生在 run 之前")
    assert out["facts"][0]["source"] == "plan_preflight.py"
    assert out["facts"][1]["source"].endswith("plan_preflight.py:120")


def test_structured_absent_or_oversized():
    # 无小节结构 → None（调用方回退 bullet 解析）。
    assert parse_structured_scout("plain\n- a\n- b") is None
    raw = "## 关键事实\n" + "\n".join(
        f"- 事实{i}（来源：s{i}）" for i in range(SCOUT_FACTS_MAX_ITEMS + 3)
    )
    out = parse_structured_scout(raw)
    assert out is not None
    assert len(out["facts"]) == SCOUT_FACTS_MAX_ITEMS
    assert out["truncated"] is True


def test_to_detail_includes_sections():
    detail = to_detail("## 关键事实\n- 甲方事实内容（来源：a）\n")
    assert detail["sections"][0]["title"] == "关键事实"
    assert detail["facts"][0]["text"] == "甲方事实内容"
    assert detail["facts"][0]["source"] == "a"
    assert detail["fact_count"] == 1


def test_parse_scout_facts_prefers_structured():
    facts = parse_scout_facts("## 建议起点\n- 从入口函数看起并核对缓存键\n")
    assert facts
    assert facts[0]["text"] == "从入口函数看起并核对缓存键"


def test_unknown_hash_lines_preserved_and_titles_normalized():
    raw = (
        "## 相关文件：\n"
        "- backend/x.py:12 — 入口实现路径\n"
        "## 关键事实\n"
        "- 甲方事实内容足够长（来源：x）\n"
        "#123 issue 不应丢失\n"
        "- 乙方事实内容足够长（来源：y）\n"
    )
    out = parse_structured_scout(raw)
    assert out is not None
    assert [s["title"] for s in out["sections"]] == ["相关文件", "关键事实"]
    assert out["sections"][0]["items"][0]["source"] == "backend/x.py:12"
    texts = [item["text"] for item in out["sections"][1]["items"]]
    assert "#123 issue 不应丢失" in texts
    assert any("乙方事实内容" in text for text in texts)


def test_impact_brief_section_excluded_from_facts_and_sections():
    raw = (
        "## 关键事实\n"
        "- 甲方事实内容足够长（来源：a）\n"
        "\n"
        "## 影响简报\n"
        "- 改动层级: commit-effect\n"
        "- 不变量: 不得改动 web 后端\n"
        "\n"
        "## 建议起点\n"
        "- 从入口函数看起并核对缓存键\n"
    )
    out = parse_structured_scout(raw)
    assert out is not None
    assert [s["title"] for s in out["sections"]] == ["关键事实", "建议起点"]
    all_texts = [item["text"] for item in out["facts"]]
    assert not any("改动层级" in text for text in all_texts)
    assert not any("不得改动 web 后端" in text for text in all_texts)

    # 影响简报为最后一节（无后续已知小节）同样不混入 facts/sections。
    tail = parse_structured_scout(
        "## 关键事实\n- 甲方事实内容足够长（来源：a）\n"
        "## 影响简报\n- 目标: 影响简报目标内容\n"
    )
    assert tail is not None
    assert [s["title"] for s in tail["sections"]] == ["关键事实"]
    assert all("影响简报目标内容" not in item["text"] for item in tail["facts"])


def test_impact_brief_title_variants_skipped_and_trailing_unknown_section_kept():
    raw = (
        "## 关键事实\n"
        "- 甲方事实内容足够长（来源：a）\n"
        "## 影响简报（Impact Brief）\n"
        "- 改动层级: presentation\n"
        "### 子标题\n"
        "- 简报内子行内容\n"
        "## 风险与注意\n"
        "- 风险事实内容足够长\n"
    )
    out = parse_structured_scout(raw)
    assert out is not None
    titles = [s["title"] for s in out["sections"]]
    assert "影响简报" not in titles
    texts = [item["text"] for item in out["facts"]]
    assert not any("改动层级" in t for t in texts)
    assert not any("简报内子行" in t for t in texts)
    # 简报之后的同级未知小节退出跳过并被保留（绝不丢行）。
    assert any("风险与注意" in t for t in texts)
    assert any("风险事实内容足够长" in t for t in texts)


def test_impact_brief_only_output_returns_empty_structure():
    raw = "## 影响简报\n- 不变量: A 不变\n- 目标: B 目标\n"
    assert parse_structured_scout(raw) == {
        "sections": [],
        "facts": [],
        "truncated": False,
    }
    assert parse_scout_facts(raw) == []
    detail = to_detail(raw)
    assert detail["facts"] == []
    assert detail["fact_count"] == 0


def test_build_client_meta_json_allows_impact_brief_without_facts():
    detail = {
        "facts": [],
        "fact_count": 0,
        "impact_brief": {"invariants": ["A 不变"]},
    }
    meta = build_client_meta_json(detail)
    assert meta is not None
    payload = json.loads(meta)
    assert payload["scout_facts"]["impact_brief"]["invariants"] == ["A 不变"]


def test_duplicate_titles_merge_and_sections_keep_full_items():
    raw = (
        "## 关键事实\n"
        + "\n".join(f"- 事实{i}内容足够长（来源：s{i}）" for i in range(8))
        + "\n## 相关文件\n"
        + "\n".join(f"- file{i}.py:1 — 说明{i}足够长" for i in range(6))
        + "\n## 关键事实\n- 追加事实内容足够长（来源：z）\n"
    )
    out = parse_structured_scout(raw)
    assert out is not None
    # 同名小节合并（两段关键事实 → 一节）。
    assert [s["title"] for s in out["sections"]] == ["关键事实", "相关文件"]
    # facts 合并被截到上限，但 sections 保留全量（前端分组视图按全量计数）。
    assert len(out["facts"]) == SCOUT_FACTS_MAX_ITEMS
    assert out["truncated"] is True
    assert sum(len(s["items"]) for s in out["sections"]) == 15
