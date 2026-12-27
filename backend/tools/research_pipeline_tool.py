# ruff: noqa: UP006, UP007, UP035, UP045
"""research_pipeline 一等工具。

action = status | init | confirm | skip | advance | reopen | reset | artifacts
       | record_artifact | integrity_check | citation_check | peer_review | outline
       | fact_check

工具层只做参数解析 + 领域错误到 ``ToolResult`` 的映射；流水线语义
（checkpoint 确认 / 阶段转换 / 产物 handoff 白名单）全部由
``backend.research_pipeline`` 提供。数据面与 REST 路由共用同一 SQLite
仓储（``PipelineStateRepository`` / ``PipelineArtifactRepository``），
智能体在对话里推进的状态，工作区刷新后即时可见。

单环节 action（integrity_check / citation_check / peer_review / outline /
fact_check）不要求流水线已初始化，也不改写流水线状态；文献池取项目最新护照
（缺失 fail-open）。同步 ``execute`` 内用 ``asyncio.run`` 桥接异步领域调用
（沿用 ``decompose_tasks_tool`` 先例）。

导入方向单向：``backend.tools`` 可依赖 ``backend.research_pipeline``，
反之不允许。
"""
from __future__ import annotations

import asyncio
import threading
import uuid
from typing import Any, Callable, Dict, List, Optional, Tuple

from backend.domain.risk import RiskClass
from backend.literature.run_store import read_jsonl
from backend.research_pipeline.artifacts import (
    PipelineArtifactRepository,
    latest_passport_dir,
)
from backend.research_pipeline.checkpoints import (
    CheckpointError,
    advance_pipeline,
    complete_pipeline,
    confirm_stage_checkpoint,
    find_current_checkpoint,
    init_pipeline,
    jump_to_stage,
    reopen_stage,
    skip_stage_checkpoint,
)
from backend.research_pipeline.entry_suggestion import build_entry_suggestion
from backend.research_pipeline.handoff import validate_stage_kind
from backend.research_pipeline.integrity_modes import run_all_modes
from backend.research_pipeline.models import PipelineStage, PipelineState
from backend.research_pipeline.pipeline_state_machine import (
    InvalidPipelineTransition,
    get_next_stage,
)
from backend.research_pipeline.store import PipelineStateRepository
from backend.research_writing.references import check_draft_citations

from .base import BaseTool, ToolResult, ToolSchema


def _run_async(coro: Any) -> Any:
    """同步 execute 内执行协程：WRITE_LOCAL 工具会被 agent 直接在事件循环内
    同步调用，此时裸 asyncio.run 会抛 RuntimeError；检测到运行中循环时换到
    独立线程执行（沿用 parse_document_tool / wiki_tool 的桥接模式）。"""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    box: List[Any] = []
    errors: List[BaseException] = []

    def _runner() -> None:
        loop = asyncio.new_event_loop()
        try:
            box.append(loop.run_until_complete(coro))
        except BaseException as exc:  # noqa: BLE001 — 原样回抛给调用方
            errors.append(exc)
        finally:
            loop.close()

    thread = threading.Thread(target=_runner, name="research-pipeline-bridge")
    thread.start()
    thread.join()
    if errors:
        raise errors[0]
    return box[0]

_ACTIONS = (
    "status",
    "init",
    "confirm",
    "skip",
    "advance",
    "reopen",
    "jump",
    "complete",
    "entry_suggestion",
    "reset",
    "artifacts",
    "record_artifact",
    "integrity_check",
    "citation_check",
    "peer_review",
    "outline",
    "fact_check",
)


class _NotInitializedError(Exception):
    """流水线尚未初始化（各写动作的前置失败）。"""


def _default_db() -> Any:
    from backend.data.database import get_database

    return get_database()


def _default_project_id() -> Optional[str]:
    from backend.services.virtual_fs import current_project_id

    return current_project_id()


def _default_llm() -> Any:
    from backend.orchestration.llm_factory import build_llm_client_from_settings

    return build_llm_client_from_settings()


class ResearchPipelineTool(BaseTool):
    """科研流水线一等工具（confirm/skip/advance 会改写流水线状态）。"""

    risk = RiskClass.WRITE_LOCAL

    def __init__(
        self,
        policy: Optional[Any] = None,
        db_getter: Optional[Callable[[], Any]] = None,
        project_id_getter: Optional[Callable[[], Optional[str]]] = None,
        llm_getter: Optional[Callable[[], Any]] = None,
    ) -> None:
        super().__init__(policy=policy)
        self._db_getter = db_getter or _default_db
        self._project_id_getter = project_id_getter or _default_project_id
        self._llm_getter = llm_getter or _default_llm

    def _build_schema(self) -> ToolSchema:
        stages = [stage.value for stage in PipelineStage]
        return ToolSchema(
            name="research_pipeline",
            description=(
                "科研流水线一等工具（9 阶段：选题→文献→规划→写作→完整性→审稿→"
                "修订→终检→终稿）。status/artifacts/entry_suggestion 查询类；confirm/skip/"
                "advance/reopen/jump/complete/reset 修改状态 —— confirm/skip/reopen/jump/"
                "complete/reset 代表用户决策，仅在用户明确要求时调用（reopen 只能回退到已到达"
                "阶段；jump 向前跳转换入口，强制阶段不可跳过、落点自动钳制；complete 阶段性"
                "收尾置 completed；reset 重置整个流水线）。entry_suggestion 按项目已有素材"
                "推荐起始阶段（只读，未初始化也可用）。"
                "单环节工具（不要求流水线已初始化，也不改写状态）：integrity_check"
                "（7 模式完整性检查，需 paper_content）、citation_check（引用检查，确定性）、"
                "peer_review（模拟审稿面板，需 paper_content）、outline（按研究问题生成大纲，"
                "需 research_question，可选 template_id）、fact_check（逐条 claim 对照文献池"
                "给出 supported/partially_supported/unsupported/unverifiable 判定，需 paper_content）。"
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
                    "paper_content": {
                        "type": "string",
                        "description": "单环节稿件内容（integrity_check / citation_check / peer_review）",
                    },
                    "paper_title": {"type": "string"},
                    "venue": {
                        "type": "string",
                        "description": "单环节 peer_review：目标期刊/会议（Journal-Fit 审稿人用）",
                    },
                    "style": {"type": "string", "enum": ["apa", "ieee"]},
                    "research_question": {
                        "type": "string",
                        "description": "单环节 outline 的研究问题",
                    },
                    "template_id": {"type": "string"},
                    "ground_with_passport": {"type": "boolean"},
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
            if action == "jump":
                return self._do_jump(state_repo, project_id, kwargs)
            if action == "complete":
                return self._do_complete(state_repo, project_id, kwargs)
            if action == "entry_suggestion":
                return self._do_entry_suggestion(db, state_repo, project_id)
            if action == "reset":
                return self._do_reset(state_repo, project_id, kwargs)
            if action == "artifacts":
                return self._do_artifacts(db, state_repo, project_id, kwargs)
            if action == "integrity_check":
                return self._do_integrity_check(db, project_id, kwargs)
            if action == "citation_check":
                return self._do_citation_check(db, project_id, kwargs)
            if action == "peer_review":
                return self._do_peer_review(db, project_id, kwargs)
            if action == "outline":
                return self._do_outline(db, project_id, kwargs)
            if action == "fact_check":
                return self._do_fact_check(db, project_id, kwargs)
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

    def _do_jump(
        self,
        repo: PipelineStateRepository,
        project_id: str,
        kwargs: Dict[str, Any],
    ) -> ToolResult:
        target_raw = str(kwargs.get("target_stage") or "").strip()
        if not target_raw:
            return ToolResult(
                success=False, error="invalid_argument: jump 需要 target_stage"
            )
        target = self._parse_stage(target_raw)
        reason = kwargs.get("reason")

        def _apply(state: Optional[PipelineState]) -> PipelineState:
            if state is None:
                raise _NotInitializedError(
                    f"流水线未初始化: {project_id}（先调用 action=init）"
                )
            return jump_to_stage(state, target, reason=str(reason) if reason else None)

        updated = repo.mutate(project_id, _apply)
        return ToolResult(success=True, content={"state": self._state_content(updated)})

    def _do_complete(
        self,
        repo: PipelineStateRepository,
        project_id: str,
        kwargs: Dict[str, Any],
    ) -> ToolResult:
        def _apply(state: Optional[PipelineState]) -> PipelineState:
            if state is None:
                raise _NotInitializedError(
                    f"流水线未初始化: {project_id}（先调用 action=init）"
                )
            return complete_pipeline(state)

        updated = repo.mutate(project_id, _apply)
        return ToolResult(success=True, content={"state": self._state_content(updated)})

    def _do_entry_suggestion(
        self,
        db: Any,
        repo: PipelineStateRepository,
        project_id: str,
    ) -> ToolResult:
        """按项目已有素材推荐起始阶段（只读；探测全部 fail-open）。"""
        state = repo.get(project_id)
        artifact_kinds: List[str] = []
        passport_paper_count = 0
        try:
            artifact_repo = PipelineArtifactRepository(db)
            artifact_repo.ensure_schema()
            records = artifact_repo.list(project_id)
            artifact_kinds = [record.kind for record in records]
            passport_dir = latest_passport_dir(records)
            if passport_dir is not None:
                papers = read_jsonl(passport_dir / "papers.jsonl")
                passport_paper_count = len(papers)
        except (OSError, ValueError):
            artifact_kinds = []
            passport_paper_count = 0
        outline_count = 0
        try:
            from backend.research_pipeline.outline_store import (
                PlanningOutlineRepository,
            )

            outline_repo = PlanningOutlineRepository(db)
            outline_repo.ensure_schema()
            outline = outline_repo.get(project_id)
            if outline:
                outline_count = len(outline.get("items") or [])
        except Exception:  # noqa: BLE001 — 探测 fail-open
            outline_count = 0
        writing_statuses: List[str] = []
        try:
            from backend.research_writing.store import WritingSessionRepository

            writing_repo = WritingSessionRepository(db)
            writing_repo.ensure_schema()
            writing_statuses = [
                session.status.value
                for session in writing_repo.list_sessions_by_workspace_id(project_id)
            ]
        except Exception:  # noqa: BLE001 — 探测 fail-open
            writing_statuses = []
        suggestion = build_entry_suggestion(
            project_id,
            initialized=state is not None,
            current_stage=state.current_stage if state else None,
            artifact_kinds=artifact_kinds,
            writing_statuses=writing_statuses,
            outline_count=outline_count,
            passport_paper_count=passport_paper_count,
        )
        return ToolResult(success=True, content=suggestion)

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

    # ── 单环节独立模式（不要求流水线已初始化，不改写流水线状态）──────────

    def _get_llm(self) -> Any:
        try:
            return self._llm_getter()
        except Exception as exc:  # noqa: BLE001 — 配置错误统一映射为 llm_unavailable
            raise RuntimeError(str(exc)) from exc

    def _llm_call(self) -> Callable[[str], Any]:
        llm = self._get_llm()
        if llm is None:
            raise RuntimeError("未配置可用的 LLM 模型")

        async def _call(prompt: str) -> str:
            response = await llm.chat(messages=[{"role": "user", "content": prompt}])
            return response.content

        return _call

    @staticmethod
    def _passport_rows(
        db: Any, project_id: str
    ) -> Tuple[Optional[Any], List[Dict[str, Any]]]:
        """项目最新护照目录与 papers.jsonl 行（无护照返回 (None, [])）。"""
        artifact_repo = PipelineArtifactRepository(db)
        artifact_repo.ensure_schema()
        dir_path = latest_passport_dir(
            artifact_repo.list(project_id, stage="literature")
        )
        if dir_path is None:
            return None, []
        try:
            rows = read_jsonl(dir_path / "papers.jsonl")
        except (OSError, ValueError):
            return dir_path, []
        return dir_path, [row for row in rows if isinstance(row, dict)]

    @staticmethod
    def _passport_paper_keys(
        dir_path: Optional[Any], rows: List[Dict[str, Any]]
    ) -> Optional[List[str]]:
        """护照存在 → key 列表（可空）；无护照 → None（跳过接地）。"""
        if dir_path is None:
            return None
        return [str(row["paper_key"]) for row in rows if row.get("paper_key")]

    def _do_integrity_check(
        self, db: Any, project_id: str, kwargs: Dict[str, Any]
    ) -> ToolResult:
        content = str(kwargs.get("paper_content") or "").strip()
        if not content:
            return ToolResult(
                success=False, error="invalid_argument: paper_content 必填"
            )
        paper_keys: Optional[List[str]] = None
        if kwargs.get("ground_with_passport", True) is not False:
            dir_path, rows = self._passport_rows(db, project_id)
            paper_keys = self._passport_paper_keys(dir_path, rows)
        try:
            llm_call = self._llm_call()
        except RuntimeError as exc:
            return ToolResult(success=False, error=f"llm_unavailable: {exc}")
        report = _run_async(
            run_all_modes(
                paper_content=content,
                stage=str(kwargs.get("stage") or ""),
                llm_judge=llm_call,
                paper_keys=paper_keys,
            )
        )
        return ToolResult(success=True, content={"report": report.to_dict()})

    def _do_citation_check(
        self, db: Any, project_id: str, kwargs: Dict[str, Any]
    ) -> ToolResult:
        draft = str(kwargs.get("paper_content") or "")
        if not draft.strip():
            return ToolResult(
                success=False, error="invalid_argument: paper_content 必填"
            )
        _, rows = self._passport_rows(db, project_id)
        result = check_draft_citations(draft, rows, kwargs.get("style") or "apa")
        return ToolResult(
            success=True,
            content={
                "checked": result.checked,
                "style": result.style,
                "paper_count": result.paper_count,
                "citation_count": result.citation_count,
                "cited_keys": list(result.cited_keys),
                "unknown_keys": list(result.unknown_keys),
                "uncited_keys": list(result.uncited_keys),
                "references": list(result.references),
            },
        )

    def _do_peer_review(
        self, db: Any, project_id: str, kwargs: Dict[str, Any]
    ) -> ToolResult:
        from backend.peer_review.reviewers import run_panel
        from backend.peer_review.synthesizer import synthesize

        content = str(kwargs.get("paper_content") or "").strip()
        if not content:
            return ToolResult(
                success=False, error="invalid_argument: paper_content 必填"
            )
        title = str(kwargs.get("paper_title") or "")
        venue = str(kwargs.get("venue") or "")
        paper_keys: Optional[List[str]] = None
        if kwargs.get("ground_with_passport", True) is not False:
            dir_path, rows = self._passport_rows(db, project_id)
            paper_keys = self._passport_paper_keys(dir_path, rows)
        try:
            llm_call = self._llm_call()
        except RuntimeError as exc:
            return ToolResult(success=False, error=f"llm_unavailable: {exc}")

        async def _run():
            reports = await run_panel(
                content, llm_call, paper_keys=paper_keys, venue=venue
            )
            report = await synthesize(
                project_id=project_id,
                paper_title=title,
                reports=reports,
                llm_call=llm_call,
            )
            return reports, report

        reports, report = _run_async(_run())
        data = report.to_dict()
        data["grounding"] = {
            "checked": paper_keys is not None,
            "paper_count": len(paper_keys or []),
            "unbound_count": sum(r.unbound_count for r in reports),
        }
        return ToolResult(success=True, content={"report": data})

    def _do_outline(
        self, db: Any, project_id: str, kwargs: Dict[str, Any]
    ) -> ToolResult:
        from backend.literature.pipeline_models import paper_record_from_dict
        from backend.literature.run_store import read_json
        from backend.research_ideation.models import RQBrief
        from backend.research_pipeline.outline_hint import planning_outline_hint
        from backend.research_writing.models import WritingSession, WritingSessionStatus
        from backend.research_writing.outline import OutlineArchitect
        from backend.research_writing.templates import get_template

        question = str(kwargs.get("research_question") or "").strip()
        if not question:
            return ToolResult(
                success=False, error="invalid_argument: research_question 必填"
            )
        template_id = str(kwargs.get("template_id") or "").strip() or None
        try:
            llm = self._get_llm()
            if llm is None:
                raise RuntimeError("未配置可用的 LLM 模型")
        except RuntimeError as exc:
            return ToolResult(success=False, error=f"llm_unavailable: {exc}")

        dir_path, rows = self._passport_rows(db, project_id)
        papers: List[Any] = []
        for row in rows:
            try:
                papers.append(paper_record_from_dict(row))
            except ValueError:
                continue
        claims: List[Dict[str, Any]] = []
        outline_hint: Optional[Dict[str, Any]] = None
        if dir_path is not None:
            claims_path = dir_path / "claims.jsonl"
            if claims_path.is_file():
                try:
                    claims = [
                        row for row in read_jsonl(claims_path) if isinstance(row, dict)
                    ]
                except (OSError, ValueError):
                    claims = []
            raw = read_json(dir_path / "outline.json", default=None)
            outline_hint = raw if isinstance(raw, dict) else None
        if outline_hint is None:  # P2-1 ④：护照无 hint 时回退规划大纲（fail-open）
            outline_hint = planning_outline_hint(db, project_id)
        brief = RQBrief(
            research_question=question,
            hypotheses=(),
            key_concepts=(),
            method_hints=(),
            seed_literature=(),
            user_intent="exploratory",
        )
        agent = OutlineArchitect(llm)

        async def _run():
            chosen = template_id
            if chosen:
                template = get_template(chosen)
            else:
                chosen = await agent.select_template(brief, papers)
                template = get_template(chosen)
            session = WritingSession(
                id=uuid.uuid4(),
                workspace_id=None,
                workspace_path="",
                ideation_session_id=None,
                passport_dir=None,
                template_id=chosen,
                title=question[:120],
                status=WritingSessionStatus.DRAFTING,
                outline=None,
            )
            try:
                outline = await agent.generate_outline(
                    session=session,
                    brief=brief,
                    template=template,
                    papers=papers,
                    outline_hint=outline_hint,
                    claims=claims,
                )
            except (RuntimeError, ValueError) as exc:
                return chosen, None, str(exc)
            return chosen, outline, None

        chosen_template_id, outline, outline_error = _run_async(_run())
        if outline is None:
            return ToolResult(
                success=False, error=f"outline_failed: {outline_error}"
            )
        return ToolResult(
            success=True,
            content={
                "title": outline.title,
                "template_id": chosen_template_id,
                "paper_count": len(papers),
                "sections": [
                    {
                        "id": section.id,
                        "title": section.title,
                        "summary": section.summary,
                        "source_keys": list(section.source_keys),
                        "order": section.order,
                    }
                    for section in outline.sections
                ],
                "rejected_keys": list(outline.rejected_keys),
            },
        )

    def _do_fact_check(
        self, db: Any, project_id: str, kwargs: Dict[str, Any]
    ) -> ToolResult:
        from backend.research_pipeline.fact_check import run_fact_check
        from backend.services import fulltext_retriever

        content = str(kwargs.get("paper_content") or "").strip()
        if not content:
            return ToolResult(
                success=False, error="invalid_argument: paper_content 必填"
            )
        try:
            llm_call = self._llm_call()
        except RuntimeError as exc:
            return ToolResult(success=False, error=f"llm_unavailable: {exc}")
        dir_path, rows = self._passport_rows(db, project_id)
        claims: List[Dict[str, Any]] = []
        if dir_path is not None:
            claims_path = dir_path / "claims.jsonl"
            if claims_path.is_file():
                try:
                    claims = [
                        row for row in read_jsonl(claims_path) if isinstance(row, dict)
                    ]
                except (OSError, ValueError):
                    claims = []

        async def _retrieve(claim: str):
            if dir_path is None:
                return []
            return await fulltext_retriever.aretrieve(
                dir_path, rows, claim, top_k=3
            )

        report = _run_async(
            run_fact_check(
                content,
                rows,
                claims,
                fulltext_hits_factory=_retrieve,
                llm_call=llm_call,
            )
        )
        return ToolResult(success=True, content={"report": report})
