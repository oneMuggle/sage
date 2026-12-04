"""模拟审稿系统 REST API 路由。

端点：
- POST /run    运行完整评审面板（3 专业 agent + 编辑综合）
- GET  /roles 列出可用的审稿角色
"""

from __future__ import annotations

from typing import Callable, List, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from .models import LLMCallable, PeerReviewReport, ReviewerRole
from .reviewers import run_panel
from .synthesizer import synthesize


class RunReviewRequest(BaseModel):
    project_id: str
    paper_title: str = ""
    paper_content: str
    roles: Optional[List[str]] = None


class FindingDTO(BaseModel):
    role: str
    severity: str
    title: str
    detail: str
    suggestion: str
    location: str


class ReviewerReportDTO(BaseModel):
    role: str
    summary: str
    rebuttal_strength: int
    findings: List[FindingDTO]


class RoadmapItemDTO(BaseModel):
    priority: int
    description: str


class PeerReviewReportDTO(BaseModel):
    project_id: str
    paper_title: str
    decision: str
    rationale: str
    roadmap: List[RoadmapItemDTO]
    reviewer_reports: List[ReviewerReportDTO]
    created_at: str


class RolesResponse(BaseModel):
    roles: List[str]


def create_peer_review_router(
    llm_provider: Callable[[], LLMCallable],
) -> APIRouter:
    """创建审稿路由。

    Parameters
    ----------
    llm_provider
        返回 LLM 调用函数的工厂。工厂抛错时映射为 503。
    """
    router = APIRouter(
        prefix="/api/v1/peer-review",
        tags=["peer-review"],
    )

    @router.post("/run", response_model=PeerReviewReportDTO)
    async def run_review(body: RunReviewRequest):
        try:
            llm_call = llm_provider()
        except HTTPException:
            raise
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=503, detail=f"LLM 不可用: {exc}") from exc

        roles = _resolve_roles(body.roles)

        reports = await run_panel(body.paper_content, llm_call, roles)
        report = await synthesize(
            project_id=body.project_id,
            paper_title=body.paper_title,
            reports=reports,
            llm_call=llm_call,
        )
        return _to_response(report)

    @router.get("/roles", response_model=RolesResponse)
    async def list_roles():
        return RolesResponse(roles=[role.value for role in ReviewerRole])

    return router


def _resolve_roles(raw_roles: Optional[List[str]]) -> Optional[List[ReviewerRole]]:
    if not raw_roles:
        return None
    resolved: List[ReviewerRole] = []
    for raw in raw_roles:
        try:
            resolved.append(ReviewerRole(raw))
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail=f"未知审稿角色: {raw}",
            ) from exc
    return resolved


def _to_response(report: PeerReviewReport) -> PeerReviewReportDTO:
    data = report.to_dict()
    return PeerReviewReportDTO(
        project_id=data["project_id"],
        paper_title=data["paper_title"],
        decision=data["decision"],
        rationale=data["rationale"],
        roadmap=[RoadmapItemDTO(**item) for item in data["roadmap"]],
        reviewer_reports=[
            ReviewerReportDTO(
                role=item["role"],
                summary=item["summary"],
                rebuttal_strength=item["rebuttal_strength"],
                findings=[FindingDTO(**finding) for finding in item["findings"]],
            )
            for item in data["reviewer_reports"]
        ],
        created_at=data["created_at"],
    )


__all__ = [
    "FindingDTO",
    "PeerReviewReportDTO",
    "ReviewerReportDTO",
    "RoadmapItemDTO",
    "RolesResponse",
    "RunReviewRequest",
    "create_peer_review_router",
]
