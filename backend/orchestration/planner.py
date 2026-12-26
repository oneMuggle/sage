"""
Planner for multi-agent orchestration.

Uses an LLM to decompose user requests into a task DAG (teams + tasks with
dependencies). When no LLM is available — none injected *and* none derivable
from the user's endpoint settings — planning degrades to a single-task
fallback (the raw goal) rather than failing.

The LLM default construction reuses the evolution-task pattern
(``backend/scheduler/evolution.py``): the client is injectable for tests and
otherwise built from persisted ``app_settings`` via
``backend.orchestration.llm_factory``.
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple

from backend.orchestration.capability_preflight import adjust_agent_hint
from backend.orchestration.dispatchable_agent import (
    is_dispatchable_agent as _is_dispatchable_agent,
)
from backend.orchestration.llm_factory import build_llm_client_from_settings
from backend.orchestration.models import Task, Team
from backend.orchestration.plan_templates import (
    fill_template_plan,
    match_plan_template,
)
from backend.orchestration.task_registry import TaskRegistry
from backend.orchestration.team_registry import TeamRegistry
from backend.orchestration.workflow_mode import resolve_workflow_mode
from backend.orchestration.write_scope import normalize_write_scopes

logger = logging.getLogger(__name__)

# Hard cap on planner-emitted tasks (LLM output is truncated to this).
MAX_PLAN_TASKS = 8

#: M3.3: 计划卡预估轮次的合法区间。prompt 契约与 sanitizer 共用本常量，
#: 避免 LLM 按 prompt 产出的值被源头静默丢弃（契约漂移）。
MAX_ESTIMATED_ITERATIONS = 15

#: 流式拆解草稿里程碑步长（字符）：每累计 +N 字推一次进度，替代逐 delta
#: 推送（后者会把原始 JSON 切片直接灌进 UI，且高频刷屏）。
DRAFT_MILESTONE_CHARS = 400

# Hard cap on a single task description (titles are capped at 200; the
# description was previously bounded only by the LLM max_tokens).
MAX_TASK_DESCRIPTION_CHARS = 4000
#: P2（2026-12-18）：验收标准（acceptance）字符上限。
MAX_ACCEPTANCE_CHARS = 500


def normalize_plan_acceptance(value: Any) -> Optional[str]:
    """验收标准归一：非空字符串 strip + 截断；否则 None（各入口共用口径）。"""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    return text[:MAX_ACCEPTANCE_CHARS]

# task_type values the rest of the orchestration layer understands.
KNOWN_TASK_TYPES = frozenset({"general", "research", "coding", "analysis", "testing"})

# Matches ```json ... ``` / ``` ... ``` fences some models emit anyway.
_CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


def sanitize_llm_plan_tasks(raw_tasks: Any) -> List[Dict[str, Any]]:
    """Validate/clean LLM-emitted tasks into registry-ready dicts（模块级）。

    Round 2 (2026-09-19) 自 ``Planner._sanitize_tasks`` 提升，供编排端点
    （``POST /orch/plan-items`` 计划文本结构化）复用同一套清洗纪律。
    非 list 输入返回 []（端点侧无需重复防御）。

    Guarantees: at most MAX_PLAN_TASKS tasks; blocked_by only references
    earlier tasks in the list (structurally acyclic); every task has a
    non-empty name and description; names capped at 200 chars and
    descriptions at MAX_TASK_DESCRIPTION_CHARS.
    """
    if not isinstance(raw_tasks, list):
        return []
    sanitized: List[Dict[str, Any]] = []
    id_map: Dict[str, str] = {}  # LLM-provided id -> positional placeholder

    for index, raw in enumerate(raw_tasks[:MAX_PLAN_TASKS]):
        if not isinstance(raw, dict):
            continue

        title = raw.get("title") or raw.get("name")
        description = raw.get("description")
        if not isinstance(title, str) or not title.strip():
            if isinstance(description, str) and description.strip():
                title = description.strip()[:60]
            else:
                title = f"Task {index + 1}"
        if not isinstance(description, str) or not description.strip():
            description = title

        task_type = raw.get("task_type", "general")
        if task_type not in KNOWN_TASK_TYPES:
            task_type = "general"

        # Placeholder id used for dependency resolution; the registry
        # assigns the real id at creation time (callers re-map via the
        # returned order — blocked_by here uses placeholder tokens that
        # decompose_request's caller resolves). Simpler contract: we
        # resolve dependencies to *positional indexes* encoded as
        # "prev:<n>" tokens, then map to real ids post-creation.
        provided_id = raw.get("id")
        placeholder = f"idx:{index}"
        if isinstance(provided_id, str) and provided_id.strip():
            id_map[provided_id.strip()] = placeholder
        id_map[f"t{index + 1}"] = placeholder  # common default scheme

        agent_hint = raw.get("agent_hint")
        parameters: Dict[str, Any] = {}
        if (
            isinstance(agent_hint, str)
            and agent_hint.strip()
            and _is_dispatchable_agent(agent_hint.strip())
        ):
            # F4 (2026-08-12): 只接受可派发角色，非法 hint 静默丢弃
            # （见 _is_dispatchable_agent docstring）。
            parameters["agent_hint"] = agent_hint.strip()

        # M3.3: 单任务预估（LLM 迭代轮次 / 复杂度）—— 非法值静默丢弃。
        estimated = raw.get("estimated_iterations")
        if (
            isinstance(estimated, int)
            and not isinstance(estimated, bool)
            and 1 <= estimated <= MAX_ESTIMATED_ITERATIONS
        ):
            parameters["estimated_iterations"] = estimated
        complexity = raw.get("complexity")
        if isinstance(complexity, str) and complexity.strip().lower() in (
            "low",
            "medium",
            "high",
        ):
            parameters["complexity"] = complexity.strip().lower()

        # P1-5（2026-12-11）：可选写范围（仓库相对路径前缀）—— 只用于
        # 同波并行任务的写冲突告警（不做硬锁）。非法/越界项逐项丢弃。
        writes = normalize_write_scopes(raw.get("writes"))
        if writes:
            parameters["writes"] = writes
        if "agent_hint" in parameters:  # M4: 能力预检 —— 本地文件类任务误派 researcher 时改派
            parameters["agent_hint"] = adjust_agent_hint(parameters["agent_hint"], description, writes)

        # P2（2026-12-18）：验收标准（模板/LLM 可选字段）→ 结构化 parameters，
        # 供 task_review / 计划级 reviewer 作为核对清单。
        acceptance = normalize_plan_acceptance(raw.get("acceptance"))
        if acceptance:
            parameters["acceptance"] = acceptance

        sanitized.append(
            {
                "name": title.strip()[:200],
                "description": description.strip()[:MAX_TASK_DESCRIPTION_CHARS],
                "task_type": task_type,
                "parameters": parameters,
                "blocked_by": [],  # resolved below, once all ids are known
                "_placeholder": placeholder,
                "_raw_depends_on": raw.get("depends_on") or [],
                "_raw_parent": raw.get("parent_task_id"),
            }
        )

    # Second pass: resolve depends_on to placeholders of EARLIER tasks
    # only (forward references / cycles are dropped — keeps a DAG).
    seen_placeholders = set()
    for item in sanitized:
        resolved: List[str] = []
        deps = item.pop("_raw_depends_on")
        placeholder = item["_placeholder"]
        if isinstance(deps, list):
            for dep in deps:
                if not isinstance(dep, str):
                    continue
                target = id_map.get(dep.strip())
                if (
                    target is not None
                    and target in seen_placeholders
                    and target not in resolved
                    and target != placeholder
                ):
                    resolved.append(target)
        item["blocked_by"] = resolved
        # 层级父级：同样只接受更早任务的引用（结构性无环），非法引用静默剪枝
        # —— 与 depends_on 同款纪律，坏引用不让整批计划降级。
        raw_parent = item.pop("_raw_parent", None)
        parent_placeholder = None
        if isinstance(raw_parent, str):
            candidate = id_map.get(raw_parent.strip())
            if (
                candidate is not None
                and candidate in seen_placeholders
                and candidate != placeholder
            ):
                parent_placeholder = candidate
        item["_parent_placeholder"] = parent_placeholder
        seen_placeholders.add(placeholder)

    return sanitized


def resolve_plan_hierarchy(
    tasks: List[Dict[str, Any]],
    placeholder_to_id: Dict[str, str],
) -> Dict[str, Dict[str, Any]]:
    """把占位符域层级解析为真实 task_id 域，返回 ``task_id -> {parent, depth}``。

    fail-open：层级归一化失败（超深/意外环）时整体退化为无层级 —— 层级只是
    展示信息，绝不因它让整批计划不可执行（与 Planner 既有降级纪律一致）。
    """
    from backend.orchestration.plan_hierarchy import (
        HierarchyError,
        normalize_task_hierarchy,
    )

    placeholder_plan = [
        {
            "task_id": item["_placeholder"],
            "parent_task_id": item.get("_parent_placeholder"),
        }
        for item in tasks
        if item.get("_placeholder")
    ]
    if not placeholder_plan:
        # 降级路径（单任务兜底/模板）不携带占位符 —— 无层级可言。
        return {}
    try:
        normalized = normalize_task_hierarchy(placeholder_plan)
    except HierarchyError:
        return {
            placeholder_to_id.get(item["_placeholder"], item["_placeholder"]): {
                "parent_task_id": None,
                "depth": 0,
            }
            for item in tasks
            if item.get("_placeholder")
        }
    result: Dict[str, Dict[str, Any]] = {}
    by_placeholder = {item["task_id"]: item for item in normalized}
    for item in tasks:
        placeholder = item.get("_placeholder")
        if not placeholder:
            continue
        real_id = placeholder_to_id.get(placeholder)
        if real_id is None:
            continue
        normalized_item = by_placeholder[placeholder]
        parent_placeholder = normalized_item.get("parent_task_id")
        result[real_id] = {
            "parent_task_id": (
                placeholder_to_id.get(parent_placeholder)
                if parent_placeholder
                else None
            ),
            "depth": int(normalized_item.get("depth", 0) or 0),
        }
    return result


@dataclass
class Plan:
    """Represents a decomposition plan."""

    plan_id: str
    team_id: str
    tasks: List[Task]
    original_request: str
    reasoning: str


class Planner:
    """Decomposes user requests into task graphs using an LLM."""

    def __init__(
        self,
        task_registry: TaskRegistry,
        team_registry: TeamRegistry,
        llm_client: Any = None,
        auto_configure: bool = True,
    ) -> None:
        """
        Initialize planner.

        Args:
            task_registry: TaskRegistry for creating/managing tasks
            team_registry: TeamRegistry for creating/managing teams
            llm_client: Injectable LLM client exposing ``async complete(prompt)
                -> str``. When None and ``auto_configure`` is True, a client is
                built from the user's persisted endpoint settings (None if no
                endpoint is configured — planning degrades to single-task).
            auto_configure: Build a settings-derived LLM client when
                ``llm_client`` is None. Tests pass False to force the degraded
                path deterministically.
        """
        self.task_registry = task_registry
        self.team_registry = team_registry
        if llm_client is None and auto_configure:
            llm_client = build_llm_client_from_settings()
            if llm_client is None:
                logger.info("Planner: no LLM configured, single-task fallback active")
        self.llm_client = llm_client

    async def decompose_request(
        self,
        request: str,
        context: Optional[Dict[str, Any]] = None,
        progress: Optional[Callable[[str, str], Any]] = None,
    ) -> Plan:
        """
        Decompose a user request into a team of tasks.

        Never raises for LLM failures — malformed output or a missing LLM
        yields a single-task plan wrapping the raw goal.

        Args:
            request: User's natural language request (the goal)
            context: Optional context (session info, agent hint, etc.)

        Returns:
            Plan with persisted tasks and team association
        """
        import uuid

        # Create the team that groups this plan's tasks.
        team: Team = self.team_registry.create_team(
            name=f"Plan for: {request[:50]}",
            metadata={
                "original_request": request,
                "context": context or {},
                "source": "planner",
            },
        )

        # Decompose using LLM or fallback to single-task decomposition.
        if self.llm_client is not None:
            tasks, reasoning = await self._decompose_with_plan_template(
                request, context, progress
            )
        else:
            tasks, reasoning = self._simple_decompose(request)

        # Persist tasks first (real ids assigned here), then resolve the
        # positional dependency placeholders ("idx:N") to real task ids.
        plan_workflow_mode = resolve_workflow_mode(user_text=request)
        created_tasks: List[Task] = []
        placeholders: List[str] = []
        for task_data in tasks:
            parameters = dict(task_data.get("parameters", {}))
            parameters.setdefault("workflow_mode", plan_workflow_mode)
            task = Task(
                task_id=f"task-{uuid.uuid4().hex[:12]}",
                name=task_data["name"],
                description=task_data["description"],
                task_type=task_data.get("task_type", "general"),
                parameters=parameters,
                blocked_by=[],
                team_id=team.team_id,
            )
            self.task_registry.create_task(task)
            created_tasks.append(task)
            placeholders.append(task_data.get("_placeholder", f"idx:{len(placeholders)}"))
            self.team_registry.add_task(team.team_id, task.task_id)

        # Second pass: wire dependencies (sanitized to earlier tasks only).
        placeholder_to_id = {
            placeholder: created_tasks[index].task_id for index, placeholder in enumerate(placeholders)
        }
        created_by_id = {t.task_id: t for t in created_tasks}
        for index, task_data in enumerate(tasks):
            resolved = [
                placeholder_to_id[dep]
                for dep in task_data.get("blocked_by", [])
                if dep in placeholder_to_id
            ]
            if not resolved:
                continue
            created_tasks[index].blocked_by = resolved
            self.task_registry.repo.update(created_tasks[index])
            # Back-wire the bidirectional relationship (create_task only does
            # this when blocked_by is set at creation time). Mutate the
            # in-memory created instances so Plan.tasks stays consistent.
            for dep_id in resolved:
                dep_task = created_by_id.get(dep_id)
                if dep_task is not None and created_tasks[index].task_id not in dep_task.blocks:
                    dep_task.blocks.append(created_tasks[index].task_id)
                    self.task_registry.repo.update(dep_task)

        # 层级解析（spec 2026-09-19）：parent 只表达归属，不写 blocked_by。
        hierarchy = resolve_plan_hierarchy(tasks, placeholder_to_id)
        for task in created_tasks:
            info = hierarchy.get(task.task_id)
            if info is None:
                continue
            task.parent_task_id = info["parent_task_id"]
            task.depth = info["depth"]
            if task.parent_task_id is not None or task.depth:
                self.task_registry.repo.update(task)

        return Plan(
            plan_id=f"plan-{uuid.uuid4().hex[:12]}",
            team_id=team.team_id,
            tasks=created_tasks,
            original_request=request,
            reasoning=reasoning,
        )

    async def decompose_from_template(
        self,
        template_id: str,
        request: str,
    ) -> Plan:
        """按内置模板确定性拆解（P2-8）—— 不走 LLM，可复现。

        模板不存在 → ``ValueError``（caller 降级 single）。stage goal 的
        ``{request}`` 用 ``str.replace`` 替换（同 classify，防 .format() 抛错）；
        无占位符则追加 ``\n目标: {request}``。``agent_hint`` 仅当角色可派发时
        写入（复用 F4 校验，否则回退 conductor 默认角色）。
        """
        import uuid

        from backend.orchestration.templates import get_template

        template = get_template(template_id)
        if template is None:
            raise ValueError(f"unknown orchestration template: {template_id}")

        team = self.team_registry.create_team(
            name=f"Template {template.name}: {request[:50]}",
            metadata={
                "original_request": request,
                "source": "template",
                "template": template_id,
            },
        )

        created_tasks: List[Task] = []
        stage_to_task: Dict[str, str] = {}
        plan_workflow_mode = resolve_workflow_mode(user_text=request)
        for stage in template.stages:
            goal = (
                stage.goal.replace("{request}", request)
                if "{request}" in stage.goal
                else f"{stage.goal}\n目标: {request}"
            )
            parameters: Dict[str, Any] = {"workflow_mode": plan_workflow_mode}
            if _is_dispatchable_agent(stage.agent_id):
                parameters["agent_hint"] = stage.agent_id
            task = Task(
                task_id=f"task-{uuid.uuid4().hex[:12]}",
                name=stage.id,  # 模板 stage 序号 t1..tN（depends_on 引用它）
                description=goal,
                task_type="general",
                parameters=parameters,
                blocked_by=[],
                team_id=team.team_id,
            )
            self.task_registry.create_task(task)
            created_tasks.append(task)
            stage_to_task[stage.id] = task.task_id
            self.team_registry.add_task(team.team_id, task.task_id)

        # 第二遍：stage.id 依赖 → 真实 task_id（只引更早任务，保 DAG）。
        created_by_id = {t.task_id: t for t in created_tasks}
        for stage, task in zip(template.stages, created_tasks):  # noqa: B905 — intentional shortest-zip semantics
            resolved = [stage_to_task[dep] for dep in stage.depends_on if dep in stage_to_task]
            if not resolved:
                continue
            task.blocked_by = resolved
            self.task_registry.repo.update(task)
            for dep_id in resolved:
                dep_task = created_by_id.get(dep_id)
                if dep_task is not None and task.task_id not in dep_task.blocks:
                    dep_task.blocks.append(task.task_id)
                    self.task_registry.repo.update(dep_task)

        return Plan(
            plan_id=f"plan-{uuid.uuid4().hex[:12]}",
            team_id=team.team_id,
            tasks=created_tasks,
            original_request=request,
            reasoning=f"template: {template_id}",
        )

    async def _decompose_with_plan_template(
        self,
        request: str,
        context: Optional[Dict[str, Any]] = None,
        progress: Optional[Callable[[str, str], Any]] = None,
    ) -> Tuple[List[Dict[str, Any]], str]:
        """M10 —— 模板命中则用模板骨架 + LLM 填充；未命中走原 LLM 分解路径。

        模板命中但填充失败（LLM 报错 / 返回不可解析 / 拼不出任务）时回退到
        原 ``_decompose_with_llm`` —— 模板是优化项，失败不改变既有行为。
        """
        template = match_plan_template(request)
        if template is not None:
            filled = await fill_template_plan(
                template=template,
                request=request,
                base_prompt=self._build_decomposition_prompt(request, context),
                llm_client=self.llm_client,
                parse_response=self._parse_llm_response,
                sanitize=self._sanitize_tasks,
                stream=self._stream_decomposition,
                progress=progress,
            )
            if filled is not None:
                return filled
        return await self._decompose_with_llm(request, context, progress)

    async def _decompose_with_llm(
        self,
        request: str,
        context: Optional[Dict[str, Any]] = None,
        progress: Optional[Callable[[str, str], Any]] = None,
    ) -> Tuple[List[Dict[str, Any]], str]:
        """Decompose request via the LLM; any failure → single-task fallback."""
        prompt = self._build_decomposition_prompt(request, context)

        response: Optional[str] = None
        if progress is not None and hasattr(self.llm_client, "chat_stream_events"):
            try:
                response = await self._stream_decomposition(prompt, progress)
            except Exception as exc:  # noqa: BLE001 — 流式失败回退非流式
                logger.warning("Planner streaming failed, falling back: %s", exc)
                response = None

        if not response:
            try:
                response = await self.llm_client.complete(prompt)
            except Exception as exc:
                logger.warning("Planner LLM call failed, falling back: %s", exc)
                return self._simple_decompose(request)

        if not response or not isinstance(response, str):
            return self._simple_decompose(request)

        parsed = self._parse_llm_response(response)
        if parsed is None:
            logger.warning("Planner: malformed LLM JSON, falling back to single task")
            return self._simple_decompose(request)

        tasks, reasoning = parsed
        if not tasks:
            return self._simple_decompose(request)
        return tasks, reasoning

    async def _stream_decomposition(
        self,
        prompt: str,
        progress: Callable[[str, str], Any],
    ) -> str:
        """流式拆解：reasoning 逐段透传，content 仅按里程碑推送进度。

        content_delta 是原始 JSON 计划文本的切片，逐条推给 UI 既无信息量
        又高频刷屏；改为每累计 ``DRAFT_MILESTONE_CHARS`` 字推一次「已生成
        计划草稿 · N 字」，最终文本仍完整返回供解析。
        """
        messages = [{"role": "user", "content": prompt}]
        content = ""
        next_milestone = DRAFT_MILESTONE_CHARS
        async for kind, payload in self.llm_client.chat_stream_events(messages):
            if kind == "reasoning_delta" and payload:
                await progress("reasoning", str(payload))
            elif kind == "content_delta" and payload:
                content += str(payload)
                if len(content) >= next_milestone:
                    await progress("message", f"已生成计划草稿 · {len(content)} 字")
                    while next_milestone <= len(content):
                        next_milestone += DRAFT_MILESTONE_CHARS
            elif kind == "response":
                final = getattr(payload, "content", None)
                if final:
                    content = str(final)
        return content

    @staticmethod
    def _allow_deep_decomposition() -> bool:
        """M3.3: 深层拆分开关（设置读取失败按关闭处理）。"""
        try:
            from backend.orchestration.orch_settings import load_orch_settings

            return bool(load_orch_settings().allow_deep_decomposition)
        except Exception:  # noqa: BLE001 — 读配置失败按关闭处理
            return False

    def _build_decomposition_prompt(
        self,
        request: str,
        context: Optional[Dict[str, Any]] = None,
    ) -> str:
        """Build the JSON-DAG decomposition prompt.

        计划前置 (2026-09-19): context 支持两个具名键（由
        ``plan_preflight.run_plan_preflight`` 注入），以独立区块渲染并附
        拆解约束，其余键维持原样 JSON dump：

        - ``clarifications``: List[str] —— 用户澄清结论，拆解必须遵守；
        - ``scout_facts``: str —— 只读侦察员产出的事实清单，拆解的依据；
        - ``fact_context``: str —— 同会话事实账本回读（M12），已验证事实。
        """
        clarifications: List[str] = []
        scout_facts = ""
        fact_context = ""
        session_references: List[Dict[str, Any]] = []
        rest: Dict[str, Any] = {}
        if isinstance(context, dict):
            for key, value in context.items():
                if key == "clarifications" and isinstance(value, list):
                    clarifications = [str(item) for item in value if str(item).strip()]
                elif key == "scout_facts" and isinstance(value, str) and value.strip():
                    scout_facts = value.strip()
                elif key == "fact_context" and isinstance(value, str) and value.strip():
                    fact_context = value.strip()
                elif key == "session_references" and isinstance(value, list):
                    session_references = value
                elif key == "impact_brief" and isinstance(value, dict):
                    # P2-Y: 影响简报原文已含在 scout_facts（不重复 dump 进其他上下文）
                    continue
                else:
                    rest[key] = value

        sections: List[str] = []
        if scout_facts:
            sections.append(f"侦察发现（只读侦察员产出，属未核实假设，不得写成硬前提；与用户消息冲突时以用户消息为准）:\n{scout_facts}")
        if fact_context:
            sections.append(
                f"事实账本（同一会话已验证事实，冲突项已标注）:\n{fact_context}"
            )
        if clarifications:
            bullets = "\n".join(f"- {item}" for item in clarifications)
            sections.append(f"用户澄清结论（必须遵守，不得偏离）:\n{bullets}")
        if session_references:
            ref_lines = ["\n## 相关历史会话\n"]
            for ref in session_references:
                title = ref.get("title", "")
                sid = ref.get("session_id", "")
                ref_lines.append(f"- {title}（会话 {sid}）")
            sections.append("\n".join(ref_lines))
        if rest:
            sections.append(f"其他上下文: {json.dumps(rest, indent=2, ensure_ascii=False)}")
        context_str = "\n\n".join(sections) if sections else "None"

        extra_rule = ""
        if clarifications:
            extra_rule = (
                "\n5. 用户澄清结论必须反映到相关任务的 description 中"
                "（范围/格式/验收标准），不得偏离。"
            )

        # M3.3: 深层拆分开关 —— 关闭（默认）时要求平铺；打开时允许子任务层级。
        if self._allow_deep_decomposition():
            hierarchy_rule = (
                '2b. Optionally group tasks into a hierarchy via "parent_task_id" '
                "referencing an\n    earlier task id (subtasks allowed for complex "
                "work). It expresses\n    ownership/display only — it never creates "
                'an execution dependency, so add\n    "depends_on" as well when a '
                "child must wait."
            )
        else:
            hierarchy_rule = (
                '2b. Do NOT use "parent_task_id" (keep a flat list). Split large '
                "goals into\n    additional top-level tasks instead."
            )

        return f"""You are a task planning assistant. Decompose the following goal into a directed acyclic graph of tasks.

Goal: {request}

Context:
{context_str}

Instructions:
1. Break the goal into discrete, actionable tasks (at most {MAX_PLAN_TASKS}).
2. Express dependencies via "depends_on" referencing earlier task ids only.
{hierarchy_rule}
3. Use "agent_hint" to suggest an executor role ("code-analyst" for local repo/file analysis, "researcher" for web research, "coder" for code changes, "memory_manager") or omit.
3b. For every task add "estimated_iterations" (integer 1-{MAX_ESTIMATED_ITERATIONS}: expected ReAct
    iterations) and "complexity" (one of low / medium / high).
3c. Optionally add "writes": a list of workspace-relative file or directory paths this task
    expects to modify (used only for parallel write-conflict warnings; omit when unsure).
4. Keep titles short; descriptions carry the detail (做什么 / 涉及对象 / 预期产出 / 完成定义（验收标准）).{extra_rule}

Output format — return ONLY valid JSON, no markdown fences, no extra text:
{{
  "tasks": [
    {{
      "id": "t1",
      "title": "Short task title",
      "description": "Detailed description of the work",
      "depends_on": [],
      "parent_task_id": null,
      "agent_hint": "code-analyst",
      "estimated_iterations": 4,
      "complexity": "medium",
      "writes": []
    }}
  ],
  "reasoning": "Explanation of the decomposition strategy"
}}"""

    def _parse_llm_response(
        self,
        response: str,
    ) -> Optional[Tuple[List[Dict[str, Any]], str]]:
        """Parse + sanitize the LLM response.

        Returns:
            (sanitized_tasks, reasoning) or None when the payload is not
            usable JSON (caller falls back to single-task decomposition).
        """
        text = _CODE_FENCE_RE.sub("", response.strip()).strip()
        try:
            data = json.loads(text)
        except (json.JSONDecodeError, ValueError):
            return None

        if not isinstance(data, dict):
            return None

        raw_tasks = data.get("tasks")
        if not isinstance(raw_tasks, list) or not raw_tasks:
            return None

        reasoning = data.get("reasoning")
        if not isinstance(reasoning, str) or not reasoning:
            reasoning = "LLM decomposition"

        return self._sanitize_tasks(raw_tasks), reasoning

    def _sanitize_tasks(self, raw_tasks: List[Any]) -> List[Dict[str, Any]]:
        """Validate/clean LLM-emitted tasks（主体在模块级 sanitize_llm_plan_tasks）。"""
        return sanitize_llm_plan_tasks(raw_tasks)

    def _simple_decompose(
        self,
        request: str,
    ) -> Tuple[List[Dict[str, Any]], str]:
        """
        Degraded single-task decomposition (no LLM / malformed output).

        The raw goal becomes one executable task; planning still "works".
        """
        task = {
            "name": f"Execute: {request[:100]}",
            "description": request,
            "task_type": "general",
            "parameters": {},
            "blocked_by": [],
        }
        return [task], "Simple single-task decomposition (fallback)"

    # RT11 (round7): refine_plan / get_plan_status 死桩已删除 —— 两者自
    # 2026-08 落地以来零调用方（refine_plan 是 TODO 桩、get_plan_status
    # 恒返回 "not yet implemented"），继续暴露只会误导调用方以为 re-plan
    # 可用。失败后的再规划由 conductor system prompt 的失败处理指令承担
    # （见 legacy_routes 计划块）。

    def validate_task_graph(self, tasks: List[Task]) -> bool:
        """
        Validate task graph for cycles and consistency.

        Args:
            tasks: List of tasks to validate

        Returns:
            True if valid, False otherwise
        """
        task_map = {t.task_id: t for t in tasks}
        visited = set()
        rec_stack = set()

        def has_cycle(task_id: str) -> bool:
            if task_id not in rec_stack:
                rec_stack.add(task_id)
                visited.add(task_id)

                for blocked_id in task_map[task_id].blocked_by:
                    if blocked_id in task_map:
                        if blocked_id not in visited:
                            if has_cycle(blocked_id):
                                return True
                        elif blocked_id in rec_stack:
                            return True

                rec_stack.remove(task_id)
            return False

        return all(not (task_id not in visited and has_cycle(task_id)) for task_id in task_map)
