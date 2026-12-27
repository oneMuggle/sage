# ruff: noqa: UP006, UP007, UP035, UP045
"""research_pipeline 工具的可选 action 实现（从 research_pipeline_tool.py 拆出）。

拆分动机：主工具文件恰在 800 行架构棘轮上限，新增 action
（jump / complete / entry_suggestion）与既有 outline 单环节 action 一并外移，
工具层只做分发。导入方向：backend.tools 内部拆分，允许依赖
backend.research_pipeline；反之不允许。
"""
from __future__ import annotations

import asyncio
import threading
import uuid
from typing import Any, Callable, Dict, List, Optional, Tuple

from backend.literature.run_store import read_jsonl
from backend.research_pipeline.artifacts import (
    PipelineArtifactRepository,
    latest_passport_dir,
)
from backend.research_pipeline.checkpoints import complete_pipeline, jump_to_stage
from backend.research_pipeline.entry_suggestion import build_entry_suggestion
from backend.research_pipeline.models import PipelineStage, PipelineState
from backend.research_pipeline.pipeline_state_machine import (
    InvalidPipelineTransition,
    get_next_stage,
)
from backend.research_pipeline.store import PipelineStateRepository

from .base import ToolResult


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


class _NotInitializedError(Exception):
    """流水线尚未初始化（各写动作的前置失败）。"""


def _parse_stage(raw: str) -> PipelineStage:
    try:
        return PipelineStage(raw)
    except ValueError as exc:
        raise ValueError(f"未知流水线阶段: {raw}") from exc


def _state_content(state: PipelineState) -> Dict[str, Any]:
    """与 ``ResearchPipelineTool._state_content`` 同构的状态摘要。"""
    data = state.to_dict()
    try:
        data["next_stage_hint"] = get_next_stage(state.current_stage).value
    except InvalidPipelineTransition:
        data["next_stage_hint"] = None
    return data


def run_jump(
    repo: PipelineStateRepository,
    project_id: str,
    kwargs: Dict[str, Any],
) -> ToolResult:
    """向前跳转（换入口继续）：中间非强制阶段自动记为已跳过。"""
    target_raw = str(kwargs.get("target_stage") or "").strip()
    if not target_raw:
        return ToolResult(
            success=False, error="invalid_argument: jump 需要 target_stage"
        )
    target = _parse_stage(target_raw)
    reason = kwargs.get("reason")

    def _apply(state: Optional[PipelineState]) -> PipelineState:
        if state is None:
            raise _NotInitializedError(
                f"流水线未初始化: {project_id}（先调用 action=init）"
            )
        return jump_to_stage(state, target, reason=str(reason) if reason else None)

    updated = repo.mutate(project_id, _apply)
    return ToolResult(success=True, content={"state": _state_content(updated)})


def run_complete(
    repo: PipelineStateRepository,
    project_id: str,
) -> ToolResult:
    """阶段性收尾：任意阶段置 completed（幂等）。"""

    def _apply(state: Optional[PipelineState]) -> PipelineState:
        if state is None:
            raise _NotInitializedError(
                f"流水线未初始化: {project_id}（先调用 action=init）"
            )
        return complete_pipeline(state)

    updated = repo.mutate(project_id, _apply)
    return ToolResult(success=True, content={"state": _state_content(updated)})


def run_entry_suggestion(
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
    except Exception:  # noqa: BLE001 — 探测 fail-open（与路由侧一致）
        artifact_kinds = []
        passport_paper_count = 0
    outline_count = 0
    try:
        from backend.research_pipeline.outline_store import PlanningOutlineRepository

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


def run_outline(
    db: Any,
    project_id: str,
    kwargs: Dict[str, Any],
    *,
    get_llm: Callable[[], Any],
    passport_rows: Callable[[Any, str], Tuple[Optional[Any], List[Dict[str, Any]]]],
) -> ToolResult:
    """单环节 outline：按研究问题生成写作大纲（不要求流水线已初始化）。"""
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
        llm = get_llm()
        if llm is None:
            raise RuntimeError("未配置可用的 LLM 模型")
    except RuntimeError as exc:
        return ToolResult(success=False, error=f"llm_unavailable: {exc}")

    dir_path, rows = passport_rows(db, project_id)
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
        return ToolResult(success=False, error=f"outline_failed: {outline_error}")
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


__all__ = [
    "_NotInitializedError",
    "_run_async",
    "run_complete",
    "run_entry_suggestion",
    "run_jump",
    "run_outline",
]
