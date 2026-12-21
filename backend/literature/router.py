"""文献调研流水线 REST API 路由。

薄封装 ``backend.literature.pipeline`` 内核（导航器 / 事务 / 确定性命令 /
校验器 / 护照），不复制任何流水线语义。运行目录固定为
``<workspace_path>/.sage/literature_runs/<run_id>``（与 literature_pipeline
工具一致）。

端点（prefix ``/api/v1/literature-runs``）：
- POST ""                      创建 run
- GET  ""                      列出 run
- GET  "/{run_id}"             状态（run_status + recovery）
- GET  "/{run_id}/next"        导航器「恰好一步」
- POST "/{run_id}/scope"       用户确认调研范围（写 scope.json）
- POST "/{run_id}/prepare"     LLM 阶段 prepare（request.json）
- POST "/{run_id}/record"      LLM 阶段 record（契约校验 + 发布产物）
- POST "/{run_id}/run"         确定性阶段（assemble / gates / export）
- POST "/{run_id}/auto"        LLM/命令步骤自动执行（next_step 驱动，需 LLM）
- POST "/{run_id}/validate"    跑校验器
- POST "/{run_id}/passport"    生成护照（v2 manifest）
- POST "/{run_id}/prisma/screen"    PRISMA 系统综述筛选（criteria + overrides，落盘）
- GET  "/{run_id}/prisma"          读取已落盘的 PRISMA 筛查报告
- POST "/{run_id}/prisma/decisions" 记录人工纳入/排除覆盖并重算
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from backend.literature.dual_screen import (
    DUAL_FILE,
    build_dual_report,
)
from backend.literature.models import SiteProfileError
from backend.literature.passport import export_passport
from backend.literature.pipeline import (
    commands as _commands,
    navigator as _navigator,
    recovery as _recovery,
    transactions as _transactions,
    validators as _validators,
)
from backend.literature.pipeline.auto_runner import MAX_AUTO_STEPS, run_auto
from backend.literature.pipeline.invalidation import detect_stale_stages
from backend.literature.pipeline.step_models import PipelineError
from backend.literature.profile_store import get_default_store
from backend.literature.run_lock import lock_status
from backend.literature.run_store import (
    create_run_with_retry,
    is_valid_run_id,
    list_papers,
    list_runs,
    load_run,
    run_status,
    write_json,
)
from backend.literature.screening import (
    OverrideDecision,
    ScreeningCriteria,
    load_report,
    persist_report,
    screen_papers,
)

logger = logging.getLogger(__name__)

_RUNS_SUBDIR = (".sage", "literature_runs")


class CreateRunRequest(BaseModel):
    workspace_path: str
    topic: str
    site_id: Optional[str] = None


class ScopeRequest(BaseModel):
    workspace_path: str
    answer: str


class StageRequest(BaseModel):
    workspace_path: str
    stage: str


class RecordRequest(BaseModel):
    workspace_path: str
    stage: str
    result: Dict[str, Any]


class PassportRequest(BaseModel):
    workspace_path: str
    make_zip: bool = True


class AutoRunRequest(BaseModel):
    """LLM 步骤自动执行请求：最多自动推进 max_steps 步（1-8）。"""

    workspace_path: str
    max_steps: int = 1


class PrismaCriteriaDTO(BaseModel):
    include_keywords: List[str] = Field(default_factory=list)
    exclude_keywords: List[str] = Field(default_factory=list)
    min_year: Optional[int] = None
    max_year: Optional[int] = None


class PrismaOverrideDTO(BaseModel):
    paper_key: str
    decision: str
    reason: str = ""


class PrismaScreenRequest(BaseModel):
    workspace_path: str
    criteria: Optional[PrismaCriteriaDTO] = None
    overrides: List[PrismaOverrideDTO] = Field(default_factory=list)


class PrismaDecisionRequest(BaseModel):
    workspace_path: str
    decisions: List[PrismaOverrideDTO] = Field(default_factory=list)


class PrismaDualDecisionDTO(BaseModel):
    paper_key: str
    decision: str
    reason: str = ""


class PrismaDualScreenRequest(BaseModel):
    """双人盲筛请求：decisions_a 省略时按 criteria 确定性生成；decisions_b 必填。"""

    workspace_path: str
    criteria: Optional[PrismaCriteriaDTO] = None
    decisions_a: List[PrismaDualDecisionDTO] = Field(default_factory=list)
    decisions_b: List[PrismaDualDecisionDTO] = Field(default_factory=list)
    overrides: List[PrismaOverrideDTO] = Field(default_factory=list)
    qc_size: int = 20
    seed: int = 42


def create_literature_router(
    llm_provider: Optional[Callable[[], Any]] = None,
) -> APIRouter:
    """创建文献 run 路由；``llm_provider`` 返回 chat 客户端或 None（/auto 用）。"""
    router = APIRouter(
        prefix="/api/v1/literature-runs",
        tags=["literature-runs"],
    )

    @router.post("")
    def create_run_endpoint(body: CreateRunRequest):
        workspace = _resolve_workspace(body.workspace_path)
        topic = body.topic.strip()
        if not topic:
            raise HTTPException(status_code=400, detail="topic 必填")
        site_id = (body.site_id or "").strip()
        if not site_id:
            available = _available_site_ids()
            if len(available) != 1:
                raise HTTPException(
                    status_code=400,
                    detail=f"site_id 必填；可用站点: {available or '无（请先配置站点 profile）'}",
                )
            site_id = available[0]
        root = _run_root(workspace)
        root.mkdir(parents=True, exist_ok=True)
        try:
            run = create_run_with_retry(root, topic=topic, site_id=site_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {
            "run_id": run.run_id,
            "topic": run.topic,
            "site_id": run.site_id,
            "workspace_path": str(workspace),
        }

    @router.get("")
    def list_runs_endpoint(
        workspace_path: str = Query(...),
        limit: int = Query(50, ge=1, le=200),
    ):
        workspace = _resolve_workspace(workspace_path)
        runs, skipped = list_runs(_run_root(workspace))
        rows = [
            {
                "run_id": run.run_id,
                "topic": run.topic,
                "status": run.status,
                "created_at": run.created_at,
                "updated_at": _updated_at(run),
            }
            for run in runs[:limit]
        ]
        return {"runs": rows, "skipped": skipped}

    @router.get("/{run_id}")
    def get_run_endpoint(run_id: str, workspace_path: str = Query(...)):
        run_dir = _resolve_run_dir(workspace_path, run_id)
        run = _load_run_or_404(run_dir)
        payload = run_status(run)
        payload["recovery"] = _recovery.load_state(run_dir)
        payload["lock"] = lock_status(run_dir)
        payload["stale_stages"] = [
            item.to_dict() for item in detect_stale_stages(run_dir)
        ]
        return payload

    @router.get("/{run_id}/next")
    def next_step_endpoint(run_id: str, workspace_path: str = Query(...)):
        run_dir = _resolve_run_dir(workspace_path, run_id)
        return _navigator.next_step(run_dir).to_dict()

    @router.post("/{run_id}/scope")
    def confirm_scope_endpoint(run_id: str, body: ScopeRequest):
        run_dir = _resolve_run_dir(body.workspace_path, run_id)
        answer = body.answer.strip()
        if not answer:
            raise HTTPException(status_code=400, detail="answer 必填")
        write_json(
            run_dir / "scope.json",
            {
                "answer": answer,
                "confirmed_at": datetime.now(timezone.utc).isoformat(),  # noqa: UP017
                "source": "ui",
            },
        )
        return {"step": _navigator.next_step(run_dir).to_dict()}

    @router.post("/{run_id}/prepare")
    def prepare_endpoint(run_id: str, body: StageRequest):
        run_dir = _resolve_run_dir(body.workspace_path, run_id)
        try:
            request = _transactions.prepare(run_dir, body.stage)
        except PipelineError as exc:
            raise _pipeline_http_error(exc) from exc
        return request.to_dict()

    @router.post("/{run_id}/record")
    def record_endpoint(run_id: str, body: RecordRequest):
        run_dir = _resolve_run_dir(body.workspace_path, run_id)
        try:
            outcome = _transactions.record(run_dir, body.stage, body.result)
        except PipelineError as exc:
            raise _pipeline_http_error(exc) from exc
        return outcome.to_dict()

    @router.post("/{run_id}/run")
    def run_stage_endpoint(run_id: str, body: StageRequest):
        run_dir = _resolve_run_dir(body.workspace_path, run_id)
        try:
            return _commands.run_stage(run_dir, body.stage)
        except PipelineError as exc:
            raise _pipeline_http_error(exc) from exc

    @router.post("/{run_id}/auto")
    async def auto_run_endpoint(run_id: str, body: AutoRunRequest):
        """LLM/命令步骤自动执行：next_step 驱动，最多 max_steps 步。"""
        run_dir = _resolve_run_dir(body.workspace_path, run_id)
        if body.max_steps < 1 or body.max_steps > MAX_AUTO_STEPS:
            raise HTTPException(
                status_code=400,
                detail=f"max_steps 需在 1-{MAX_AUTO_STEPS} 之间",
            )
        client = llm_provider() if llm_provider is not None else None
        if client is None:
            raise HTTPException(status_code=503, detail="未配置可用的 LLM 模型")

        async def _call(messages):
            response = await client.chat(messages=messages)
            return getattr(response, "content", "") or ""

        try:
            return await run_auto(run_dir, _call, max_steps=body.max_steps)
        except PipelineError as exc:
            raise _pipeline_http_error(exc) from exc

    @router.post("/{run_id}/validate")
    def validate_endpoint(run_id: str, body: StageRequest):
        run_dir = _resolve_run_dir(body.workspace_path, run_id)
        try:
            report = _validators.run_validators(run_dir, body.stage)
        except PipelineError as exc:
            raise _pipeline_http_error(exc) from exc
        return report.to_dict()

    @router.post("/{run_id}/passport")
    def passport_endpoint(run_id: str, body: PassportRequest):
        run_dir = _resolve_run_dir(body.workspace_path, run_id)
        run = _load_run_or_404(run_dir)
        try:
            manifest = export_passport(run, make_zip=body.make_zip)
        except Exception as exc:  # noqa: BLE001 — 护照失败统一 500
            logger.exception("passport export failed: run_id=%s", run_id)
            raise HTTPException(
                status_code=500, detail=f"护照生成失败: {exc}"
            ) from exc
        return manifest

    @router.post("/{run_id}/prisma/screen")
    def prisma_screen_endpoint(run_id: str, body: PrismaScreenRequest):
        run_dir = _resolve_run_dir(body.workspace_path, run_id)
        run = _load_run_or_404(run_dir)
        papers = list_papers(run)
        if not papers:
            raise HTTPException(
                status_code=409,
                detail="文献池为空：先完成检索阶段（search）后再运行 PRISMA 筛查",
            )
        criteria_raw = (
            {
                "include_keywords": body.criteria.include_keywords,
                "exclude_keywords": body.criteria.exclude_keywords,
                "min_year": body.criteria.min_year,
                "max_year": body.criteria.max_year,
            }
            if body.criteria is not None
            else {}
        )
        criteria = ScreeningCriteria.from_dict(criteria_raw)
        overrides = [
            OverrideDecision(
                paper_key=item.paper_key,
                decision=item.decision.strip().lower(),
                reason=item.reason,
            )
            for item in body.overrides
        ]
        try:
            report = screen_papers(papers, criteria, overrides)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        persist_report(run_dir, report)
        return report

    @router.get("/{run_id}/prisma")
    def prisma_get_endpoint(run_id: str, workspace_path: str = Query(...)):
        run_dir = _resolve_run_dir(workspace_path, run_id)
        try:
            report = load_report(run_dir)
        except ValueError as exc:
            raise HTTPException(
                status_code=409, detail=f"筛查报告损坏: {exc}"
            ) from exc
        if report is None:
            raise HTTPException(status_code=404, detail="尚未运行 PRISMA 筛查")
        return report

    @router.post("/{run_id}/prisma/decisions")
    def prisma_decide_endpoint(run_id: str, body: PrismaDecisionRequest):
        run_dir = _resolve_run_dir(body.workspace_path, run_id)
        run = _load_run_or_404(run_dir)
        try:
            previous = load_report(run_dir)
        except ValueError as exc:
            raise HTTPException(
                status_code=409, detail=f"筛查报告损坏: {exc}"
            ) from exc
        if previous is None:
            raise HTTPException(
                status_code=409, detail="尚未运行 PRISMA 筛查，无法记录人工决策"
            )
        criteria = ScreeningCriteria.from_dict(previous.get("criteria"))
        merged: Dict[str, Dict[str, Any]] = {}
        for item in previous.get("overrides") or []:
            if isinstance(item, dict) and item.get("paper_key"):
                merged[str(item["paper_key"])] = item
        for item in body.decisions:
            key = item.paper_key.strip()
            if not key:
                continue
            merged[key] = {
                "paper_key": key,
                "decision": item.decision.strip().lower(),
                "reason": item.reason,
            }
        overrides = [OverrideDecision.from_dict(row) for row in merged.values()]
        try:
            report = screen_papers(list_papers(run), criteria, overrides)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        persist_report(run_dir, report)
        return report

    @router.post("/{run_id}/prisma/dual")
    def prisma_dual_endpoint(run_id: str, body: PrismaDualScreenRequest):
        """双人盲筛：一致定案 / 分歧待裁定 + 信度三报 + QC 样本 + near-miss。"""
        run_dir = _resolve_run_dir(body.workspace_path, run_id)
        run = _load_run_or_404(run_dir)
        papers = list_papers(run)
        if not papers:
            raise HTTPException(
                status_code=409,
                detail="文献池为空：先完成检索阶段（search）后再运行双人盲筛",
            )
        criteria_raw = (
            {
                "include_keywords": body.criteria.include_keywords,
                "exclude_keywords": body.criteria.exclude_keywords,
                "min_year": body.criteria.min_year,
                "max_year": body.criteria.max_year,
            }
            if body.criteria is not None
            else {}
        )
        criteria = ScreeningCriteria.from_dict(criteria_raw)
        decisions_a: List[Dict[str, Any]] = [
            {
                "paper_key": item.paper_key,
                "decision": item.decision,
                "reason": item.reason,
            }
            for item in body.decisions_a
        ]
        if not decisions_a:
            base = screen_papers(papers, criteria, [])
            for item in base["items"]:
                if item["decision"] in ("include", "exclude"):
                    decisions_a.append(
                        {
                            "paper_key": item["paper_key"],
                            "decision": item["decision"],
                            "reason": item["reason"],
                        }
                    )
                elif item["decision"] == "duplicate":
                    decisions_a.append(
                        {
                            "paper_key": item["paper_key"],
                            "decision": "exclude",
                            "reason": "duplicate",
                        }
                    )
        decisions_b: List[Dict[str, Any]] = [
            {
                "paper_key": item.paper_key,
                "decision": item.decision,
                "reason": item.reason,
            }
            for item in body.decisions_b
        ]
        if not decisions_b:
            raise HTTPException(
                status_code=400,
                detail="decisions_b 不能为空：第二筛决策需独立提供（调用方 / LLM）",
            )
        overrides = [
            OverrideDecision(
                paper_key=item.paper_key,
                decision=item.decision.strip().lower(),
                reason=item.reason,
            )
            for item in body.overrides
        ]
        try:
            report = build_dual_report(
                papers,
                criteria,
                decisions_a,
                decisions_b,
                overrides=overrides,
                qc_size=body.qc_size,
                seed=body.seed,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        write_json(run_dir / DUAL_FILE, report)
        return report

    return router


# ── 路径解析与校验 ────────────────────────────────────────────


def _resolve_workspace(raw: str) -> Path:
    if not raw or not raw.strip():
        raise HTTPException(status_code=400, detail="workspace_path 必填")
    try:
        resolved = Path(raw).expanduser().resolve(strict=True)
    except OSError as exc:
        raise HTTPException(
            status_code=400, detail=f"workspace_path 无效: {exc}"
        ) from exc
    if not resolved.is_dir():
        raise HTTPException(status_code=400, detail="workspace_path 不是目录")
    return resolved


def _run_root(workspace: Path) -> Path:
    return workspace.joinpath(*_RUNS_SUBDIR)


def _resolve_run_dir(workspace_path: str, run_id: str) -> Path:
    workspace = _resolve_workspace(workspace_path)
    if not is_valid_run_id(run_id):
        raise HTTPException(status_code=400, detail=f"非法 run_id: {run_id}")
    root = _run_root(workspace)
    target = (root / run_id).resolve()
    try:
        target.relative_to(root.resolve())
    except ValueError as exc:
        raise HTTPException(
            status_code=400, detail=f"run_id 越界: {run_id}"
        ) from exc
    if not target.is_dir():
        raise HTTPException(status_code=404, detail=f"run 不存在: {run_id}")
    return target


def _load_run_or_404(run_dir: Path):
    try:
        return load_run(run_dir)
    except (ValueError, KeyError, TypeError, OSError) as exc:
        raise HTTPException(
            status_code=404, detail=f"run 元数据无效: {exc}"
        ) from exc


def _pipeline_http_error(exc: PipelineError) -> HTTPException:
    if exc.code == "invalid_run":
        status = 404
    elif exc.code == "run_locked":
        status = 409
    else:
        status = 400
    return HTTPException(status_code=status, detail=f"{exc.code}: {exc.message}")


def _updated_at(run: Any) -> str:
    """meta.json 的 mtime → UTC ISO-8601；缺失/读不到则回退 created_at。"""
    meta_path = Path(run.run_dir) / "meta.json"
    try:
        mtime = meta_path.stat().st_mtime
    except OSError:
        return run.created_at
    return datetime.fromtimestamp(
        mtime, timezone.utc,  # noqa: UP017 — py38 兼容
    ).isoformat()


def _available_site_ids() -> list:
    """当前可用站点 profile id（内置 < 用户 < 项目）。异常时返回空列表。"""
    try:
        return get_default_store().list_ids()
    except SiteProfileError:
        return []


def create_literature_sites_router() -> APIRouter:
    """站点 profile 列表（只读，供 UI 选择检索站点）。"""
    router = APIRouter(prefix="/api/v1/literature-sites", tags=["literature-sites"])

    @router.get("")
    def list_sites_endpoint():
        try:
            profiles = get_default_store().discover()
        except SiteProfileError:
            profiles = {}
        return {
            "sites": [
                {"id": profile.id, "name": profile.display_name}
                for profile in sorted(profiles.values(), key=lambda p: p.id)
            ]
        }

    return router


__all__ = [
    "AutoRunRequest",
    "CreateRunRequest",
    "PassportRequest",
    "RecordRequest",
    "ScopeRequest",
    "StageRequest",
    "create_literature_router",
    "create_literature_sites_router",
]
