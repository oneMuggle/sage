"""事实账本 REST 路由（2026-12-03，智能体能力优化 M2）。

暴露 ``orch_facts`` 的读写：

- ``GET    /api/v1/orchestration/facts`` —— 按 scope / subject / status 过滤分页
- ``GET    /api/v1/orchestration/facts/stats`` —— 按状态聚合统计
- ``GET    /api/v1/orchestration/facts/{fact_id}`` —— 单条详情
- ``DELETE /api/v1/orchestration/facts/{fact_id}`` —— 软失效（retracted）
- ``POST   /api/v1/orchestration/facts`` —— 写入一条结构化事实（入账通道）

``/facts/stats`` 必须注册在 ``/facts/{fact_id}`` **之前** —— 否则会被
``{fact_id}`` 路径参数吞掉。
"""

from __future__ import annotations

import time
from typing import List, Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from backend.data.fact_ledger_repository import FactLedgerRepository, new_fact_id
from backend.orchestration.fact_ledger import (
    FACT_STATUSES,
    make_fact,
    normalize_fact,
)

router = APIRouter(prefix="/orchestration", tags=["orchestration"])


class FactOut(BaseModel):
    """事实账本条目（字段与 ``orch_facts`` 表逐字对应）。"""

    fact_id: str
    scope: str
    subject: str
    predicate: str
    value: str
    source: Optional[str] = None
    confidence: float = 1.0
    status: str
    valid_from: int
    valid_to: Optional[int] = None
    superseded_by: Optional[str] = None
    created_at: int


class FactListOut(BaseModel):
    """分页列表响应。"""

    items: List[FactOut]
    total: int
    limit: int
    offset: int


class FactStatsOut(BaseModel):
    """按状态聚合的统计。"""

    scope: Optional[str] = None
    total: int
    active: int
    superseded: int
    contested: int
    retracted: int


class FactIn(BaseModel):
    """写入请求体 —— 一条待归一化的自由文本事实。"""

    scope: str
    text: str
    source: Optional[str] = None
    confidence: float = 1.0


class FactIngestOut(BaseModel):
    """写入结果。"""

    decision: str
    fact: FactOut
    conflict_ids: List[str] = []
    stored: bool = True


def _now_ms() -> int:
    """当前 Unix 毫秒。"""
    return int(time.time() * 1000)


def _to_fact_out(fact: object) -> FactOut:
    """``Fact`` → ``FactOut``。"""
    return FactOut(
        fact_id=fact.fact_id,  # type: ignore[attr-defined]
        scope=fact.scope,  # type: ignore[attr-defined]
        subject=fact.subject,  # type: ignore[attr-defined]
        predicate=fact.predicate,  # type: ignore[attr-defined]
        value=fact.value,  # type: ignore[attr-defined]
        source=fact.source,  # type: ignore[attr-defined]
        confidence=fact.confidence,  # type: ignore[attr-defined]
        status=fact.status,  # type: ignore[attr-defined]
        valid_from=fact.valid_from,  # type: ignore[attr-defined]
        valid_to=fact.valid_to,  # type: ignore[attr-defined]
        superseded_by=fact.superseded_by,  # type: ignore[attr-defined]
        created_at=fact.created_at,  # type: ignore[attr-defined]
    )


@router.get("/facts", response_model=FactListOut)
async def list_facts(
    scope: Optional[str] = Query(default=None),
    subject: Optional[str] = Query(default=None),
    status: Optional[str] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> FactListOut:
    """分页查询事实账本。"""
    if status is not None and status not in FACT_STATUSES:
        raise HTTPException(
            status_code=422,
            detail=f"invalid status '{status}', expected one of {list(FACT_STATUSES)}",
        )
    facts, total = FactLedgerRepository().list_facts(
        scope=scope,
        subject=subject,
        status=status,
        limit=limit,
        offset=offset,
    )
    return FactListOut(
        items=[_to_fact_out(fact) for fact in facts],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get("/facts/stats", response_model=FactStatsOut)
async def facts_stats(
    scope: Optional[str] = Query(default=None),
) -> FactStatsOut:
    """按 scope 聚合事实统计。"""
    counts = FactLedgerRepository().stats(scope=scope)
    return FactStatsOut(
        scope=scope,
        total=counts.get("total", 0),
        active=counts.get("active", 0),
        superseded=counts.get("superseded", 0),
        contested=counts.get("contested", 0),
        retracted=counts.get("retracted", 0),
    )


@router.get("/facts/{fact_id}", response_model=FactOut)
async def get_fact(fact_id: str) -> FactOut:
    """取单条事实详情。"""
    fact = FactLedgerRepository().get(fact_id)
    if fact is None:
        raise HTTPException(status_code=404, detail="fact not found")
    return _to_fact_out(fact)


@router.post("/facts", response_model=FactIngestOut)
async def ingest_fact(payload: FactIn) -> FactIngestOut:
    """写入一条结构化事实（走 ``decide`` 语义：幂等 / 取代 / 争竞）。"""
    normalized = normalize_fact(payload.text, payload.source)
    if normalized is None:
        raise HTTPException(
            status_code=422,
            detail="无法解析为结构化事实（需要 'key: value' 或 '主语+谓语+宾语' 形态）",
        )
    candidate = make_fact(
        scope=payload.scope,
        normalized=normalized,
        fact_id=new_fact_id(),
        confidence=payload.confidence,
        now_ms=_now_ms(),
    )
    decision, stored = FactLedgerRepository().record(candidate)
    return FactIngestOut(
        decision=decision.kind,
        fact=_to_fact_out(stored),
        conflict_ids=list(decision.conflict_ids),
        stored=decision.kind != "idempotent",
    )


@router.delete("/facts/{fact_id}", response_model=FactOut)
async def retract_fact(fact_id: str) -> FactOut:
    """软失效一条事实（``status='retracted'`` + 写 ``valid_to``）。"""
    repo = FactLedgerRepository()
    fact = repo.get(fact_id)
    if fact is None:
        raise HTTPException(status_code=404, detail="fact not found")
    repo.retract(fact_id, _now_ms())
    retracted = repo.get(fact_id)
    return _to_fact_out(retracted)


__all__ = [
    "FactIn",
    "FactIngestOut",
    "FactListOut",
    "FactOut",
    "FactStatsOut",
    "router",
]
