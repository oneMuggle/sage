"""模拟审稿系统 REST API 路由。

端点：
- POST /run         运行完整评审面板（4 专业 agent 并发互盲 + 编辑综合）
- GET  /roles       列出可用的审稿角色
- POST /calibrate   gold set 校准（逐例审稿对照裁决决策测 FNR/FPR 决策误差画像）

证据绑定：审稿意见的逐字证据始终做确定性校验；``ground_with_passport``
（默认 true）时额外用项目最新护照的文献池校验意见中的 ``[cite:key]``，
并把护照语料的确定性证据摘录（papers 摘要 + claims）注入每位审稿人的
提示词（共享语料、互盲输出）。
"""

from __future__ import annotations

import functools
import logging
from typing import Callable, List, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from backend.literature.grounding import build_review_digest
from backend.research_pipeline.artifacts import (
    ArtifactStore,
    MemoryArtifactStore,
    passport_corpus,
    passport_paper_keys,
    passport_root,
)
from backend.services import fulltext_retriever
from backend.services.readonly_loop import workspace_from_sage_path

from . import agent_reviewer
from .calibration import (
    MAX_BOOTSTRAP_SAMPLES,
    MAX_CALIBRATION_TOTAL_RUNS,
    MAX_REPLICATES,
    normalize_gold_cases,
    run_calibration,
)
from .models import LLMCallable, PeerReviewReport, ReviewDecision, ReviewerRole
from .reviewers import run_panel
from .synthesizer import synthesize

logger = logging.getLogger(__name__)


class RunReviewRequest(BaseModel):
    project_id: str
    paper_title: str = ""
    paper_content: str
    roles: Optional[List[str]] = None
    #: 目标期刊/会议（可选，仅注入 Journal-Fit 审稿人的 prompt）。
    venue: str = ""
    #: 是否用项目最新护照的文献池校验意见中的 [cite:key]（默认开启）。
    ground_with_passport: bool = True
    #: agentic 审稿工具循环迭代上限（可选，1–50；缺省用环境默认 6）
    max_iterations: Optional[int] = Field(default=None, ge=1, le=50)


class FindingDTO(BaseModel):
    role: str
    severity: str
    title: str
    detail: str
    suggestion: str
    location: str
    evidence: str = ""
    evidence_ok: bool = True
    grounding: str = ""


class ReviewerReportDTO(BaseModel):
    role: str
    summary: str
    rebuttal_strength: int
    bound_count: int = 0
    unbound_count: int = 0
    findings: List[FindingDTO]


class RoadmapItemDTO(BaseModel):
    priority: int
    description: str


class ReviewGroundingDTO(BaseModel):
    checked: bool
    paper_count: int = 0
    unbound_count: int = 0


class PeerReviewReportDTO(BaseModel):
    project_id: str
    paper_title: str
    decision: str
    rationale: str
    roadmap: List[RoadmapItemDTO]
    reviewer_reports: List[ReviewerReportDTO]
    created_at: str
    grounding: Optional[ReviewGroundingDTO] = None


class RolesResponse(BaseModel):
    roles: List[str]


class CalibrationCaseRequest(BaseModel):
    """gold set 单例：稿件 + 用户裁决决策（accept/minor/major/reject）。"""

    paper_title: str = ""
    paper_content: str
    expected_decision: str


class CalibrationRequest(BaseModel):
    cases: List[CalibrationCaseRequest]
    #: 目标期刊/会议（可选，透传给 Journal-Fit 审稿人 prompt）。
    venue: str = ""
    #: 每例重复审稿次数（1-5；full 协议 3/5 多数投票）。
    replicates: int = 1
    #: bootstrap 样本数（0 关闭；>0 时附带百分位置信区间）。
    bootstrap_samples: int = 0
    bootstrap_seed: int = 7


class CalibrationCaseResultDTO(BaseModel):
    index: int
    paper_title: str
    expected: str
    predicted: str
    direction: str
    replicates: List[str] = Field(default_factory=list)
    replicate_agreement: bool = True


class CalibrationMetricsDTO(BaseModel):
    n: int
    exact_agreement: int
    exact_agreement_rate: Optional[float]
    acceptable_gold_n: int
    reject_gold_n: int
    sensitivity: Optional[float]
    specificity: Optional[float]
    fnr: Optional[float]
    fpr: Optional[float]
    balanced_accuracy: Optional[float]
    minor_major_boundary: Optional[dict]
    passed: Optional[bool]
    missing_sides: List[str]
    thresholds: dict


class CalibrationIntervalsDTO(BaseModel):
    """bootstrap 百分位置信区间（样本数/置信水平 + 三个指标区间）。"""

    samples: int = 0
    ci_level: float = 0.95
    fnr: Optional[List[float]] = None
    fpr: Optional[List[float]] = None
    balanced_accuracy: Optional[List[float]] = None


class CalibrationResponse(BaseModel):
    n: int
    cases: List[CalibrationCaseResultDTO]
    metrics: CalibrationMetricsDTO
    intervals: Optional[CalibrationIntervalsDTO] = None
    replicates: int = 1
    calibration_status: str = ""
    replicate_agreement_rate: Optional[float] = None
    venue: str = ""
    generated_at: str


def create_peer_review_router(
    llm_provider: Callable[[], LLMCallable],
    artifact_store: Optional[ArtifactStore] = None,
    artifact_store_factory: Optional[Callable[[], ArtifactStore]] = None,
) -> APIRouter:
    """创建审稿路由。

    Parameters
    ----------
    llm_provider
        返回 LLM 调用函数的工厂。工厂抛错时映射为 503。
    artifact_store / artifact_store_factory
        阶段产物仓库（测试注入 / 懒加载工厂）。缺省时使用内存实现
        （无护照 → 跳过文献池校验，逐字证据校验仍执行）。
    """
    artifact_state: Optional[ArtifactStore] = artifact_store
    if artifact_state is None and artifact_store_factory is None:
        artifact_state = MemoryArtifactStore()

    def _artifact_store() -> ArtifactStore:
        nonlocal artifact_state
        if artifact_state is None:
            assert artifact_store_factory is not None
            artifact_state = artifact_store_factory()
        return artifact_state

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

        paper_keys: Optional[List[str]] = None
        evidence_digest = ""
        raw_call_factory = None
        if body.ground_with_passport:
            store = _artifact_store()
            paper_keys = await passport_paper_keys(store, body.project_id)
            if paper_keys is not None:
                papers, claims = await passport_corpus(store, body.project_id)
                query = body.paper_content[:2000]
                fulltext_hits = []
                root = await passport_root(store, body.project_id)
                if root is not None:
                    fulltext_hits = await fulltext_retriever.aretrieve(
                        root, papers, query
                    )
                    if agent_reviewer.agentic_enabled():
                        workspace = workspace_from_sage_path(root)
                        if workspace:

                            def raw_call_factory(role, _workspace=workspace):
                                return functools.partial(
                                    agent_reviewer.review_with_tools,
                                    role,
                                    workspace_path=_workspace,
                                    max_iterations_override=body.max_iterations,
                                )

                        else:
                            logger.info(
                                "agentic review 已启用但无法反推工作区，回落单发: %s",
                                root,
                            )

                evidence_digest = build_review_digest(
                    query=query,
                    papers=papers,
                    claims=claims,
                    fulltext_hits=fulltext_hits,
                )

        reports = await run_panel(
            body.paper_content,
            llm_call,
            roles,
            paper_keys=paper_keys,
            evidence_digest=evidence_digest,
            raw_call_factory=raw_call_factory,
            venue=body.venue,
        )
        report = await synthesize(
            project_id=body.project_id,
            paper_title=body.paper_title,
            reports=reports,
            llm_call=llm_call,
        )
        grounding = ReviewGroundingDTO(
            checked=paper_keys is not None,
            paper_count=len(paper_keys or []),
            unbound_count=sum(r.unbound_count for r in reports),
        )
        return _to_response(report, grounding)

    @router.get("/roles", response_model=RolesResponse)
    async def list_roles():
        return RolesResponse(roles=[role.value for role in ReviewerRole])

    @router.post("/calibrate", response_model=CalibrationResponse)
    async def calibrate(body: CalibrationRequest):
        """gold set 校准：逐例跑审稿面板 + 综合，对照裁决决策测 FNR/FPR。

        校验顺序：先归一化 cases（语义错误 400，结构缺失由 Pydantic 422），
        再取 LLM provider（不可用 503）。
        """
        try:
            cases = normalize_gold_cases(
                [
                    {
                        "paper_title": item.paper_title,
                        "paper_content": item.paper_content,
                        "expected_decision": item.expected_decision,
                    }
                    for item in body.cases
                ]
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        if not 1 <= body.replicates <= MAX_REPLICATES:
            raise HTTPException(
                status_code=400,
                detail=f"replicates 需在 1-{MAX_REPLICATES} 之间",
            )
        if not 0 <= body.bootstrap_samples <= MAX_BOOTSTRAP_SAMPLES:
            raise HTTPException(
                status_code=400,
                detail=f"bootstrap_samples 需在 0-{MAX_BOOTSTRAP_SAMPLES} 之间",
            )
        if len(cases) * body.replicates > MAX_CALIBRATION_TOTAL_RUNS:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"总审稿次数 {len(cases) * body.replicates} 超过上限 "
                    f"{MAX_CALIBRATION_TOTAL_RUNS}（cases × replicates）"
                ),
            )

        try:
            llm_call = llm_provider()
        except HTTPException:
            raise
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=503, detail=f"LLM 不可用: {exc}") from exc

        async def _review(paper_title: str, paper_content: str) -> ReviewDecision:
            reports = await run_panel(
                paper_content, llm_call, venue=body.venue
            )
            failed = [report.summary for report in reports if report.failed]
            if failed:
                # 审稿降级报告若继续参与决策会被确定性规则推成 accept → 伪校准结果。
                raise RuntimeError(
                    "审稿人调用失败: " + "; ".join(failed)[:200]
                )
            report = await synthesize(
                project_id="calibration",
                paper_title=paper_title,
                reports=reports,
                llm_call=llm_call,
                strict=True,
            )
            return report.decision

        # 金标隔离：run_calibration 只把标题/正文交给 review_fn，标签在比较阶段使用。
        try:
            result = await run_calibration(
                cases,
                _review,
                replicates=body.replicates,
                bootstrap_samples=body.bootstrap_samples,
                bootstrap_seed=body.bootstrap_seed,
            )
        except Exception as exc:  # noqa: BLE001 — 单例失败中止整次校准
            raise HTTPException(
                status_code=502, detail=f"审稿校准失败: {exc}"
            ) from exc

        intervals = result.get("intervals")
        return CalibrationResponse(
            n=result["n"],
            cases=[CalibrationCaseResultDTO(**item) for item in result["cases"]],
            metrics=CalibrationMetricsDTO(**result["metrics"]),
            intervals=CalibrationIntervalsDTO(**intervals) if intervals else None,
            replicates=result["replicates"],
            calibration_status=result["calibration_status"],
            replicate_agreement_rate=result["replicate_agreement_rate"],
            venue=body.venue,
            generated_at=result["generated_at"],
        )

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


def _to_response(
    report: PeerReviewReport,
    grounding: Optional[ReviewGroundingDTO] = None,
) -> PeerReviewReportDTO:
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
                bound_count=item["bound_count"],
                unbound_count=item["unbound_count"],
                findings=[FindingDTO(**finding) for finding in item["findings"]],
            )
            for item in data["reviewer_reports"]
        ],
        created_at=data["created_at"],
        grounding=grounding,
    )


__all__ = [
    "FindingDTO",
    "PeerReviewReportDTO",
    "ReviewGroundingDTO",
    "ReviewerReportDTO",
    "RoadmapItemDTO",
    "RolesResponse",
    "RunReviewRequest",
    "create_peer_review_router",
]
