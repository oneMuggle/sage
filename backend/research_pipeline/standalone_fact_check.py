"""单环节 fact-check 路由：POST /api/v1/research-pipeline/standalone/fact-check。

单独成文件是出于架构棘轮（主 router 已接近 800 行上限），由
``create_research_pipeline_router`` 以子路由形式挂载（须在 ``/{project_id}/...``
路由之前注册——``/standalone/fact-check`` 与 ``/{project_id}/fact-check`` 形状
相同，FastAPI 按注册顺序匹配）。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from .artifacts import ArtifactStore, passport_corpus, passport_root
from .fact_check import run_fact_check


class StandaloneFactCheckRequest(BaseModel):
    """单环节事实核查请求（逐条 claim 对照文献池）。"""

    draft: str
    #: 可选：项目 ID；提供时用其最新护照文献池（papers + claims + 全文）做证据。
    project_id: Optional[str] = None
    max_claims: int = 20


class FactCheckClaimDTO(BaseModel):
    claim: str
    verdict: str
    basis: str = ""
    correction: str = ""
    sources: List[str] = Field(default_factory=list)
    defect_stage: str = "not_applicable"
    retrieval_method: str = "not_attempted"
    severity: str = "ok"
    warn_kind: str = ""


class FactCheckSummaryDTO(BaseModel):
    total: int = 0
    supported: int = 0
    partially_supported: int = 0
    unsupported: int = 0
    unverifiable: int = 0


class FactCheckAuditDTO(BaseModel):
    """claim 级审计摘要（对标 ARS finalizer）：high 级 blocks_export=True。"""

    high_warn_count: int = 0
    blocks_export: bool = False
    findings: List[Dict[str, Any]] = Field(default_factory=list)
    uncited_assertions: List[Dict[str, str]] = Field(default_factory=list)


class FactCheckResponse(BaseModel):
    claims: List[FactCheckClaimDTO] = Field(default_factory=list)
    summary: FactCheckSummaryDTO = Field(default_factory=FactCheckSummaryDTO)
    audit: FactCheckAuditDTO = Field(default_factory=FactCheckAuditDTO)
    paper_count: int = 0
    generated_at: str = ""


def create_standalone_fact_check_router(
    llm_resolver: Callable[[], Any],
    artifact_store_getter: Callable[[], ArtifactStore],
) -> APIRouter:
    """创建单环节 fact-check 子路由（prefix ``/standalone``）。"""
    router = APIRouter(prefix="/standalone", tags=["research-pipeline"])

    @router.post("/fact-check", response_model=FactCheckResponse)
    async def standalone_fact_check(body: StandaloneFactCheckRequest):
        from backend.services import fulltext_retriever

        draft = body.draft or ""
        if not draft.strip():
            raise HTTPException(status_code=400, detail="draft 不能为空")
        if body.max_claims < 1 or body.max_claims > 50:
            raise HTTPException(status_code=400, detail="max_claims 需在 1-50 之间")
        llm_call = llm_resolver()
        if llm_call is None:
            raise HTTPException(status_code=503, detail="未配置可用的 LLM 模型")
        papers: List[Any] = []
        claims_pool: List[Any] = []
        root: Optional[Path] = None
        if body.project_id:
            papers, claims_pool = await passport_corpus(
                artifact_store_getter(), body.project_id
            )
            root = await passport_root(artifact_store_getter(), body.project_id)

        async def _retrieve(claim: str):
            if root is None:
                return []
            return await fulltext_retriever.aretrieve(
                root, papers, claim, top_k=3
            )

        result = await run_fact_check(
            draft,
            papers,
            claims_pool,
            fulltext_hits_factory=_retrieve,
            llm_call=llm_call,
            max_claims=body.max_claims,
        )
        return FactCheckResponse(
            claims=[FactCheckClaimDTO(**item) for item in result["claims"]],
            summary=FactCheckSummaryDTO(**result["summary"]),
            audit=FactCheckAuditDTO(**result["audit"]),
            paper_count=result["paper_count"],
            generated_at=result["generated_at"],
        )

    return router


__all__ = [
    "FactCheckAuditDTO",
    "FactCheckClaimDTO",
    "FactCheckResponse",
    "FactCheckSummaryDTO",
    "StandaloneFactCheckRequest",
    "create_standalone_fact_check_router",
]
