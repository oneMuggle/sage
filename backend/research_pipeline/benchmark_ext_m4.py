# ruff: noqa: UP006, UP007, UP035, UP045
"""benchmark 评估器扩展 M4（专利线 ``patent_line``）。

独立模块（架构棘轮：benchmark.py / benchmark_ext.py 贴近 800 行）。
按 ``op`` 分派调用 ``backend.patent.*`` 的纯函数（不复制逻辑）：

- ``route``        子技能路由（显式须点名 / 开放 / 未命中）
- ``merge_rounds`` 两轮候选去重合并（同分类号优先）
- ``pool``         摘要精排（无摘要封顶 2 分）
- ``d1``           D1 锁定（日期门 / 未钉住）
- ``gate``         D1 三态门禁 + 定位稿首行
- ``features``     逐特征表校验（F 号格式 / 口径唯一）
- ``disclosure``   交底书结构自检
- ``chart``        权利要求对照表评估
- ``revision``     修订对话记录 append
"""
from __future__ import annotations

from typing import Any, Dict

from backend.patent.claim_chart import evaluate_chart
from backend.patent.disclosure_check import check_disclosure
from backend.patent.novelty import (
    check_feature_rows,
    evaluate_d1_gate,
    merge_two_round_pool,
    parse_feature_table,
    render_d1_report,
    select_d1,
    select_pool,
)
from backend.patent.revision_log import append_revision_entry
from backend.patent.routing import route_patent_request


def eval_patent_line(case: Dict[str, Any]) -> Dict[str, Any]:  # noqa: PLR0911
    """专利线（M4）：按 op 分派到 backend.patent 纯函数。"""
    op = str(case.get("op") or "")
    if op == "route":
        result = route_patent_request(str(case.get("text") or ""))
        return {
            "skill": result.get("skill"),
            "explicit": result.get("explicit"),
            "requires_explicit": result.get("requires_explicit"),
        }
    if op == "merge_rounds":
        pool = merge_two_round_pool(
            case.get("round1") or [],
            case.get("round2") or [],
            class_codes=case.get("class_codes") or [],
        )
        return {
            "pub_numbers": [str(item.get("pub_number") or "") for item in pool],
            "same_class": [bool(item.get("same_class")) for item in pool],
            "rounds": [list(item.get("rounds") or []) for item in pool],
        }
    if op == "pool":
        result = select_pool(
            case.get("candidates") or [],
            case.get("scores") or {},
            top=int(case.get("top") or 8),
        )
        return {
            "top_pub": [str(item.get("pub_number") or "") for item in result["top"]],
            "top_scores": [int(item.get("score") or 0) for item in result["top"]],
        }
    if op == "d1":
        result = select_d1(
            case.get("candidates") or [],
            case_date=str(case.get("case_date") or ""),
        )
        return {
            "pinned": bool(result.get("pinned")),
            "pub_number": str(result.get("pub_number") or ""),
            "label": str(result.get("label") or ""),
        }
    if op == "gate":
        evidence_level = str(case.get("evidence_level") or "abstract")
        features = case.get("features") or []
        pub = str(case.get("d1_pub_number") or "")
        pinned = bool(case.get("pinned", True)) and bool(pub)
        gate = evaluate_d1_gate(
            pinned,
            features,
            evidence_level=evidence_level,
            two_equally_close=bool(case.get("two_equally_close", False)),
            far_field=bool(case.get("far_field", False)),
            pioneering=bool(case.get("pioneering", False)),
        )
        d1 = {"pub_number": pub} if pinned else None
        report = render_d1_report(
            gate=gate,
            evidence_level=evidence_level,
            d1=d1,
            reason=str(case.get("reason") or ""),
            rows=features,
        )
        return {
            "verdict": gate["verdict"],
            "creative_downgrade": gate["creative_downgrade"],
            "first_line": report.splitlines()[0] if report else "",
        }
    if op == "features":
        if "rows" in case:
            rows = case.get("rows") or []
        else:
            rows = parse_feature_table(str(case.get("markdown") or ""))
        return {"codes": [f["code"] for f in check_feature_rows(rows)]}
    if op == "disclosure":
        result = check_disclosure(str(case.get("text") or ""))
        return {
            "ok": bool(result["ok"]),
            "codes": [f["code"] for f in result["findings"]],
        }
    if op == "chart":
        result = evaluate_chart(
            case.get("rows") or [], str(case.get("scenario") or "infringement")
        )
        return {
            "summary": result["summary"],
            "finding_codes": [f["code"] for f in result["findings"]],
            "strengths": [row["strength"] for row in result["rows"]],
            "disclaimer": result["disclaimer"],
            "weak_count": len(result["weak_cells"]),
        }
    if op == "revision":
        existing = str(case.get("existing") or "")
        revision_kind = str(case.get("revision_kind") or "merge")
        text = append_revision_entry(
            existing,
            kind=revision_kind,
            user_summary=str(case.get("user_summary") or ""),
            delivery_summary=str(case.get("delivery_summary") or ""),
            artifacts=case.get("artifacts") or [],
            local_time=str(case.get("local_time") or ""),
            utc_time=str(case.get("utc_time") or ""),
        )
        label = "合并迭代" if revision_kind == "merge" else "纠正迭代"
        return {
            "has_header": text.startswith("# 交底书修订对话记录"),
            "preserves_old": (existing in text) if existing else True,
            "has_kind_label": label in text,
        }
    return {"error": f"unknown op: {op}"}


__all__ = ["eval_patent_line"]
