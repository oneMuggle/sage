# ruff: noqa: UP006, UP007, UP035, UP045
"""research_pipeline 一等工具。

action = status | init | confirm | skip | advance | reopen | reset | artifacts | record_artifact

工具层只做参数解析 + 领域错误到 ``ToolResult`` 的映射；流水线语义
（checkpoint 确认 / 阶段转换 / 产物 handoff 白名单）全部由
``backend.research_pipeline`` 提供。数据面与 REST 路由共用同一 SQLite
仓储（``PipelineStateRepository`` / ``PipelineArtifactRepository``），
智能体在对话里推进的状态，工作区刷新后即时可见。

导入方向单向：``backend.tools`` 可依赖 ``backend.research_pipeline``，
反之不允许。
"""
from __future__ import annotations

from typing import Any, Callable, Dict, Optional

from backend.domain.risk import RiskClass
from backend.research_pipeline.artifacts import PipelineArtifactRepository
from backend.research_pipeline.checkpoints import (
    CheckpointError,
    advance_pipeline,
    confirm_stage_checkpoint,
    find_current_checkpoint,
    init_pipeline,
    reopen_stage,
    skip_stage_checkpoint,
)
from backend.research_pipeline.handoff import validate_stage_kind
from backend.research_pipeline.models import PipelineStage, PipelineState
from backend.research_pipeline.pipeline_state_machine import (
    InvalidPipelineTransition,
    get_next_stage,
)
from backend.research_pipeline.store import PipelineStateRepository

from .base import BaseTool, ToolResult, ToolSchema

_ACTIONS = (
    "status",
    "init",
    "confirm",
    "skip",
    "advance",
    "reopen",
    "reset",
    "artifacts",
    "record_artifact",
)


class _NotInitializedError(Exception):
    """流水线尚未初始化（各写动作的前置失败）。"""


def _default_db() -> Any:
    from backend.data.database import get_database

    return get_database()


def _default_project_id() -> Optional[str]:
    from backend.services.virtual_fs import current_project_id

    return current_project_id()


class ResearchPipelineTool(BaseTool):
    """科研流水线一等工具（confirm/skip/advance 会改写流水线状态）。"""

    risk = RiskClass.WRITE_LOCAL

    def __init__(
        self,
        policy: Optional[Any] = None,
        db_getter: Optional[Callable[[], Any]] = None,
        project_id_getter: Optional[Callable[[], Optional[str]]] = None,
    ) -> None:
        super().__init__(policy=policy)
        self._db_getter = db_getter or _default_db
        self._project_id_getter = project_id_getter or _default_project_id

    def _build_schema(self) -> ToolSchema:
        stages = [stage.value for stage in PipelineStage]
        return ToolSchema(
            name="research_pipeline",
            description=(
                "科研流水线一等工具（9 阶段：选题→文献→规划→写作→完整性→审稿→"
                "修订→终检→终稿）。status/init/artifacts 查询类；confirm/skip/"
                "advance/reopen/reset 修改状态 —— confirm/skip/reopen/reset 代表用户决策，"
                "仅在用户明确要求时调用（reopen 只能回退到已到达阶段；reset 重置整个流水线）。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": list(_ACTIONS)},
                    "project_id": {
                        "type": "string",
                        "description": "缺省时取当前会话绑定的项目",
                    },
                    "checkpoint_id": {"type": "string"},
                    "target_stage": {"type": "string", "enum": stages},
                    "start_stage": {"type": "string", "enum": stages},
                    "decision": {"type": "string"},
                    "note": {"type": "string"},
                    "reason": {"type": "string"},
                    "stage": {"type": "string", "enum": stages},
                    "kind": {"type": "string"},
                    "path": {"type": "string"},
                    "sha256": {"type": "string"},
                    "metadata": {"type": "object"},
                    "integrity_passed": {"type": "boolean"},
                },
                "required": ["action"],
            },
        )

    def execute(self, **kwargs: Any) -> ToolResult:  # noqa: PLR0911
        action = str(kwargs.get("action", ""))
        if action not in _ACTIONS:
            return ToolResult(success=False, error=f"未知 action: {action!r}")

        explicit_project = str(kwargs.get("project_id") or "").strip()
        session_project = self._project_id_getter() or ""
        if explicit_project and session_project and explicit_project != session_project:
            return ToolResult(
                success=False,
                error=(
                    "project_scope_violation: 显式 project_id 与当前会话绑定项目不一致"
                    f"（{explicit_project} != {session_project}）"
                ),
            )
        project_id = explicit_project or session_project
        if not project_id:
            return ToolResult(
                success=False,
                error="project_id_unavailable: 未指定 project_id 且当前会话未绑定项目",
            )

        try:
            db = self._db_getter()
            state_repo = PipelineStateRepository(db)
            state_repo.ensure_schema()

            if action == "status":
                return self._do_status(state_repo, project_id)
            if action == "init":
                return self._do_init(state_repo, project_id, kwargs)
            if action == "confirm":
                return self._do_confirm(state_repo, project_id, kwargs)
            if action == "skip":
                return self._do_skip(state_repo, project_id, kwargs)
            if action == "advance":
                return self._do_advance(state_repo, project_id, kwargs)
            if action == "reopen":
                return self._do_reopen(state_repo, project_id, kwargs)
            if action == "reset":
                return self._do_reset(state_repo, project_id, kwargs)
            if action == "artifacts":
                return self._do_artifacts(db, state_repo, project_id, kwargs)
            return self._do_record_artifact(db, state_repo, project_id, kwargs)
        except _NotInitializedError as exc:
            return ToolResult(success=False, error=f"not_initialized: {exc}")
        except CheckpointError as exc:
            return ToolResult(success=False, error=f"checkpoint_error: {exc}")
        except InvalidPipelineTransition as exc:
            return ToolResult(success=False, error=f"invalid_transition: {exc}")
        except ValueError as exc:
            return ToolResult(success=False, error=f"invalid_argument: {exc}")
        except Exception as exc:  # noqa: BLE001 — 工具错误必须转成 ToolResult 形状
            return ToolResult(success=False, error=f"unexpected: {exc}")

    # ── 帮助函数 ─────────────────────────────────────────────

    @staticmethod
    def _parse_stage(raw: str) -> PipelineStage:
        try:
            return PipelineStage(raw)
        except ValueError as exc:
            raise ValueError(f"未知流水线阶段: {raw}") from exc

    @staticmethod
    def _state_content(state: PipelineState) -> Dict[str, Any]:
        data = state.to_dict()
        try:
            data["next_stage_hint"] = get_next_stage(state.current_stage).value
        except InvalidPipelineTransition:
            data["next_stage_hint"] = None
        return data

    @staticmethod
    def _require_state(
        repo: PipelineStateRepository, project_id: str
    ) -> PipelineState:
        state = repo.get(project_id)
        if state is None:
            raise _NotInitializedError(
                f"流水线未初始化: {project_id}（先调用 action=init）"
            )
        return state

    # ── 各 action ────────────────────────────────────────────

    def _do_status(
        self, repo: PipelineStateRepository, project_id: str
    ) -> ToolResult:
        state = repo.get(project_id)
        if state is None:
            return ToolResult(
                success=True,
                content={"initialized": False, "project_id": project_id},
            )
        current = find_current_checkpoint(state)
        return ToolResult(
            success=True,
            content={
                "initialized": True,
                "project_id": project_id,
                "state": self._state_content(state),
                "current_checkpoint": current.to_dict() if current else None,
            },
        )

    def _do_init(
        self,
        repo: PipelineStateRepository,
        project_id: str,
        kwargs: Dict[str, Any],
    ) -> ToolResult:
        start = self._parse_stage(str(kwargs.get("start_stage") or "ideation"))
        created = {"value": False}

        def _apply(state: Optional[PipelineState]) -> PipelineState:
            if state is not None:
                return state  # 幂等：不覆盖并发写入的新状态
            created["value"] = True
            return init_pipeline(project_id=project_id, start_stage=start)

        final = repo.mutate(project_id, _apply)
        return ToolResult(
            success=True,
            content={"created": created["value"], "state": self._state_content(final)},
        )

    def _do_confirm(
        self,
        repo: PipelineStateRepository,
        project_id: str,
        kwargs: Dict[str, Any],
    ) -> ToolResult:
        checkpoint_id = str(kwargs.get("checkpoint_id") or "").strip()
        if not checkpoint_id:
            return ToolResult(success=False, error="checkpoint_id 必填")
        decision = kwargs.get("decision")
        note = kwargs.get("note")

        def _apply(state: Optional[PipelineState]) -> PipelineState:
            if state is None:
                raise _NotInitializedError(
                    f"流水线未初始化: {project_id}（先调用 action=init）"
                )
            return confirm_stage_checkpoint(
                state,
                checkpoint_id,
                decision=str(decision) if decision is not None else None,
                note=str(note) if note is not None else None,
            )

        updated = repo.mutate(project_id, _apply)
        return ToolResult(success=True, content={"state": self._state_content(updated)})

    def _do_skip(
        self,
        repo: PipelineStateRepository,
        project_id: str,
        kwargs: Dict[str, Any],
    ) -> ToolResult:
        checkpoint_id = str(kwargs.get("checkpoint_id") or "").strip()
        if not checkpoint_id:
            return ToolResult(success=False, error="checkpoint_id 必填")
        reason = str(kwargs.get("reason") or "")

        def _apply(state: Optional[PipelineState]) -> PipelineState:
            if state is None:
                raise _NotInitializedError(
                    f"流水线未初始化: {project_id}（先调用 action=init）"
                )
            return skip_stage_checkpoint(state, checkpoint_id, reason=reason)

        updated = repo.mutate(project_id, _apply)
        return ToolResult(success=True, content={"state": self._state_content(updated)})

    def _do_reopen(
        self,
        repo: PipelineStateRepository,
        project_id: str,
        kwargs: Dict[str, Any],
    ) -> ToolResult:
        target_raw = str(kwargs.get("target_stage") or "").strip()
        if not target_raw:
            return ToolResult(
                success=False, error="invalid_argument: reopen 需要 target_stage"
            )
        target = self._parse_stage(target_raw)
        reason = kwargs.get("reason")

        def _apply(state: Optional[PipelineState]) -> PipelineState:
            if state is None:
                raise _NotInitializedError(
                    f"流水线未初始化: {project_id}（先调用 action=init）"
                )
            return reopen_stage(state, target, reason=str(reason) if reason else None)

        updated = repo.mutate(project_id, _apply)
        return ToolResult(success=True, content={"state": self._state_content(updated)})

    def _do_reset(
        self,
        repo: PipelineStateRepository,
        project_id: str,
        kwargs: Dict[str, Any],
    ) -> ToolResult:
        start_raw = kwargs.get("start_stage")
        start = self._parse_stage(str(start_raw)) if start_raw else PipelineStage.IDEATION

        def _apply(state: Optional[PipelineState]) -> PipelineState:
            if state is None:
                raise _NotInitializedError(
                    f"流水线未初始化: {project_id}（先调用 action=init）"
                )
            return init_pipeline(project_id=project_id, start_stage=start)

        updated = repo.mutate(project_id, _apply, replace_checkpoints=True)
        return ToolResult(success=True, content={"state": self._state_content(updated)})

    def _do_advance(
        self,
        repo: PipelineStateRepository,
        project_id: str,
        kwargs: Dict[str, Any],
    ) -> ToolResult:
        integrity = kwargs.get("integrity_passed")
        if integrity is not None and not isinstance(integrity, bool):
            return ToolResult(
                success=False,
                error="invalid_argument: integrity_passed 必须是布尔值",
            )
        target_raw = kwargs.get("target_stage")
        target = self._parse_stage(str(target_raw)) if target_raw else None

        def _apply(state: Optional[PipelineState]) -> PipelineState:
            if state is None:
                raise _NotInitializedError(
                    f"流水线未初始化: {project_id}（先调用 action=init）"
                )
            current_cp = find_current_checkpoint(state)
            decision = kwargs.get("decision") or (
                current_cp.user_decision if current_cp else None
            )
            resolved = target or get_next_stage(
                state.current_stage,
                decision=str(decision) if decision is not None else None,
                integrity_passed=integrity,
            )
            return advance_pipeline(state, resolved)

        updated = repo.mutate(project_id, _apply)
        return ToolResult(success=True, content={"state": self._state_content(updated)})

    def _do_artifacts(
        self,
        db: Any,
        repo: PipelineStateRepository,
        project_id: str,
        kwargs: Dict[str, Any],
    ) -> ToolResult:
        self._require_state(repo, project_id)
        stage: Optional[str] = None
        if kwargs.get("stage"):
            stage = self._parse_stage(str(kwargs["stage"])).value
        artifact_repo = PipelineArtifactRepository(db)
        artifact_repo.ensure_schema()
        records = artifact_repo.list(project_id, stage=stage)
        return ToolResult(
            success=True,
            content={"artifacts": [record.to_dict() for record in records]},
        )

    def _do_record_artifact(
        self,
        db: Any,
        repo: PipelineStateRepository,
        project_id: str,
        kwargs: Dict[str, Any],
    ) -> ToolResult:
        self._require_state(repo, project_id)
        stage_raw = str(kwargs.get("stage") or "")
        kind = str(kwargs.get("kind") or "")
        if not stage_raw or not kind:
            return ToolResult(success=False, error="stage 与 kind 必填")
        stage = validate_stage_kind(stage_raw, kind)
        artifact_repo = PipelineArtifactRepository(db)
        artifact_repo.ensure_schema()
        metadata = kwargs.get("metadata")
        record = artifact_repo.record(
            project_id=project_id,
            stage=stage.value,
            kind=kind,
            path=(str(kwargs["path"]) if kwargs.get("path") else None),
            sha256=(str(kwargs["sha256"]) if kwargs.get("sha256") else None),
            metadata=(metadata if isinstance(metadata, dict) else {}),
        )
        return ToolResult(success=True, content={"artifact": record.to_dict()})
