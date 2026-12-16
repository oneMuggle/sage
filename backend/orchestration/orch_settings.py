"""``orch_settings`` — 编排执行参数配置化（P2-9）。

从持久化 ``app_settings`` 读 ``orch`` 段（camelCase keys，与前端
``OrchSettings`` interface 对齐）。旧设置无 orch 段 → 全默认，绝不抛穿。
"""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass, replace
from pathlib import PurePath
from typing import Optional

from backend.data.settings_repo import SettingsRepository
from backend.domain.tool_policy import DEFAULT_MAX_TOOL_CALLS_PER_RUN
from backend.orchestration.cascade import CASCADE_POLICIES as _CASCADE_POLICIES

logger = logging.getLogger(__name__)

#: app_settings.orch 段的 camelCase key → OrchSettings 字段名映射。
#: 与前端 src/entities/setting/types.ts 的 OrchSettings interface 对齐。
_RAW_KEYS = {
    "maxConcurrentSubagents": "max_concurrent_subagents",
    # P2-R (2026-12-16): 单 run 子代理总数上限（0 = 不限）。
    "maxTotalSubagentsPerRun": "max_total_subagents_per_run",
    "maxAggregateChars": "max_aggregate_chars",
    "maxSubagentResultChars": "max_subagent_result_chars",
    "maxRetries": "max_retries",
    "maxLaneIterations": "max_lane_iterations",
    "maxSubagentIterations": "max_subagent_iterations",
    # 键名必须与前端 OrchSettings.subagentTaskTimeoutS 逐字一致
    # (此前写成 taskTimeoutSeconds, 永远取不到值回落默认 900)。
    "subagentTaskTimeoutS": "subagent_task_timeout_s",
    "scratchRoot": "scratch_root",
    "worktreeIsolation": "worktree_isolation",
    "subagentApprovalMode": "subagent_approval_mode",
    "runTokenBudget": "run_token_budget",
    "runWallClockLimitMinutes": "run_wall_clock_limit_min",
    "maxRetryOfChains": "max_retry_of_chains",
    "maxToolCallsPerRun": "max_tool_calls_per_run",
    "maxIterations": "max_iterations",  # 2026-10-20: primary agent 迭代次数上限
    # 2026-11-01: 动态迭代预算（P1 设置页暴露）。键名与前端
    # OrchSettings 逐字一致；漏加映射会导致 UI 保存后不生效。
    "dynamicBudgetEnabled": "dynamic_budget_enabled",
    # 2026-11-04: 预算模式显式开关（auto | fixed），取代旧版
    # 「maxIterations == 25」哨兵。老数据无此键时由 dynamicBudgetEnabled 推导。
    "budgetMode": "budget_mode",
    "budgetSimple": "budget_simple",
    "budgetMedium": "budget_medium",
    "budgetComplex": "budget_complex",
    "budgetLong": "budget_long",
    "budgetHardCap": "budget_hard_cap",
    "budgetMaxExtensions": "budget_max_extensions",
    "planPreflightEnabled": "plan_preflight_enabled",
    "planScoutEnabled": "plan_scout_enabled",
    "allowDeepDecomposition": "allow_deep_decomposition",
    # 2026-10-27: 计划前置 / Planner 迭代预算（Scout 立即生效；Planner 为
    # 阶段 2.1 ReAct 接入后的预配置）。键名与前端 OrchSettings 逐字一致。
    "maxScoutIterations": "max_scout_iterations",
    "maxPlannerIterations": "max_planner_iterations",
    # 2026-10-28: ask_user_question 工具的可配置限制。键名与前端 OrchSettings 逐字一致。
    "maxConsecutiveUnansweredQuestions": "max_consecutive_unanswered_questions",
    "minOptionsPerQuestion": "min_options_per_question",
    "maxOptionsPerQuestion": "max_options_per_question",
    "maxClarifyQuestionsInPrompt": "max_clarify_questions_in_prompt",
    "maxClarifyQuestionsPerRound": "max_clarify_questions_per_round",
    # 2026-12-03: 智能体能力优化（事实账本 / 侦察缓存 / 前缀缓存闸门 /
    # 复杂任务强制审批）。键名与前端 OrchSettings 逐字一致。
    "factLedgerEnabled": "fact_ledger_enabled",
    "scoutCacheEnabled": "scout_cache_enabled",
    "scoutCacheTtlHours": "scout_cache_ttl_hours",
    "promptCacheGateEnabled": "prompt_cache_gate_enabled",
    "requirePlanApprovalComplex": "require_plan_approval_complex",
    # 2026-12-04: 级联失败策略（fail / skip / continue）。
    "cascadePolicy": "cascade_policy",
}

#: 迭代预算类 int 字段的下界。0/负值会让 ReAct 循环零次执行
#: (``for i in range(0)``) 立即判定 ``max_iterations_exceeded`` —— 侦察静默
#: 失效（无异常、无日志），比崩溃更难排查。前端 NumberField 有 ``min={1}``
#: 守卫，但 API 可绕过 UI 直写，故后端在此钳制。
#: 注意：``max_iterations``（全局上限）不在此表 —— 其 0 有"按各 agent
#: 分别设置"的独立语义，不能钳。
_INT_MIN_BOUNDS = {
    "max_scout_iterations": 1,
    "max_planner_iterations": 1,
    # 2026-10-28: ask_user_question 限制的下界。0/负值无意义。
    "max_consecutive_unanswered_questions": 1,
    "min_options_per_question": 1,
    "max_options_per_question": 1,
    "max_clarify_questions_in_prompt": 1,
    "max_clarify_questions_per_round": 1,
    # 2026-11-01: 动态迭代预算。各档预算/硬顶至少 1；自动延长次数 0 表示
    # 不自动延长（到软预算即停止），因此下界为 0。
    "budget_simple": 1,
    "budget_medium": 1,
    "budget_complex": 1,
    "budget_long": 1,
    "budget_hard_cap": 1,
    "budget_max_extensions": 0,
    # 2026-12-03: 侦察缓存 TTL 下界 1 小时。0/负值会让缓存永不过期
    # （expires_at <= now 恒真 → 永 miss）或立即全失效，无中间态。
    "scout_cache_ttl_hours": 1,
}

#: str 枚举字段 —— 不走 ``_sanitize_scratch_root``（该清洗面向目录名，
#: 枚举语义由 load_orch_settings 末尾的白名单校验兜底）。
_STR_ENUM_FIELDS = frozenset(
    {"subagent_approval_mode", "budget_mode", "cascade_policy"}
)

#: 预算模式值域：auto = 任务分级 + 自动延长；fixed = max_iterations 硬上限。
BUDGET_MODES = ("auto", "fixed")

#: 级联失败策略值域（定义源在 ``orchestration.cascade``）——
#: fail = 下游判死（默认）；skip = 下游标记跳过；continue = 仅记录不阻断。
CASCADE_POLICIES = _CASCADE_POLICIES


@dataclass
class OrchSettings:
    max_concurrent_subagents: int = 4
    #: P2-R (2026-12-16): 单 run 子代理总数上限（0 = 不限）。由全局容量
    #: governor 按 run_id（或 stream_id）计数，超限任务/调用显式拒绝。
    max_total_subagents_per_run: int = 24
    max_aggregate_chars: int = 120 * 1024
    max_subagent_result_chars: int = 50 * 1024
    max_retries: int = 2
    max_lane_iterations: int = 8
    #: 子代理（agent_tool）单次委派的 ReAct 迭代预算。默认 6 与原
    #: ``agent_tool.SUBAGENT_MAX_ITERATIONS`` 常量一致，仅开放可配。
    max_subagent_iterations: int = 6
    scratch_root: str = "orch_scratch"
    worktree_isolation: bool = False
    #: live-events P1: 新 run 的子代理审批模式默认值 —— "ask"（逐次审批，
    #: 审批请求转发前端）| "auto"（非危险工具自动批准，危险仍转人工）。
    #: run 级可在任务树头部经 ``POST /orch/runs/{id}/approval-mode`` 随时
    #: 切换（仅当前 run 生效，不持久化）。
    subagent_approval_mode: str = "ask"
    #: O2 (2026-09-08): 编排子任务 wall-clock 超时（秒）。0 = 关闭。
    #: 此前子任务只受 profile 迭代上限 × LLM 单请求超时兜底，无墙钟上限 ——
    #: 卡死的子任务会占住并发信号量拖垮整个 run。超时经 asyncio.wait_for
    #: 取消内层协程（与 agent_tool 异步通路的 L12 根修同一语义）。
    subagent_task_timeout_s: int = 900
    #: BU1 (round11): run 级 token 预算（该 run 首次派发起，本 session 累计
    #: total_tokens 上限）。0 = 关闭（默认，保持现状）。触顶后剩余任务经
    #: run 级取消通道收口，conductor 下一批派发被拒（budget_exceeded）。
    run_token_budget: int = 0
    #: BU11 (round21): run 级墙钟上限（分钟）。0 = 关闭（默认）。超限时剩余
    #: 任务经 run 级取消通道收口，归因 wall_clock_exceeded。
    run_wall_clock_limit_min: int = 0
    #: RD14 (round22): 每 run 重派（retry_of）上限 —— 防止 conductor 误判
    #: 时无限链式重派（t3←t2←t1…），token/时长成本失控。超限降级普通任务。
    max_retry_of_chains: int = 10
    #: 单 run 工具调用总数守卫（串行路径 + 并行批次累计）。
    #: 与 ``ToolPolicy.max_tool_calls_per_run`` 同源语义，此处开放 UI 可调。
    #: 默认 100（与 ToolPolicy dataclass 默认一致）。0 = 不限制。
    max_tool_calls_per_run: int = 100
    #: Primary agent 迭代次数上限（2026-10-20 新增）。覆盖 AgentProfile 的
    #: 硬编码 max_iterations，允许用户在 UI 中调整。默认 25（与 profiles.py
    #: primary profile 一致）。0 = 使用 profile 默认值。
    max_iterations: int = 25
    #: 2026-11-01: 动态迭代预算总开关（P1 设置页暴露）。
    #: 关闭后 run_loop 回到固定 max_iterations 行为（仍可用 env 强制关闭）。
    dynamic_budget_enabled: bool = True
    #: 2026-11-04: 预算模式显式开关（auto | fixed），取代旧版
    #: 「maxIterations == 25」哨兵 —— 用户改任何其它值都会静默关闭动态预算。
    #: auto = 按任务分级给初始预算、到上限后再按进度审计自动延长；
    #: fixed = 直接采用 max_iterations 作为硬上限。
    budget_mode: str = "auto"
    #: 各档初始预算（simple/medium/complex/long）。到软预算后由进度审计
    #: 决定自动延长或带原因停止；见 backend/core/legacy/iteration_budget.py。
    budget_simple: int = 20
    budget_medium: int = 80
    budget_complex: int = 200
    budget_long: int = 400
    #: 自动延长硬顶（任何情况下不超过该值）。
    budget_hard_cap: int = 1000
    #: 单 run 自动延长次数上限；0 = 不自动延长（到达软预算即停止）。
    budget_max_extensions: int = 3
    #: 计划前置 (2026-09-19): multi 拆解前的澄清+侦察总开关。关闭后拆解
    #: 行为与 2026-09-19 之前完全一致（decompose_request(context=None)）。
    #: env 总闸 ``SAGE_ORCH_PLAN_PREFLIGHT``（tests conftest 置 0）优先于本值。
    plan_preflight_enabled: bool = True
    #: 计划前置 (2026-09-19): 侦察先行单独开关（澄清不受它控制；总闸关闭
    #: 时两者皆停）。侦察有独立墙钟 env ``SAGE_ORCH_SCOUT_TIMEOUT``。
    plan_scout_enabled: bool = True
    #: M3.3: 允许 Planner 为复杂任务输出子任务层级（parent_task_id）。
    #: 关闭（默认）时提示词要求平铺拆解。
    allow_deep_decomposition: bool = False
    #: 2026-10-27: 侦察子代理的 ReAct 迭代预算。此前硬编码为
    #: ``plan_preflight.SCOUT_MAX_ITERATIONS``（4）；开放 UI 可调后由
    #: ``run_plan_preflight`` 透传给 ``_scout``。默认 4 保持既有行为。
    max_scout_iterations: int = 4
    #: 2026-10-27: Planner 的 ReAct 迭代预算 —— 预配置。Planner 当前是单次
    #: ``llm_client.complete``，本值在阶段 2.1 接入只读工具循环后消费。
    #: 默认 8 为总方案建议值；当前不产生任何运行效果。
    max_planner_iterations: int = 8
    # 2026-10-28: ask_user_question 工具的可配置限制。
    #: 连续未应答提问上限。超过后 agent 停止提问并直接推进任务。默认 3。
    max_consecutive_unanswered_questions: int = 3
    #: 每次提问的最小选项数。默认 2。
    min_options_per_question: int = 2
    #: 每次提问的最大选项数。默认 4。
    max_options_per_question: int = 4
    #: 系统提示中的澄清问题数引导（软限制）。默认 2。
    max_clarify_questions_in_prompt: int = 2
    #: 计划前置澄清步骤每轮最多提问数。默认 3。
    max_clarify_questions_per_round: int = 3
    #: 2026-12-03: 事实账本开关。开启后 scout 侦察到的结构化事实写入
    #: ``orch_facts``，支持跨会话复用与矛盾检测。关闭则只走原有一次性列表。
    fact_ledger_enabled: bool = True
    #: 2026-12-03: 侦察结果缓存开关。命中缓存时跳过 scout LLM 调用。
    scout_cache_enabled: bool = True
    #: 2026-12-03: 侦察缓存有效期（小时）。默认 24。
    scout_cache_ttl_hours: int = 24
    #: 2026-12-03: 前缀缓存闸门。开启后 wave 内首批派发串行化一个，
    #: 让首个请求把共享前缀写入 provider prompt cache，后续请求命中。
    prompt_cache_gate_enabled: bool = True
    #: 2026-12-03: 复杂任务强制审批。开启后 complexity 判定为 complex 的
    #: 计划必须经用户确认才能派发。默认关闭（保持既有行为）。
    require_plan_approval_complex: bool = False
    #: 2026-12-04: 级联失败策略（fail / skip / continue）。默认 fail ——
    #: 上游失败时下游直接判死，与接入前行为一致。
    cascade_policy: str = "fail"


def load_orch_settings() -> OrchSettings:
    """从持久化 app_settings 读 orch 段，缺省回落默认值。

    单键读取 + 类型守卫：orch 段是用户可控 JSON，单个坏键只回落该键默认，
    不因一个坏键把整段丢弃（防御 load_orch_settings 上游的脏数据）。
    """
    try:
        raw = SettingsRepository().get_json("app_settings") or {}
        orch = raw.get("orch", {}) if isinstance(raw, dict) else {}
    except Exception:  # noqa: BLE001 — 读配置失败回落默认，绝不抛穿
        orch = {}
    settings = OrchSettings()
    for camel, field_name in _RAW_KEYS.items():
        value = orch.get(camel)
        current = getattr(settings, field_name)
        if value is None:
            continue
        if isinstance(current, bool):
            if not isinstance(value, bool):
                continue
            settings = replace(settings, **{field_name: value})
        elif isinstance(current, int):
            if not isinstance(value, int) or isinstance(value, bool):
                continue
            lower_bound = _INT_MIN_BOUNDS.get(field_name)
            if lower_bound is not None and value < lower_bound:
                logger.warning(
                    "orch 设置 %s=%s 低于下界 %s，已钳制",
                    field_name,
                    value,
                    lower_bound,
                )
                value = lower_bound
            settings = replace(settings, **{field_name: value})
        elif isinstance(current, str) and isinstance(value, str):
            if field_name in _STR_ENUM_FIELDS:
                settings = replace(settings, **{field_name: value})
            else:
                settings = replace(
                    settings, **{field_name: _sanitize_scratch_root(value, current)}
                )
    # live-events P1: 审批模式白名单校验（str 分支通用清洗不覆盖枚举语义）。
    if settings.subagent_approval_mode not in ("ask", "auto"):
        settings = replace(settings, subagent_approval_mode="ask")
    # 2026-11-04: 预算模式白名单 + 老数据迁移。budgetMode 缺失（升级前写入
    # 的设置）时由 dynamicBudgetEnabled 推导，保持升级前语义不变。
    if settings.budget_mode not in BUDGET_MODES:
        settings = replace(settings, budget_mode="auto")
    if "budgetMode" not in orch:
        settings = replace(
            settings,
            budget_mode="auto" if settings.dynamic_budget_enabled else "fixed",
        )
    # 2026-12-04: 级联策略白名单校验 —— 非法值回落 fail（下游判死），
    # 与接入前行为一致，避免脏配置把下游任务全部放行。
    if settings.cascade_policy not in CASCADE_POLICIES:
        settings = replace(settings, cascade_policy="fail")
    return settings


def _sanitize_scratch_root(value: str, fallback: str) -> str:
    """约束 scratch_root 为安全相对单目录名。

    拒绝绝对路径、含 ``..`` 的穿越、空字符串、以及带路径分隔符的多段
    输入。无效值回落为调用方传入的默认值，保证编排写入目录始终在
    预期数据目录内。
    """
    if not value:
        return fallback
    if PurePath(value).is_absolute():
        return fallback
    if ".." in value.split("/"):
        return fallback
    if "/" in value or "\\" in value:
        return fallback
    return value


#: ``resolve_tool_call_budget`` 最末兜底值 —— 与 ToolPolicy 默认对齐。
#: orch_settings 为工具调用预算单一事实源（env > UI > 默认）。
_DEFAULT_FALLBACK_BUDGET = DEFAULT_MAX_TOOL_CALLS_PER_RUN


def resolve_tool_call_budget(fallback: Optional[int] = None) -> int:
    """解析单-run 工具调用预算 —— 统一优先级链。

    优先级（高→低）：
      1. env ``SAGE_MAX_TOOL_CALLS_PER_RUN``（CI/测试覆盖用）
      2. ``OrchSettings.max_tool_calls_per_run``（UI 可调，持久化到 app_settings）
      3. ``fallback`` 参数（默认 100，与 ``ToolPolicy.DEFAULT_MAX_TOOL_CALLS_PER_RUN``
         保持一致；调用方可传入自己的 ``tool_policy.max_tool_calls_per_run``）

    ``OrchSettings`` 与 env 值必须 ≥ 1 才采纳，否则回落下一层（与
    ``core/legacy/agent.py`` 的 legacy 行为一致；0 不视为"不限"而是回落）。
    永不抛错 —— 任何读取异常回落 ``fallback``。
    """
    default_fallback = fallback if fallback is not None else _DEFAULT_FALLBACK_BUDGET
    # 1) env 覆盖
    raw_env = os.environ.get("SAGE_MAX_TOOL_CALLS_PER_RUN", "").strip()
    if raw_env:
        try:
            env_val = int(raw_env)
            if env_val >= 1:
                return env_val
            logger.warning(
                "env SAGE_MAX_TOOL_CALLS_PER_RUN=%r 非法（<1）,回落 orch/policy",
                raw_env,
            )
        except ValueError:
            logger.warning(
                "env SAGE_MAX_TOOL_CALLS_PER_RUN=%r 非法（非整数）,回落 orch/policy",
                raw_env,
            )
    # 2) UI 可调路径：从 app_settings 读 OrchSettings
    try:
        orch = load_orch_settings()
        orch_val = getattr(orch, "max_tool_calls_per_run", 0)
        if isinstance(orch_val, int) and orch_val >= 1:
            return orch_val
    except Exception as exc:  # noqa: BLE001 — 读设置失败回落 fallback
        logger.debug("OrchSettings 读取失败，回落 fallback: %s", exc)
    # 3) fallback（默认 100）
    return default_fallback
