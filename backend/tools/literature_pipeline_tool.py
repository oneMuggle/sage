# ruff: noqa: UP006, UP007, UP035, UP045
"""literature_pipeline 一等工具。

action = create | next | prepare | record | run | validate | status | list

工具层只做参数校验 + 领域错误到 ``ToolResult`` 的映射；所有流水线语义
（导航 / 事务 / 确定性阶段 / 校验）由 ``backend.literature.pipeline``
提供。导入方向单向：``backend.tools`` 可依赖 ``backend.literature``，
反之不允许。
"""
from __future__ import annotations

import datetime
from pathlib import Path
from typing import Any, Dict, Optional

from backend.domain.risk import RiskClass
from backend.literature.pipeline import (
    commands as _commands,
    navigator as _navigator,
    recovery as _recovery,
    transactions as _transactions,
    validators as _validators,
)
from backend.literature.pipeline.step_models import PipelineError
from backend.literature.run_store import (
    create_run as _create_run,
    list_runs,
    load_run,
    run_status,
)

from .base import BaseTool, ToolResult, ToolSchema

_ACTIONS = (
    "create",
    "next",
    "prepare",
    "record",
    "run",
    "validate",
    "status",
    "list",
)

#: create 时同一秒内 run_id 撞目录的重试次数（含首次尝试）。
_CREATE_MAX_ATTEMPTS = 10


class LiteraturePipelineTool(BaseTool):
    """文献调研流水线内核的一等工具（整面为写面：create / record 会落盘）。"""

    risk = RiskClass.WRITE_LOCAL

    def _build_schema(self) -> ToolSchema:
        return ToolSchema(
            name="literature_pipeline",
            description=(
                "文献调研流水线一等工具。"
                "action ∈ {create, next, prepare, record, run, validate, status, list}。"
                "payload 承载 action 所需字段（topic/site_id/stage/result/query）。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": list(_ACTIONS),
                    },
                    "run_id": {"type": "string"},
                    "payload": {
                        "type": "object",
                        "properties": {
                            "topic": {"type": "string"},
                            "site_id": {"type": "string"},
                            "stage": {"type": "string"},
                            "result": {"type": "object"},
                            "query": {"type": "string"},
                        },
                    },
                },
                "required": ["action"],
            },
        )

    def execute(self, **kwargs: Any) -> ToolResult:  # noqa: PLR0911 — 每个 action 一条早退
        action = str(kwargs.get("action", ""))
        if action not in _ACTIONS:
            return ToolResult(success=False, error=f"未知 action: {action!r}")
        root_str = self._policy.workspace_root
        if not root_str:
            return ToolResult(
                success=False,
                error="workspace_unavailable: 未绑定工作区，无法定位运行目录",
            )

        try:
            if action == "create":
                return self._do_create(kwargs)
            if action == "next":
                return self._do_next(kwargs)
            if action == "prepare":
                return self._do_prepare(kwargs)
            if action == "record":
                return self._do_record(kwargs)
            if action == "run":
                return self._do_run(kwargs)
            if action == "validate":
                return self._do_validate(kwargs)
            if action == "status":
                return self._do_status(kwargs)
            return self._do_list(kwargs)
        except PipelineError as e:
            return ToolResult(success=False, error=f"pipeline_error:{e.code}: {e.message}")
        except Exception as e:  # noqa: BLE001 — 工具错误必须转成 ToolResult 形状
            return ToolResult(success=False, error=f"unexpected: {e}")

    # ── 路径解析 ─────────────────────────────────────────────

    def _run_root(self) -> Path:
        return Path(self._policy.workspace_root) / ".sage" / "literature_runs"

    def _resolve_run_dir(self, run_id: str) -> Path:
        """把 run_id 解析为 run 目录；只做越界校验，不建目录。"""
        root = self._run_root()
        target = (root / run_id).resolve()
        try:
            target.relative_to(root.resolve())
        except ValueError:
            raise PipelineError("path_escape", f"run_id 越界: {run_id}")
        return target

    @staticmethod
    def _payload(kwargs: Dict[str, Any]) -> Dict[str, Any]:
        raw = kwargs.get("payload") or {}
        return raw if isinstance(raw, dict) else {}

    @staticmethod
    def _run_id(kwargs: Dict[str, Any]) -> str:
        return str(kwargs.get("run_id") or "")

    # ── 各 action ────────────────────────────────────────────

    def _do_create(self, kwargs: Dict[str, Any]) -> ToolResult:
        payload = self._payload(kwargs)
        topic = str(payload.get("topic", "")).strip()
        site_id = str(payload.get("site_id", "xueshu789")).strip() or "xueshu789"
        if not topic:
            return ToolResult(success=False, error="payload.topic 必填")
        root = self._run_root()
        root.mkdir(parents=True, exist_ok=True)

        # create_run 默认 run_id 是秒级，同一秒内第二个 run 会撞目录；
        # 撞目录后改用 -2 / -3 … 后缀重试（_RUN_ID_RE 允许这些字符）。
        base = datetime.datetime.now(datetime.timezone.utc).strftime(  # noqa: UP017
            "%Y%m%d-%H%M%S"
        )
        run = None
        for attempt in range(1, _CREATE_MAX_ATTEMPTS + 1):
            candidate = base if attempt == 1 else f"{base}-{attempt}"
            try:
                run = _create_run(root, topic=topic, site_id=site_id, run_id=candidate)
                break
            except ValueError as exc:
                if "运行目录已存在" not in str(exc):
                    raise PipelineError("create_failed", str(exc)) from exc
        if run is None:
            return ToolResult(
                success=False,
                error="create_failed: 无法分配 run_id（目录持续冲突）",
            )
        return ToolResult(success=True, content={
            "run_id": run.run_id,
            "run_dir": str(run.run_dir),
            "contract_version": 1,
        })

    def _do_next(self, kwargs: Dict[str, Any]) -> ToolResult:
        run_id = self._run_id(kwargs)
        if not run_id:
            return ToolResult(success=False, error="run_id 必填")
        rd = self._resolve_run_dir(run_id)
        query: Optional[str] = self._payload(kwargs).get("query")  # type: ignore[assignment]
        if query is not None:
            query = str(query)
        step = _navigator.next_step(rd, query=query)
        return ToolResult(success=True, content=step.to_dict())

    def _do_prepare(self, kwargs: Dict[str, Any]) -> ToolResult:
        run_id = self._run_id(kwargs)
        payload = self._payload(kwargs)
        stage = str(payload.get("stage") or "")
        if not run_id or not stage:
            return ToolResult(success=False, error="run_id 与 payload.stage 必填")
        rd = self._resolve_run_dir(run_id)
        req = _transactions.prepare(rd, stage)
        return ToolResult(success=True, content=req.to_dict())

    def _do_record(self, kwargs: Dict[str, Any]) -> ToolResult:
        run_id = self._run_id(kwargs)
        payload = self._payload(kwargs)
        stage = str(payload.get("stage") or "")
        result = payload.get("result")
        if not run_id or not stage or not isinstance(result, dict):
            return ToolResult(
                success=False,
                error="run_id/payload.stage/payload.result 必填",
            )
        rd = self._resolve_run_dir(run_id)
        outcome = _transactions.record(rd, stage, result)
        return ToolResult(success=True, content=outcome.to_dict())

    def _do_run(self, kwargs: Dict[str, Any]) -> ToolResult:
        run_id = self._run_id(kwargs)
        payload = self._payload(kwargs)
        stage = str(payload.get("stage") or "")
        if not run_id or not stage:
            return ToolResult(success=False, error="run_id 与 payload.stage 必填")
        rd = self._resolve_run_dir(run_id)
        return ToolResult(success=True, content=_commands.run_stage(rd, stage))

    def _do_validate(self, kwargs: Dict[str, Any]) -> ToolResult:
        run_id = self._run_id(kwargs)
        payload = self._payload(kwargs)
        stage = str(payload.get("stage") or "")
        if not run_id or not stage:
            return ToolResult(success=False, error="run_id 与 payload.stage 必填")
        rd = self._resolve_run_dir(run_id)
        report = _validators.run_validators(rd, stage)
        return ToolResult(success=True, content=report.to_dict())

    def _do_status(self, kwargs: Dict[str, Any]) -> ToolResult:
        run_id = self._run_id(kwargs)
        if not run_id:
            return ToolResult(success=False, error="run_id 必填")
        rd = self._resolve_run_dir(run_id)
        try:
            run = load_run(rd)
        except (ValueError, KeyError, TypeError, OSError) as exc:
            raise PipelineError("invalid_run", f"meta.json 无效: {exc}") from exc
        return ToolResult(success=True, content={
            "run_id": run.run_id,
            "topic": run.topic,
            "status": run.status,
            "created_at": run.created_at,
            "run_status": run_status(run),
            "recovery": _recovery.load_state(rd),
        })

    def _do_list(self, kwargs: Dict[str, Any]) -> ToolResult:
        root = self._run_root()
        if not root.is_dir():
            return ToolResult(success=True, content={"runs": [], "skipped": 0})
        runs, skipped = list_runs(root)
        rows = []
        for run in runs:
            updated_at = self._updated_at(run)
            rows.append({
                "run_id": run.run_id,
                "topic": run.topic,
                "status": run.status,
                "created_at": run.created_at,
                "updated_at": updated_at,
            })
        # 续跑语义：最近有活动的排前面；同一 mtime 用 created_at 稳定排序。
        rows.sort(key=lambda row: (row["updated_at"], row["created_at"]), reverse=True)
        return ToolResult(success=True, content={"runs": rows, "skipped": skipped})

    @staticmethod
    def _updated_at(run: Any) -> str:
        """meta.json 的 mtime → UTC ISO-8601；缺失/读不到则回退 created_at。"""
        meta_path = Path(run.run_dir) / "meta.json"
        try:
            mtime = meta_path.stat().st_mtime
        except OSError:
            return run.created_at
        return datetime.datetime.fromtimestamp(
            mtime, datetime.timezone.utc,  # noqa: UP017 — py38 兼容
        ).isoformat()
