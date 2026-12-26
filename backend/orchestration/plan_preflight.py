"""``plan_preflight`` — 编排计划前置（需求澄清 + 侦察先行，2026-09-19）。

multi 编排在 LLM 拆解（``Planner.decompose_request``）之前补两步，补齐
复杂任务管线"确认需求 / 调研"两个断点（对照 Claude Code plan mode 与
Deep Research 的"先澄清、先侦察再规划"）：

1. **需求澄清（clarify）**：单次 LLM 调用同时判定目标是否有显著歧义并
   生成结构化问题（≤3 问）；有则经聊天流 ``ask_user_question`` 事件 +
   全局 ``UserQuestionGate`` 向用户提问——完整复用 M2 part B 的前端通道
   （QuestionDialog 渲染、``POST /api/v1/questions/{id}/answer`` 应答回流），
   零前端改动。
2. **事实侦察（scout）**：一个低预算只读子代理（agent_tool 同款构建：
   ``SageAgent(bare=True)`` + ``build_readonly_tool_registry``，结构性无写
   工具）快速收集文件/网络/记忆事实，产出分点事实清单。

两步产出合并为 ``{"clarifications": [...], "scout_facts": "..."}`` 注入
planner context，由 ``Planner._build_decomposition_prompt`` 具名渲染。

lite scout 另附 ``scout_facts_detail``（结构化事实清单）—— 只给前端展示与
落库用，调用方须从 planner context 里摘除，避免与 ``scout_facts`` 原文重复
进 prompt。scout_deep 成功时该键的 ``facts`` 为空（调研报告走
ResearchSummaryCard），但仍带 M9 的 ``research_report`` 路由元数据。

M9（2026-12-04）新增：按问题类型路由到不同侦察后端 —— ``academic`` 走
scout_deep 管线，``code``/``web`` 走只读 scout_lite（带后端专属 system
prompt）。路由结果写入 ``scout_facts_detail["research_report"]``。

降级纪律（硬约束）：preflight 是增强不是门槛 —— 总闸/旋钮关闭、无 LLM
配置、歧义判定失败、gate 缺失、提问超时、侦察超时或异常 → 跳过对应步骤，
``run_plan_preflight`` 返回 None（等价于现状 ``context=None``），绝不阻塞
编排。测试确定性：backend/tests/conftest.py 默认 ``SAGE_ORCH_PLAN_PREFLIGHT=0``。
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

from backend.orchestration.clarify_ledger import (
    STATUS_ANSWERED,
    STATUS_SKIPPED,
    STATUS_UNANSWERED,
    ClarifyEntry,
    ClarifyOutcome,
    ingest_clarify_facts,
)
from backend.orchestration.impact_brief import (
    IMPACT_BRIEF_SCOUT_SECTION,
    build_impact_seed,
    parse_impact_brief,
    render_impact_seed,
    summarize_impact_seed,
)
from backend.orchestration.orch_settings import load_orch_settings
from backend.orchestration.plan_progress import (
    KIND_THINKING,
    KIND_TOOL_CALL,
    PLAN_STAGE_CLARIFY,
    PLAN_STAGE_COMPLEXITY_CLASSIFY,
    PLAN_STAGE_SCOUT,
    PLAN_STAGE_SCOUT_DEEP,
    STATUS_PROGRESS,
    emit_plan_progress,
    emit_planning_skipped,
    run_planning_stage,
)
from backend.orchestration.research_router import (
    SCOUT_STRUCTURED_OUTPUT_TEMPLATE,
    classify_research_backend,
    research_backend_label,
    research_backend_system_prompt,
    research_routing_report,
    should_escalate_to_deep,
)
from backend.orchestration.scout_fact_pipeline import (
    build_scout_cache_service,
    ingest_scout_text_facts,
    ingest_tool_facts,
    scout_event_to_progress as _scout_event_to_progress,
    tool_name as _tool_name,
)
from backend.orchestration.scout_facts import (
    parse_scout_facts as _parse_scout_facts,
    to_detail as _scout_facts_detail,
)
from backend.services.question_gate import QuestionRequest, get_question_gate
from backend.tools.ask_user_tool import render_answer_result, validate_ask_user_args
from backend.utils.py_compat import TIMEOUT_ERRORS

logger = logging.getLogger(__name__)

#: 总闸 env（tests conftest setdefault 0）。非法值按开启处理 —— 误配不静默
#: 关闭生产功能。
PREFLIGHT_MASTER_ENV = "SAGE_ORCH_PLAN_PREFLIGHT"

#: 澄清提问等待应答的超时秒数（gate 层 fail-open，超时按未澄清继续）。
CLARIFY_TIMEOUT_ENV = "SAGE_ORCH_CLARIFY_TIMEOUT"
DEFAULT_CLARIFY_TIMEOUT_S = 300.0

#: 侦察墙钟上限（秒）——侦察是拆解前的快速侦察，不是深度调研。
SCOUT_TIMEOUT_ENV = "SAGE_ORCH_SCOUT_TIMEOUT"
DEFAULT_SCOUT_TIMEOUT_S = 120.0

#: 侦察员 ReAct 迭代预算默认值（低于子代理默认 6 —— 侦察要快）。
#: 2026-10-27 起可经 ``OrchSettings.max_scout_iterations``（设置页可调）
#: 覆盖；本常量仅作缺省兜底。
SCOUT_MAX_ITERATIONS = 4

#: 事实清单注入 planner context 的截断上限（字符）。
SCOUT_FACTS_MAX_CHARS = 4000

#: 侦察思考事件的节流：最小推送间隔（秒）与单轮上限 —— 逐 token 的
#: reasoning_delta 若无节流会以极高频率刷屏（前端每条都收）。
SCOUT_THINKING_MIN_INTERVAL_S = 0.1
SCOUT_THINKING_MAX_EMITS = 200

#: 单轮澄清最多提问数（防骚扰上限；全局防骚扰由 run_loop 的
#: MAX_CONSECUTIVE_UNANSWERED_QUESTIONS 管辖，这里管单轮生成量）。
#: 注意：2026-10-28 起实际值由 OrchSettings 动态配置驱动，此常量仅作为 fail-safe 默认。
MAX_CLARIFY_QUESTIONS = 3


def _load_max_clarify_questions_per_round() -> int:
    """从 OrchSettings 加载单轮澄清最多提问数。

    Fail-safe：读取失败回落硬编码常量 MAX_CLARIFY_QUESTIONS。
    """
    try:
        from backend.orchestration.orch_settings import load_orch_settings

        orch = load_orch_settings()
        return orch.max_clarify_questions_per_round
    except Exception:  # noqa: BLE001 — 读配置失败回落硬编码默认
        logger.debug("max_clarify_questions_per_round 读取失败，回落默认值", exc_info=True)
        return MAX_CLARIFY_QUESTIONS

# Matches ```json ... ``` / ``` ... ``` fences some models emit anyway.
_CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)

#: 歧义判定 + 问题生成合并为单次 LLM 调用（省一次往返）。str.replace 注入
#: （非 .format()），与 _classify_orchestration_prompt 同款防大括号炸裂。
#: 2026-10-28：选项数区间改为动态（与 ask_user_question 工具 schema 一致），
#: 否则用户把 minOptionsPerQuestion 调到 3，这里还写「2-4 个选项」，LLM 按
#: 2 选项产出会被运行期校验拒掉，整轮澄清静默失败。
_CLARIFY_PROMPT = """你是需求澄清助手。判断以下目标在拆解执行前是否存在会显著影响执行方案的歧义（范围不清/交付格式不明/验收标准缺失/关键约束冲突）。

目标: {message}

规则:
- 只在歧义"显著影响执行方案"时才提问；常识可默认的细节不要问。
- 最多 {max_q} 个问题；每个问题 {min_opts}-{max_opts} 个选项，选项要具体、可直接点选。

只返回 JSON（无 markdown 围栏、无多余文本）:
{{"need_clarify": true, "questions": [{{"question": "完整问题文本", "header": "短标签", "multi_select": false, "options": [{{"label": "选项", "description": "说明"}}]}}]}}
无歧义时返回: {{"need_clarify": false, "questions": []}}"""

#: 侦察员 system prompt —— 只读、快、事实导向。
_SCOUT_SYSTEM_PROMPT = (
    "你是规划侦察员。用只读工具快速收集与目标相关的关键事实：工作区文件"
    "结构、相关文档要点、记忆中的相关偏好与历史、必要的网络资料。纪律："
    "只读不写；少量几轮工具调用即可；最后输出分点事实清单（每条一句话并"
    "注明来源），不做方案建议，不写任何文件。"
)

#: render_answer_result 的未应答软文案标记（Escape 空提交 / 超时共用）。
UNANSWERED_MARKER = "用户未回答"


def preflight_master_enabled() -> bool:
    """总闸：env ``SAGE_ORCH_PLAN_PREFLIGHT`` 显式为 0/false 时关闭。"""
    return os.environ.get(PREFLIGHT_MASTER_ENV, "1").strip().lower() not in ("0", "false")


def _clarify_timeout_s() -> float:
    raw = os.environ.get(CLARIFY_TIMEOUT_ENV, "").strip()
    if raw:
        try:
            value = float(raw)
            if value > 0:
                return value
        except ValueError:
            pass
    return DEFAULT_CLARIFY_TIMEOUT_S


def _scout_timeout_s() -> float:
    raw = os.environ.get(SCOUT_TIMEOUT_ENV, "").strip()
    if raw:
        try:
            value = float(raw)
            if value > 0:
                return value
        except ValueError:
            pass
    return DEFAULT_SCOUT_TIMEOUT_S


def _resolve_preflight_workspace(session_id: Optional[str]) -> Path:
    """解析 scout_deep 的项目根目录。

    优先会话工作区绑定（与 dispatcher 的 ``workspace_root`` 同源），
    无绑定 / 读取失败回落 ``Path.cwd()`` —— 调研定位错误不应阻断 preflight。
    """
    if session_id:
        try:
            from backend.data.database import get_database
            from backend.office.session_workspace import get_workspace_binding

            binding = get_workspace_binding(
                get_database().get_connection(), session_id
            )
            if binding is not None and binding.workspace_path:
                return Path(binding.workspace_path)
        except Exception as exc:  # noqa: BLE001 — 工作区解析失败回落 cwd
            logger.debug("plan_preflight: workspace 绑定读取失败，回落 cwd: %s", exc)
    return Path.cwd()


async def _emit(emit: Optional[Callable[[Dict[str, Any]], Awaitable[None]]], event: Dict[str, Any]) -> None:
    """向 producer 队列推事件；emit 缺失/队列异常一律吞掉（透明度事件不阻塞主流程）。"""
    if emit is None:
        return
    try:
        await emit(event)
    except Exception:  # noqa: BLE001 — 事件推送失败绝不阻断 preflight
        logger.debug("plan_preflight emit 失败: %s", event.get("state"), exc_info=True)


def _build_code_scout_detail(
    raw_facts: str, seed: Optional[Dict[str, Any]]
) -> Dict[str, Any]:
    """code 后端侦察 detail：事实清单 + 可选影响简报 / 仓库种子元数据（P2-Y）。

    简报解析 / 种子摘要各自 fail-open：异常仅省略对应键，不拖垮事实清单。
    """
    detail = _scout_facts_detail(raw_facts)
    try:
        brief = parse_impact_brief(raw_facts)
    except Exception:  # noqa: BLE001 — 简报解析失败不阻塞
        logger.debug("plan_preflight: impact brief 解析失败", exc_info=True)
        brief = None
    if brief:
        detail["impact_brief"] = brief
    if seed is not None:
        try:
            detail["impact_seed"] = summarize_impact_seed(seed)
        except Exception:  # noqa: BLE001 — 种子摘要失败不阻塞
            logger.debug("plan_preflight: impact seed 摘要失败", exc_info=True)
    return detail


async def run_plan_preflight(
    message: str,
    emit: Optional[Callable[[Dict[str, Any]], Awaitable[None]]] = None,
    session_id: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """编排拆解前置：复杂度分类 + 澄清 + 侦察，返回 planner context 增量（或 None）。

    本函数**永不抛错**：任何一层失败都降级为跳过该步；所有步骤皆无产出时
    返回 None（调用方等价于现状 ``decompose_request(message)``）。

    流程：
    1. 复杂度分类（complexity_classifier）→ 决定调研深度
    2. 需求澄清（clarify）→ 消除歧义
    3. 事实侦察（scout）→ 根据复杂度选择 scout_lite / scout_deep

    返回的 dict 里 ``scout_facts_detail`` 仅在 lite scout 产出事实时出现
    （结构化清单，供前端展示/落库）；调用方注入 planner 前须摘除该键。

    Args:
        message: 用户原始目标。
        emit: 事件推送协程（producer 传 ``entry.queue.put``）——推
            ``orch_preflight`` 进度事件与 ``ask_user_question`` 提问事件。
        session_id: 会话 id（可选）。用于解析会话工作区绑定，scout_deep
            需要项目根目录定位 ``.llm-wiki``；缺省或读取失败回落 cwd。
    """
    try:
        if not message.strip():
            return None
        if not preflight_master_enabled():
            return None
        settings = load_orch_settings()
        if not settings.plan_preflight_enabled:
            return None

        # 惰性导入：llm_factory 读 settings DB，保持与 Planner 同款装配路径。
        from backend.orchestration.llm_factory import (
            build_llm_client_from_settings,
            build_utility_llm_client,
        )

        client = build_llm_client_from_settings()
        if client is None:
            logger.info("plan_preflight: 无 LLM 配置，跳过复杂度分类/澄清/侦察")
            return None

        # 前哨小任务（澄清/侦察）默认关思考。侦察需要工具调用：路由按
        # task_type="analysis"（powerful 档位）叠加，并传 required_capabilities
        # 约束候选模型须声明 tool_use；无匹配时路由 fail-safe 保持默认模型。
        clarify_client = build_utility_llm_client(task_type="planning") or client
        scout_client = (
            build_utility_llm_client(
                task_type="analysis", required_capabilities=["tool_use"]
            )
            or client
        )

        result: Dict[str, Any] = {}

        # === 复杂度分类（2026-10-28 新增） ===
        from backend.orchestration.complexity_classifier import classify_complexity

        classification = await run_planning_stage(
            emit,
            stage=PLAN_STAGE_COMPLEXITY_CLASSIFY,
            runner=lambda: classify_complexity(message),
            describe_result=lambda value: getattr(value, "complexity", ""),
        )
        result["complexity"] = classification.to_dict()
        await _emit(
            emit,
            {
                "state": "orch_preflight",
                "phase": "complexity_classify",
                "preflight_phase": "complexity_classify",
                "complexity": classification.complexity,
            },
        )

        clarify_raw = await run_planning_stage(
            emit,
            stage=PLAN_STAGE_CLARIFY,
            runner=lambda: _clarify(clarify_client, message, emit),
            describe_result=lambda value: (
                "无需澄清" if not value else f"收集到 {len(value)} 条澄清"
            ),
        )
        clarifications, clarify_entries = _split_clarify_result(clarify_raw)
        if clarifications:
            result["clarifications"] = clarifications
        # P2-N: 逐题澄清决策入账（clarified 1.0 / assumed 0.5；fail-open）。
        if clarify_entries:
            ingest_clarify_facts(session_id, clarify_entries)

        # === 研究后端路由 + scout 派发（M9: 2026-12-04）===
        # 路由器取代「complexity=complex → scout_deep / medium → scout_lite」
        # 的粗粒度分发：academic → scout_deep；code/web → scout_lite + 后端
        # 专属 system prompt。complexity=="simple" 仍跳过 scout（路由器仅记录）。
        if settings.plan_scout_enabled:
            research_backend = classify_research_backend(message)
            research_label = research_backend_label(research_backend)
            research_prompt = research_backend_system_prompt(research_backend)
            routing_report = research_routing_report(research_backend)
            logger.info(
                "plan_preflight: 路由 decision=%s（label=%s）",
                research_backend,
                research_label,
            )

            # M9：实际执行的后端在进度流里以 tool_call 标注（academic /
            # code / web 一致）。标注挂在真正运行的 stage 上，避免 academic
            # 路径留下永不结束的 scout 进度。
            if classification.complexity != "simple":
                scout_stage = (
                    PLAN_STAGE_SCOUT_DEEP
                    if research_backend == "academic"
                    else PLAN_STAGE_SCOUT
                )
                await emit_plan_progress(
                    emit,
                    stage=scout_stage,
                    status=STATUS_PROGRESS,
                    kind=KIND_TOOL_CALL,
                    text=f"研究后端: {research_label}",
                )

            if classification.complexity == "simple":
                # simple → 跳过 scout；路由结果仍写入 scout_facts_detail，
                # 前端可展示"若启用侦察本会走哪个后端"的诊断信息。
                await emit_planning_skipped(
                    emit,
                    stages=[PLAN_STAGE_SCOUT, PLAN_STAGE_SCOUT_DEEP],
                    reason="简单任务无需事实侦察",
                )
                logger.info(
                    "plan_preflight: complexity=simple，跳过 scout（路由=%s）",
                    research_backend,
                )
                result["scout_facts_detail"] = {
                    "facts": [],
                    "fact_count": 0,
                    "truncated": False,
                    "research_report": routing_report,
                }
            elif research_backend == "academic":
                from backend.orchestration.plan_preflight_academic import (
                    dispatch_academic_scout,
                )

                await dispatch_academic_scout(
                    emit=emit,
                    message=message,
                    settings=settings,
                    session_id=session_id,
                    scout_client=scout_client,
                    client=client,
                    clarifications=clarifications,
                    result=result,
                    routing_report=routing_report,
                    resolve_workspace=lambda: _resolve_preflight_workspace(session_id),
                )
            else:
                # code / web → scout_lite + 后端专属 system prompt
                # P2-Y: code 后端先用 project_profiler 确定性产出的仓库基础事实
                # 作 scout 种子，并要求 scout 输出结构化「影响简报」小节。
                is_code_backend = research_backend == "code"
                impact_seed: Optional[Dict[str, Any]] = None
                seed_text = ""
                scout_system_prompt = research_prompt
                if is_code_backend:
                    try:
                        workspace_root = _resolve_preflight_workspace(session_id)
                        impact_seed = await asyncio.get_running_loop().run_in_executor(
                            None, build_impact_seed, message, workspace_root
                        )
                        seed_text = render_impact_seed(impact_seed)
                    except Exception:  # noqa: BLE001 — 种子构建/渲染失败不阻塞侦察
                        logger.debug("plan_preflight: impact seed 构建失败", exc_info=True)
                        impact_seed = None
                        seed_text = ""
                    # 影响简报契约排在结构化模板之后（尾部模板是模型最后看到的指令）。
                    scout_system_prompt = (
                        f"{research_prompt}{SCOUT_STRUCTURED_OUTPUT_TEMPLATE}"
                        f"{IMPACT_BRIEF_SCOUT_SECTION}"
                    )

                detail_cache: Dict[str, Dict[str, Any]] = {}

                def _detail_builder(raw_facts: str) -> Dict[str, Any]:
                    if not is_code_backend:
                        return _scout_facts_detail(raw_facts)
                    cached = detail_cache.get(raw_facts)
                    if cached is None:
                        cached = _build_code_scout_detail(raw_facts, impact_seed)
                        detail_cache[raw_facts] = cached
                    return dict(cached)

                code_diag: Dict[str, Any] = {}
                scout_kwargs: Dict[str, Any] = {
                    "max_iterations": settings.max_scout_iterations,
                    "fallback_client": client,
                    "session_id": session_id,
                    "system_prompt": scout_system_prompt,
                }
                if is_code_backend:
                    scout_kwargs["seed_text"] = seed_text
                    scout_kwargs["diagnostics"] = code_diag
                facts = await run_planning_stage(
                    emit,
                    stage=PLAN_STAGE_SCOUT,
                    runner=lambda: _scout(
                        scout_client, message, emit, clarifications, **scout_kwargs
                    ),
                    describe_result=lambda value: (
                        "已收集事实" if value else "未收集到事实"
                    ),
                    detail_result=_detail_builder,
                )
                if (
                    is_code_backend
                    and not _parse_scout_facts(facts or "")
                    and not code_diag.get("timed_out")
                ):
                    # 2026-12-18：code 专属侦察零正向事实（含只有负证据）→ 回退
                    # 通用 explore scout（默认人设 + 无仓库种子 + 不读写缓存，
                    # 避免与 code 路径共用缓存键造成污染）；超时不重试；仍空保留原结果。
                    logger.info(
                        "plan_preflight: code 侦察零事实，回退通用 explore scout"
                    )
                    explore_kwargs: Dict[str, Any] = {
                        "max_iterations": scout_kwargs["max_iterations"],
                        "fallback_client": client,
                        "session_id": session_id,
                        "use_cache": False,
                    }
                    facts = await run_planning_stage(
                        emit,
                        stage=PLAN_STAGE_SCOUT,
                        runner=lambda: _scout(
                            scout_client,
                            message,
                            emit,
                            clarifications,
                            **explore_kwargs,
                        ),
                        describe_result=lambda value: (
                            "已收集事实（explore 回退）" if value else "未收集到事实"
                        ),
                        detail_result=_detail_builder,
                    )
                if facts:
                    result["scout_facts"] = facts
                    detail = _detail_builder(facts)
                    detail["research_report"] = routing_report
                    if is_code_backend and isinstance(
                        detail.get("impact_brief"), dict
                    ):
                        result["impact_brief"] = detail["impact_brief"]
                    result["scout_facts_detail"] = detail
                # P1-4（2026-12-10）：web + complex 且 lite 零事实 → 升级 deep；
                # 升级失败静默保留 lite 结果（deep 管线自带降级纪律）。
                if should_escalate_to_deep(
                    research_backend, classification.complexity, facts
                ):
                    from backend.orchestration.plan_preflight_academic import (
                        dispatch_deep_upgrade,
                    )

                    await dispatch_deep_upgrade(
                        emit=emit,
                        message=message,
                        settings=settings,
                        result=result,
                        routing_report=research_routing_report(
                            research_backend, reason="escalated_to_deep"
                        ),
                        resolve_workspace=lambda: _resolve_preflight_workspace(
                            session_id
                        ),
                    )

        return result or None
    except Exception:  # noqa: BLE001 — preflight 永不阻塞编排
        logger.warning("plan_preflight 异常，跳过", exc_info=True)
        return None


def _split_clarify_result(
    value: Any,
) -> Tuple[List[str], Tuple[ClarifyEntry, ...]]:
    """归一化澄清阶段返回值：ClarifyOutcome 或既有测试桩的 List[str]。"""
    if isinstance(value, ClarifyOutcome):
        return value.conclusions, value.entries
    if isinstance(value, (list, tuple)):  # noqa: UP038 — py38 兼容
        return [str(item) for item in value], ()
    return [], ()


async def _clarify(
    client: Any,
    message: str,
    emit: Optional[Callable[[Dict[str, Any]], Awaitable[None]]],
) -> ClarifyOutcome:
    """歧义判定 + 提问 + 收集应答；返回逐题决策 ClarifyOutcome。

    P2-N：逐题记录 answered / skipped（Escape 空提交，skip ≠ 授权）/
    unanswered（超时）；由调用方入账事实账本（clarified 1.0 / assumed 0.5）。
    """
    gate = get_question_gate()
    if gate is None:
        # gate 未装配（极早启动/测试隔离场景）→ 按无人应答处理，不挂起。
        return ClarifyOutcome()

    await _emit(
        emit,
        {
            "state": "orch_preflight",
            "phase": "clarify",
            "preflight_phase": "clarify",
        },
    )

    # 动态加载单轮澄清提问数上限
    max_clarify = _load_max_clarify_questions_per_round()
    # 动态加载选项数区间（与 ask_user_question 工具 schema 一致）
    from backend.tools.ask_user_tool import _load_ask_user_limits
    limits = _load_ask_user_limits()
    prompt = _CLARIFY_PROMPT.replace("{message}", message).replace(
        "{max_q}", str(max_clarify)
    ).replace(
        "{min_opts}", str(limits["min_options_per_question"])
    ).replace(
        "{max_opts}", str(limits["max_options_per_question"])
    )
    try:
        # 惰性导入避免导入环；注入的 utility 客户端失败时 helper 回退普通
        # 客户端（无思考参数）再试一次，避免上游拒绝参数时直接跳过澄清。
        from backend.orchestration.llm_factory import complete_with_plain_fallback

        raw = await complete_with_plain_fallback(
            prompt, client=client, task_type="planning"
        )
    except Exception as exc:  # noqa: BLE001 — 判定失败必须跳过，绝不阻塞
        logger.warning("plan_preflight 澄清判定 LLM 调用失败，跳过: %s", exc)
        return ClarifyOutcome()

    questions = _parse_clarify_response(raw)
    if not questions:
        return ClarifyOutcome()

    entries: List[ClarifyEntry] = []
    # 切片用与 prompt 同一次读取的值 —— 保证「prompt 说最多 N 个」与实际
    # 提问数一致（LLM 调用期间用户改设置也不影响本轮）。
    batch = questions[:max_clarify]
<<<<<<< HEAD
    for idx, args in enumerate(batch):
        req = QuestionRequest.create(
=======
    reqs = [
        QuestionRequest.create(
>>>>>>> origin/main
            question=args["question"],
            options=args["options"],
            header=args.get("header"),
            multi_select=bool(args.get("multi_select", False)),
            batch_index=idx,
            batch_total=len(batch),
        )
        for idx, args in enumerate(batch)
    ]
    # 2026-12-26 一次问卷：先发射全部 ask_user_question 事件（前端合并为单面板
    # stepper 一次提交），再 gather 并发等待全部应答（每请求独立超时 fail-open）。
    # 与 run_loop 的 ask_user_question 事件同形 —— 前端既有通道渲染并应答
    # （POST /api/v1/questions/{id}/answer）。
    for req in reqs:
        await _emit(emit, {"state": "ask_user_question", "user_question": req.to_dict()})
    timeout = _clarify_timeout_s()
    answers = await asyncio.gather(
        *(gate.request(req, timeout=timeout) for req in reqs)
    )
    for req_index, req in enumerate(reqs):
        answer = answers[req_index]
        if answer.answered_by == "timeout":
            entries.append(
                ClarifyEntry(
                    question=req.question,
                    status=STATUS_UNANSWERED,
                    header=req.header,
                )
            )
            continue
        rendered = str(render_answer_result(answer.answers, answer.custom).content)
        if UNANSWERED_MARKER in rendered:
            # Escape 空提交 → skipped（skip ≠ 授权，仍按假设记录）
            entries.append(
                ClarifyEntry(
                    question=req.question,
                    status=STATUS_SKIPPED,
                    header=req.header,
                )
            )
            continue
        entries.append(
            ClarifyEntry(
                question=req.question,
                status=STATUS_ANSWERED,
                answer=rendered,
                header=req.header,
            )
        )
    return ClarifyOutcome(tuple(entries))


def _parse_clarify_response(raw: Any) -> List[Dict[str, Any]]:
    """解析 LLM 澄清响应 → 经 ``validate_ask_user_args`` 校验的问题列表。

    任何畸形（非 JSON / need_clarify 非真 / 问题参数不合法）→ 空列表，
    调用方跳过澄清。
    """
    if not isinstance(raw, str) or not raw.strip():
        return []
    text = _CODE_FENCE_RE.sub("", raw.strip()).strip()
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, ValueError):
        return []
    if not isinstance(data, dict) or not data.get("need_clarify"):
        return []
    raw_questions = data.get("questions")
    if not isinstance(raw_questions, list):
        return []

    valid: List[Dict[str, Any]] = []
    for item in raw_questions:
        if not isinstance(item, dict):
            continue
        if validate_ask_user_args(item) is not None:
            continue
        valid.append(item)
    return valid


def _build_scout_cache_service() -> Optional[Any]:
    """构造 ScoutCacheService（M4）。settings 读取走本模块的 load_orch_settings。"""
    return build_scout_cache_service(load_orch_settings)


def _ingest_tool_facts(session_id: Optional[str], facts: list) -> None:
    """工具事实入账（M4）。settings 读取走本模块的 load_orch_settings。"""
    ingest_tool_facts(session_id, facts, load_orch_settings)


async def _scout(
    client: Any,
    message: str,
    emit: Optional[Callable[[Dict[str, Any]], Awaitable[None]]],
    clarifications: List[str],
    max_iterations: int = SCOUT_MAX_ITERATIONS,
    fallback_client: Optional[Any] = None,
    session_id: Optional[str] = None,
    system_prompt: Optional[str] = None,
    seed_text: str = "",
    use_cache: bool = True,
    diagnostics: Optional[Dict[str, Any]] = None,
) -> str:
    """只读侦察：产出分点事实清单（截断至 SCOUT_FACTS_MAX_CHARS，失败为空）。

    ``fallback_client``（一般是不带思考参数的普通客户端）：首客户端以非超时
    异常失败时，用它再试一次 —— 覆盖上游拒绝 utility 客户端思考参数的场景。

    ``session_id``：缓存 scope。侦察结果缓存命中时跳过 LLM 调用（M4）。

    M9: ``system_prompt`` 覆盖默认侦察人设 —— 路由到代码 / web 专属 scout。

    P2-Y: ``seed_text``（code 后端确定性仓库基础事实）追加进 scout 用户
    消息作为侦察起点；缓存键仍用原 goal（不改变缓存语义）。

    ``use_cache=False``：explore 回退路径不读写缓存（避免与 code 路径共用
    缓存键污染）。``diagnostics``：可选 dict，超时写入 ``timed_out=True``
    （调用方据此不再触发回退重试，防阻塞翻倍）。
    """
    await _emit(
        emit,
        {
            "state": "orch_preflight",
            "phase": "scout",
            "preflight_phase": "scout",
        },
    )

    goal = message
    if clarifications:
        bullets = "\n".join(f"- {item}" for item in clarifications)
        goal = f"{message}\n\n用户澄清结论（侦察时一并核实）:\n{bullets}"

    scout_goal = goal
    seed_block = (seed_text or "").strip()
    if seed_block:
        scout_goal = (
            f"{goal}\n\n仓库基础事实（确定性扫描，已核实，可直接作为侦察起点）:\n"
            f"{seed_block}"
        )

    # M4: 侦察缓存 —— 命中则跳过 LLM 调用，直接复用缓存 payload。
    # C7（2026-12-05）：缓存键附加工作区指纹（git HEAD + 关键文件 mtime）。
    # 2026-12-18：缓存键再附加会话隐私 scope（有会话按会话隔离，无会话落
    # "global" 桶）—— 侦察事实可能来自会话个性化记忆，不得跨会话串用。
    cache_service = _build_scout_cache_service() if use_cache else None
    cache_scope = session_id or "global"
    fingerprint = ""
    if cache_service is not None:
        try:
            from backend.orchestration.scout_cache import workspace_fingerprint

            fingerprint = workspace_fingerprint(
                _resolve_preflight_workspace(session_id)
            )
        except Exception:  # noqa: BLE001 — 指纹不可用退化为仅 goal
            fingerprint = ""
    if cache_service is not None:
        cached = cache_service.get(goal, fingerprint=fingerprint, scope=cache_scope)
        if cached is not None:
            cached_facts = str(cached.get("facts") or "").strip()[:SCOUT_FACTS_MAX_CHARS]
            await _emit(
                emit,
                {
                    "state": "orch_preflight",
                    "phase": "scout",
                    "preflight_phase": "scout",
                    "skip_reason": "scout_cache_hit",
                },
            )
            logger.debug("scout 缓存命中，跳过 LLM 调用")
            return cached_facts

    def _finalize(raw_facts: Optional[str]) -> str:
        result = (raw_facts or "").strip()[:SCOUT_FACTS_MAX_CHARS]
        if result and cache_service is not None:
            cache_service.put(
                goal=goal,
                scope=cache_scope,
                payload={"facts": result},
                fingerprint=fingerprint,
            )
        if result:
            # C6（2026-12-05）：scout 最终文本也入账（置信度 0.6 < 工具 0.8），
            # 让 planner/子代理能回读；缓存命中路径不重复入账。
            ingest_scout_text_facts(session_id, result)
        return result

    try:
        facts = await asyncio.wait_for(
            _run_scout_agent(
                client, scout_goal, max_iterations, emit=emit,
                session_id=session_id, system_prompt=system_prompt,
            ),
            timeout=_scout_timeout_s()
        )
    except TIMEOUT_ERRORS:
        logger.warning(
            "plan_preflight 侦察超时（%ss），跳过事实注入", _scout_timeout_s()
        )
        if diagnostics is not None:
            diagnostics["timed_out"] = True
        return ""
    except Exception as exc:  # noqa: BLE001 — 侦察失败不阻塞拆解
        logger.warning("plan_preflight 侦察失败，尝试普通客户端回退: %s", exc)
        if fallback_client is not None and fallback_client is not client:
            try:
                facts = await asyncio.wait_for(
                    _run_scout_agent(
                        fallback_client, scout_goal, max_iterations, emit=emit,
                        session_id=session_id, system_prompt=system_prompt,
                    ),
                    timeout=_scout_timeout_s(),
                )
            except Exception as exc2:  # noqa: BLE001 — 回退也失败则跳过事实注入
                logger.warning("plan_preflight 侦察回退失败，跳过: %s", exc2)
                return ""
            return _finalize(facts)
        return ""
    return _finalize(facts)


async def _run_scout_agent(
    client: Any,
    goal: str,
    max_iterations: int = SCOUT_MAX_ITERATIONS,
    emit: Optional[Callable[[Dict[str, Any]], Awaitable[None]]] = None,
    session_id: Optional[str] = None,
    system_prompt: Optional[str] = None,
) -> str:
    """驱动只读侦察子代理到完成，返回最终答案文本。

    构建方式与 agent_tool 的子代理一致：``SageAgent(bare=True)`` 跳过记忆
    栈与全量注册表，结构性换装只读注册表；LLM client 注入（生产为
    settings 装配，测试可 monkeypatch 本函数整体替换）。不镜像 Task/Lane
    ——侦察发生在 run 存在之前，不污染编排历史。

    M4: ``session_id`` 非空时，每轮工具结果自动提取结构化事实入账。

    M9: ``system_prompt`` 覆盖模块级 ``_SCOUT_SYSTEM_PROMPT`` —— 路由到
    代码 / web 专属 scout 时通过此参数注入不同人设，academic 走 scout_deep
    不经过本函数。

    Raises:
        任何异常向上抛出，由 ``_scout`` 统一兜底（含 wait_for 取消）。
    """
    # 惰性导入：backend.core.legacy.agent 反向依赖 backend.tools，模块顶层
    # 导入会成环（agent_tool 同款注释）。
    from backend.core.legacy.agent import SageAgent
    from backend.domain.tool_policy import ToolPolicy
    from backend.tools.agent_tool import _cleanup_subagent_workspace, build_readonly_tool_registry

    subagent = SageAgent(bare=True)
    # M5: 侦察只读工区 = 会话工作区（此前随机空 tmp 目录 → 读项目一律 path_outside_workspace）
    registry = build_readonly_tool_registry(ToolPolicy(workspace_root=str(_resolve_preflight_workspace(session_id))))
    subagent.tool_registry = registry
    subagent._owned_workspace_root = getattr(registry, "_owned_workspace_root", None)
    subagent.llm_client = client

    system_content = system_prompt or _SCOUT_SYSTEM_PROMPT
    if SCOUT_STRUCTURED_OUTPUT_TEMPLATE not in system_content:
        system_content = f"{system_content}{SCOUT_STRUCTURED_OUTPUT_TEMPLATE}"

    messages = [
        {
            "role": "system",
            "content": system_content,
        },
        {
            "role": "user",
            "content": (
                f"为以下目标的任务拆解做侦察：\n{goal}\n\n"
                "输出不超过 10 条关键事实，每条一句话并注明来源。"
            ),
        },
    ]

    # M4: 工具事实提取 —— 收集提取到的 NormalizedFact，循环结束后统一入账
    last_tool_name: Optional[str] = None
    extracted_normalized: list = []
    seen_tool_results: set = set()

    try:
        answer = ""
        # 思考节流：逐 token 的 reasoning_delta 若无节制地推送会刷屏。
        # 频率 ≤1/100ms、整轮上限 SCOUT_THINKING_MAX_EMITS 条，并跳过与上一条
        # 已推送思考文本完全相同的重复；工具事件不节流，保留实时反馈。
        last_thinking_emit_at = 0.0
        thinking_emit_count = 0
        last_thinking_text: Optional[str] = None
        async for event in subagent.run_loop(messages, max_iterations=max_iterations):
            state = getattr(event, "state", None)
            state_value = getattr(state, "value", state)
            # M4: 记录最近工具名（tool_call 事件）
            tool_call = getattr(event, "tool_call", None)
            if tool_call is not None:
                last_tool_name = _tool_name(tool_call) or None
            # M4: 工具结果自动提取事实。同一 tool_result 可能随多个事件重复
            # 投递（状态迁移 + 结果回放），按对象 id 去重，避免重复入账。
            if session_id and last_tool_name:
                tool_result = getattr(event, "tool_result", None)
                if tool_result is not None and id(tool_result) not in seen_tool_results:
                    seen_tool_results.add(id(tool_result))
                    content = getattr(tool_result, "content", "") or ""
                    if content:
                        from backend.orchestration.tool_fact_extractor import (
                            extract_facts_from_tool,
                        )

                        extracted_normalized.extend(
                            extract_facts_from_tool(last_tool_name, content)
                        )
            mapped = _scout_event_to_progress(event)
            if mapped is not None:
                if mapped["kind"] == KIND_THINKING:
                    now = time.monotonic()
                    text = mapped["text"]
                    if (
                        thinking_emit_count < SCOUT_THINKING_MAX_EMITS
                        and text != last_thinking_text
                        and (now - last_thinking_emit_at) >= SCOUT_THINKING_MIN_INTERVAL_S
                    ):
                        last_thinking_emit_at = now
                        last_thinking_text = text
                        thinking_emit_count += 1
                        await emit_plan_progress(
                            emit,
                            stage=PLAN_STAGE_SCOUT,
                            status=STATUS_PROGRESS,
                            kind=mapped["kind"],
                            text=text,
                        )
                else:
                    await emit_plan_progress(
                        emit,
                        stage=PLAN_STAGE_SCOUT,
                        status=STATUS_PROGRESS,
                        kind=mapped["kind"],
                        text=mapped["text"],
                    )
            if state_value == "done":
                answer = event.content or ""
                break
            if state_value == "failed":
                break
        # M4: 工具事实入账（fail-open：异常不阻塞侦察收尾）
        _ingest_tool_facts(session_id, extracted_normalized)
        return answer
    finally:
        _cleanup_subagent_workspace(getattr(subagent, "_owned_workspace_root", None))


__all__ = [
    "CLARIFY_TIMEOUT_ENV",
    "DEFAULT_CLARIFY_TIMEOUT_S",
    "PREFLIGHT_MASTER_ENV",
    "SCOUT_TIMEOUT_ENV",
    "preflight_master_enabled",
    "run_plan_preflight",
]
