# ruff: noqa: UP006, UP007, UP035, UP045
"""专利线（P2-7）单元测试：路由 / 查新门禁 / 交底自检 / 对照表 / 修订记录 / 路由端点。"""
from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.patent.claim_chart import (
    CHART_DISCLAIMER,
    evaluate_chart,
    render_chart_markdown,
)
from backend.patent.disclosure_check import check_disclosure
from backend.patent.novelty import (
    GATE_DOUBT,
    GATE_FAIL,
    GATE_PASS,
    check_feature_rows,
    evaluate_d1_gate,
    merge_two_round_pool,
    parse_feature_table,
    render_d1_report,
    select_d1,
    select_pool,
)
from backend.patent.revision_log import (
    REVISION_LOG_HEADER,
    append_revision_entry,
)
from backend.patent.router import create_patent_router
from backend.patent.routing import PATENT_SUBSKILLS, route_patent_request

BASE = "/api/v1/patent"


# ── routing ──────────────────────────────────────────────────


def test_route_open_disclosure_and_novelty() -> None:
    hit = route_patent_request("帮我写一份专利交底书")
    assert hit["skill"] == "disclosure"
    assert hit["explicit"] is False
    assert hit["requires_explicit"] is False
    # 「查新」归交底包，不进入检索包。
    novelty = route_patent_request("做一下查新")
    assert novelty["skill"] == "disclosure"


def test_route_explicit_skills() -> None:
    chart = route_patent_request("帮我做一份权利要求对照表")
    assert chart["skill"] == "chart"
    assert chart["explicit"] is True
    assert chart["requires_explicit"] is True
    assert PATENT_SUBSKILLS["chart"]["requires_explicit"] is True

    docket = route_patent_request("把交底和申请一起做，走案卷")
    assert docket["skill"] == "docket"
    oa = route_patent_request("帮我答复审查意见")
    assert oa["skill"] == "oa"


def test_route_reader_by_pub_number_and_unmatched() -> None:
    reader = route_patent_request("读一下 CN119781913A")
    assert reader["skill"] == "reader"
    unmatched = route_patent_request("帮我看看这个专利")
    assert unmatched["skill"] is None
    none = route_patent_request("今天天气怎么样")
    assert none["skill"] is None
    assert "未命中" in none["note"]


def test_search_route_not_hijacked_by_novelty_only_when_keyword() -> None:
    search = route_patent_request("按发明人张三检索专利")
    assert search["skill"] == "search"


# ── novelty：两轮合并 / 精排 / D1 / 门禁 ────────────────────


def test_merge_two_round_pool_dedup_and_order() -> None:
    round1 = [
        {"pub_number": "CN100A", "ipc_codes": ["B01J20"]},
        {"pub_number": "CN101A", "ipc_codes": ["C02F1"]},
    ]
    round2 = [
        {"pub_number": "CN102A", "ipc_codes": ["B01J20"]},
        {"pub_number": "CN100A", "abstract": "补摘要"},
    ]
    pool = merge_two_round_pool(round1, round2, class_codes=["B01J20"])
    assert [p["pub_number"] for p in pool] == ["CN100A", "CN102A", "CN101A"]
    assert [p["same_class"] for p in pool] == [True, True, False]
    assert pool[0]["rounds"] == [1, 2]
    # 去重合并时保留后一轮补上的字段。
    assert pool[0]["abstract"] == "补摘要"


def test_select_pool_caps_no_abstract_score() -> None:
    candidates = [
        {"pub_number": "A1", "abstract": "摘要"},
        {"pub_number": "A2", "abstract": ""},
    ]
    result = select_pool(candidates, {"A1": 5, "A2": 5}, top=8)
    assert [p["pub_number"] for p in result["top"]] == ["A1", "A2"]
    assert [p["score"] for p in result["top"]] == [5, 2]


def test_select_d1_date_gate_and_unpinned() -> None:
    cands = [
        {"pub_number": "CN200A", "pub_date": "2025-06-01", "score": 5},
        {"pub_number": "CN201A", "pub_date": "2024-01-10", "score": 4},
    ]
    pinned = select_d1(cands, case_date="2024-06-30")
    assert pinned["pinned"] is True
    assert pinned["pub_number"] == "CN201A"
    unpinned = select_d1(
        [{"pub_number": "CN300A", "pub_date": "", "score": 5}],
        case_date="2024-06-30",
    )
    assert unpinned["pinned"] is False
    assert unpinned["label"] == "D1=未钉住"


def _feature(**overrides):
    base = {
        "id": "F1",
        "dimension": "资源刻画",
        "literature": "D1",
        "reference": "单一阈值",
        "case": "窗口平滑聚合",
    }
    base.update(overrides)
    return base


def test_evaluate_d1_gate_three_states() -> None:
    good = evaluate_d1_gate(True, [_feature()], evidence_level="full")
    assert good["verdict"] == GATE_PASS
    assert good["creative_downgrade"] is False

    doubt = evaluate_d1_gate(True, [_feature()], evidence_level="abstract")
    assert doubt["verdict"] == GATE_DOUBT
    assert doubt["creative_downgrade"] is False

    unpinned = evaluate_d1_gate(False, [_feature()], evidence_level="full")
    assert unpinned["verdict"] == GATE_FAIL
    assert unpinned["creative_downgrade"] is True

    no_substantive = evaluate_d1_gate(
        True,
        [_feature(reference="同一做法", case="同一做法")],
        evidence_level="full",
    )
    assert no_substantive["verdict"] == GATE_FAIL
    assert no_substantive["creative_downgrade"] is True

    uncertain = evaluate_d1_gate(
        True, [_feature()], evidence_level="full", two_equally_close=True
    )
    assert uncertain["verdict"] == GATE_DOUBT


def test_check_feature_rows_conflict_and_d2_restatement() -> None:
    conflict = check_feature_rows(
        [{"id": "F1", "case": "构造甲"}, {"id": "F1", "case": "构造乙"}]
    )
    assert [f["code"] for f in conflict] == ["feature_id_conflict"]

    d2_ok = check_feature_rows(
        [
            {"id": "F2", "literature": "D1", "case": "双阈值触发"},
            {
                "id": "F2",
                "literature": "D2（补行，组合风险）",
                "case": "窗口平滑与双阈值联用",
            },
        ]
    )
    assert d2_ok == []

    bad = check_feature_rows([{"id": "X1", "case": "c"}, {"id": "F1", "case": ""}])
    assert [f["code"] for f in bad] == ["invalid_feature_id", "missing_case"]


def test_parse_feature_table_and_render_report() -> None:
    table = (
        "| 编号 | 对比点 | 对比文献 | D1 / 对比文献怎么做 | 本案怎么做 |\n"
        "|------|--------|----------|---------------------|------------|\n"
        "| F1 | 资源刻画 | D1 | 单一阈值 | 窗口平滑聚合 |\n"
    )
    rows = parse_feature_table(table)
    assert len(rows) == 1
    assert rows[0]["id"] == "F1"
    assert rows[0]["reference"] == "单一阈值"

    gate = evaluate_d1_gate(True, rows, evidence_level="full")
    report = render_d1_report(
        gate=gate,
        evidence_level="full",
        d1={"pub_number": "CN900A"},
        reason="同问题且方法重叠最多",
        rows=rows,
    )
    first = report.splitlines()[0]
    assert first == "**门禁状态**：过 · 证据级别：公开文本已通读 · D1：CN900A"
    assert "特征一览" in report
    assert "选定理由" in report


# ── disclosure_check ─────────────────────────────────────────


def _complete_disclosure() -> str:
    return "\n".join(
        [
            "## 一、技术背景与现有技术",
            "",
            "### 1.1 现有技术",
            "",
            "检索说明：在专利公布公告系统以「窗口平滑」为检索词检索。",
            "",
            "- CN123456789A 一种调度方法，来源：https://patents.google.com/patent/CN123456789A/en",
            "",
            "**最接近的现有技术（D1）**：CN123456789A",
            "",
            "| 编号 | 对比点 | 对比文献 | D1 / 对比文献怎么做 | 本案怎么做 |",
            "|------|--------|----------|---------------------|------------|",
            "| F1 | 资源刻画 | D1 | 单一阈值 | 窗口平滑聚合 |",
            "",
            "### 1.2 现有技术存在的缺点",
            "",
            "- 单一阈值不敏感。",
            "",
            "## 二、本发明所要解决的技术问题",
            "",
            "- 提高稳定性。",
            "",
            "## 三、技术方案详细阐述",
            "",
            "- 窗口平滑聚合。",
            "",
            "## 四、与现有技术相比的优点",
            "",
            "- 抗突发。",
            "",
            "## 五、技术关键点和欲保护点",
            "",
            "- F1 窗口平滑聚合。",
            "",
            "## 六、其它",
            "",
            "- 无。",
        ]
    )


def test_check_disclosure_complete_passes() -> None:
    result = check_disclosure(_complete_disclosure())
    assert result["ok"] is True
    assert result["findings"] == []


def test_check_disclosure_missing_parts() -> None:
    broken = "\n".join(
        [
            "## 一、技术背景与现有技术",
            "",
            "### 1.1 现有技术",
            "",
            "- CN123456789A 一种调度方法",
            "",
            "## 二、本发明所要解决的技术问题",
            "",
            "- 提高稳定性。",
        ]
    )
    result = check_disclosure(broken)
    assert result["ok"] is False
    codes = [f["code"] for f in result["findings"]]
    assert codes.count("missing_chapter") == 4
    assert "missing_subsection" in codes
    assert "missing_search_statement" in codes
    assert "missing_source_url" in codes


# ── claim_chart ──────────────────────────────────────────────


def test_evaluate_chart_downgrades_strong_without_evidence() -> None:
    result = evaluate_chart(
        [
            {"feature_id": "F1", "mapping": "相同", "evidence": "", "strength": "强"},
            {
                "feature_id": "F2",
                "mapping": "不同",
                "evidence": "对比文件公开了 X",
                "strength": "中",
            },
        ],
        "infringement",
    )
    assert [row["strength"] for row in result["rows"]] == ["弱", "中"]
    assert [f["code"] for f in result["findings"]] == ["strong_without_evidence"]
    assert result["disclaimer"] == CHART_DISCLAIMER
    assert result["summary"] == {"相同": 1, "实质相同": 0, "不同": 1, "无对应": 0}


def test_evaluate_chart_rejects_bad_scenario_and_mapping() -> None:
    result = evaluate_chart(
        [{"feature_id": "F1", "mapping": "差不多", "strength": "强"}], "nope"
    )
    codes = [f["code"] for f in result["findings"]]
    assert "invalid_scenario" in codes
    assert "invalid_mapping" in codes
    markdown = render_chart_markdown([], "invalidity")
    assert CHART_DISCLAIMER in markdown
    assert "无效对照" in markdown


# ── revision_log ─────────────────────────────────────────────


def test_append_revision_entry_creates_header_and_preserves_old() -> None:
    first = append_revision_entry(
        "",
        kind="merge",
        user_summary="补充实施例",
        delivery_summary="已合入实施例 2",
        artifacts=["一种XX方法_20261222143025.md"],
        local_time="2026-12-22 14:30:25",
        utc_time="2026-12-22T06:30:25Z",
    )
    assert first.startswith("# 交底书修订对话记录")
    assert "合并迭代" in first
    assert "一种XX方法_20261222143025.md" in first
    assert "（UTC 2026-12-22T06:30:25Z）" in first

    second = append_revision_entry(
        first,
        kind="correct",
        user_summary="更正常数",
        delivery_summary="常数改为 0.5",
        artifacts="a.md,b.md",
        local_time="2026-12-22 15:00:00",
        utc_time="2026-12-22T07:00:00Z",
    )
    assert first in second  # append-only：旧内容原样保留
    assert "纠正迭代" in second
    assert "a.md、b.md" in second
    assert REVISION_LOG_HEADER in second

    with pytest.raises(ValueError, match="kind"):
        append_revision_entry("", kind="bogus")


# ── router ───────────────────────────────────────────────────


def _client() -> TestClient:
    app = FastAPI()
    app.include_router(create_patent_router())
    return TestClient(app)


def test_patent_router_endpoints() -> None:
    client = _client()
    route_resp = client.post(f"{BASE}/route", json={"text": "帮我做一份对照表"})
    assert route_resp.status_code == 200
    assert route_resp.json()["skill"] == "chart"

    gate_resp = client.post(
        f"{BASE}/novelty/gate",
        json={
            "pinned": True,
            "evidence_level": "abstract",
            "d1_pub_number": "CN900A",
            "features": [_feature()],
            "reason": "测试",
        },
    )
    assert gate_resp.status_code == 200
    body = gate_resp.json()
    assert body["gate"]["verdict"] == GATE_DOUBT
    assert body["report"].startswith("**门禁状态**：带疑点过")

    check_resp = client.post(
        f"{BASE}/disclosure/check", json={"text": _complete_disclosure()}
    )
    assert check_resp.status_code == 200
    assert check_resp.json()["ok"] is True

    chart_resp = client.post(
        f"{BASE}/chart/evaluate",
        json={
            "scenario": "invalidity",
            "rows": [
                {
                    "feature_id": "F1",
                    "claim_text": "A",
                    "target": "D1",
                    "mapping": "相同",
                    "evidence": "D1 公开",
                    "strength": "强",
                }
            ],
        },
    )
    assert chart_resp.status_code == 200
    assert chart_resp.json()["summary"]["相同"] == 1
