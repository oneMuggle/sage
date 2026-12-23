# ruff: noqa: UP006, UP007, UP035, UP045
"""专利线薄 REST 端点（prefix ``/api/v1/patent``）。

只做 pydantic 入参 → 纯函数 → 返回；不复制任何领域语义。

- ``POST /route``            ``{text}`` → 子技能路由（含须点名门控）
- ``POST /novelty/gate``     D1 三态门禁 + 定位稿渲染
- ``POST /disclosure/check`` 交底书结构自检
- ``POST /chart/evaluate``   权利要求对照表评估
"""
from __future__ import annotations

from typing import Any, Dict, List

from fastapi import APIRouter
from pydantic import BaseModel, Field

from .claim_chart import evaluate_chart
from .disclosure_check import check_disclosure
from .novelty import evaluate_d1_gate, render_d1_report
from .routing import route_patent_request


class RouteRequest(BaseModel):
    text: str = ""


class FeatureRowDTO(BaseModel):
    id: str = ""
    dimension: str = ""
    literature: str = ""
    reference: str = ""
    case: str = ""


class NoveltyGateRequest(BaseModel):
    pinned: bool
    features: List[FeatureRowDTO] = Field(default_factory=list)
    evidence_level: str = "abstract"
    two_equally_close: bool = False
    far_field: bool = False
    pioneering: bool = False
    d1_pub_number: str = ""
    reason: str = ""


class DisclosureCheckRequest(BaseModel):
    text: str = ""


class ChartRowDTO(BaseModel):
    feature_id: str = ""
    claim_text: str = ""
    target: str = ""
    mapping: str = ""
    evidence: str = ""
    strength: str = ""


class ChartEvaluateRequest(BaseModel):
    scenario: str = "infringement"
    rows: List[ChartRowDTO] = Field(default_factory=list)


def _feature_dict(row: FeatureRowDTO) -> Dict[str, str]:
    return {
        "id": row.id,
        "dimension": row.dimension,
        "literature": row.literature,
        "reference": row.reference,
        "case": row.case,
    }


def create_patent_router() -> APIRouter:
    """创建专利线路由（由 ``backend.main`` 挂载）。"""
    router = APIRouter(prefix="/api/v1/patent", tags=["patent"])

    @router.post("/route")
    def route_endpoint(body: RouteRequest):
        return route_patent_request(body.text)

    @router.post("/novelty/gate")
    def novelty_gate_endpoint(body: NoveltyGateRequest):
        rows = [_feature_dict(row) for row in body.features]
        pub = body.d1_pub_number.strip()
        # pinned=True 但缺公开号 → 按未钉住处理（报告与门禁结论保持一致）。
        pinned = bool(body.pinned) and bool(pub)
        gate = evaluate_d1_gate(
            pinned,
            rows,
            evidence_level=body.evidence_level,
            two_equally_close=body.two_equally_close,
            far_field=body.far_field,
            pioneering=body.pioneering,
        )
        d1 = {"pub_number": pub} if pinned else None
        report = render_d1_report(
            gate=gate,
            evidence_level=body.evidence_level,
            d1=d1,
            reason=body.reason,
            rows=rows,
        )
        return {"gate": gate, "report": report}

    @router.post("/disclosure/check")
    def disclosure_check_endpoint(body: DisclosureCheckRequest):
        return check_disclosure(body.text)

    @router.post("/chart/evaluate")
    def chart_evaluate_endpoint(body: ChartEvaluateRequest):
        rows: List[Dict[str, Any]] = [
            {
                "feature_id": row.feature_id,
                "claim_text": row.claim_text,
                "target": row.target,
                "mapping": row.mapping,
                "evidence": row.evidence,
                "strength": row.strength,
            }
            for row in body.rows
        ]
        return evaluate_chart(rows, body.scenario)

    return router


__all__ = [
    "ChartEvaluateRequest",
    "DisclosureCheckRequest",
    "NoveltyGateRequest",
    "RouteRequest",
    "create_patent_router",
]
