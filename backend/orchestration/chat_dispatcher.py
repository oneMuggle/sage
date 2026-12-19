"""ChatDispatcher — 轻量子 agent 执行器（Multi-Agent Orchestration 方案 C）。

conductor（主 LLM）经 ``dispatch_subagents`` 工具调用本 dispatcher，把
``[{task_id, agent_id, goal}]`` 并行派发给子 agent。Wave 1（P0-1/P0-3）起子任务经
``LaneExecutor`` 执行：每个子任务在 lane_registry 产生 lane 镜像，
``RecoveryPolicy(on_failure="retry", max_retries=2)`` 提供重试，重试次数
回填 task_status 事件的 ``retry_count`` 字段；子 agent 以
``ToolPolicy(workspace_root=<scratch_dir>)`` 构建，文件工具被锁进
``<data_dir>/orch_scratch/<run_id>/<task_id>`` 隔离目录。task_status 事件
仍推送 entry_queue，前端进度可视化字段保持兼容。
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import shutil
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from backend.data.database import get_database
from backend.domain.orch_events import RunEvent, RunEventType, make_event
<<<<<<< HEAD
=======
from backend.orchestration.agent_executor import wrap_agent_runner
>>>>>>> origin/main
from backend.orchestration.cascade import (
    CASCADE_POLICIES,
    TERMINAL_STATUSES as _TERMINAL_STATUSES,
    apply_cascade_failure,
)
from backend.orchestration.events import EventRecorder
from backend.orchestration.executor import LaneExecutor
from backend.orchestration.lane_registry import LaneRegistry
from backend.orchestration.models import Lane, RecoveryPolicy, Task, TaskPacket
from backend.orchestration.orch_settings import OrchSettings, load_orch_settings
from backend.orchestration.pause_state import PauseState
from backend.orchestration.plan_approval_gate import enforce_plan_approval
from backend.orchestration.plan_hierarchy import HierarchyError, normalize_task_hierarchy
from backend.orchestration.plan_revisions import record_plan_revision
from backend.orchestration.planner import normalize_plan_acceptance
from backend.orchestration.prompt_cache_gate import PromptCacheGate
from backend.orchestration.report_schema import Assertion
from backend.orchestration.run_event_adapter import build_run_event_sink
from backend.orchestration.subagent_capacity import get_subagent_governor
from backend.orchestration.subagent_events import SubagentEventSink
from backend.orchestration.subagent_messaging import SubagentMessagingMixin
from backend.orchestration.subagent_runner import (
    SubagentRunner,
    run_lane_accepts_backoff,
    run_lane_accepts_on_retry,
    run_lane_with_retry,
)
from backend.orchestration.subagent_settlement import (
    TRUST_NOTICE,
    wrap_subagent_result,
)
from backend.orchestration.task_board import TaskBoard
from backend.orchestration.task_registry import TaskRegistry
from backend.orchestration.topology import (
    DependencyCycleError,
    build_waves,
    find_cycle,
)
from backend.orchestration.transcript import TaskTranscriptRecorder
from backend.orchestration.wave_progress import (
    wave_completed_event,
    wave_started_event,
)
from backend.orchestration.write_scope import annotate_plan_write_overlaps
from backend.services.usage_tracker import set_current_run_id, set_current_task_id

logger = logging.getLogger(__name__)

#: 并发上限 —— 子 agent 同时执行数（多出的排队等待）。
MAX_CONCURRENT_SUBAGENTS = 4

#: M2.2: 同一 run 内并存的后台派发上限（collect 一次收全部在飞派发）。
MAX_CONCURRENT_BACKGROUND_DISPATCHES = 4

#: M3.2: 每 run 注入 conductor 的失败 re-plan 提示上限（防刷屏）。
MAX_REPLAN_HINTS_PER_RUN = 3

#: 单子结果截断上限 —— 聚合 markdown 进 conductor 上下文，防止灌爆。
MAX_SUBAGENT_RESULT_CHARS = 50 * 1024

#: 聚合 markdown 总上限（F3 2026-08-12）—— maxItems 放宽到 8 后，8 项最坏
#: 8×50KB=400KB，必须整体兜底，防止一次性灌爆 conductor 上下文。
MAX_AGGREGATE_CHARS = 120 * 1024

#: task_status.output_preview 上限（UI 展开预览）。
MAX_OUTPUT_PREVIEW_CHARS = 500

#: C1（2026-12-05）：上游任务结果注入下游 prompt —— 单条 / 总体字符上限。
UPSTREAM_ITEM_MAX_CHARS = 1200
UPSTREAM_TOTAL_MAX_CHARS = 4000

#: Wave 2 Minor 2 fix (2026-08-14): 防御性 retry 循环上限 —— 防未来 executor
#: 退化（一直返回 retrying）导致 _run_subagent 无限循环 hang。
MAX_LANE_ITERATIONS = 8

#: L2 (2026-08-23): followup 降级提示 —— 追加到聚合 markdown 对应子任务块尾部，
#: 让 conductor 明确"拿到的是新任务结果而非续聊上下文"，避免误以为续聊已生效。
_FOLLOWUP_DEGRADED_NOTE = (
    "\n[注意] followup 已降级为新任务（父任务不存在/未完成/自指），"
    "本次结果不含续聊上下文。"
)

#: 编排语义判定 prompt（轻量二分类）：LLM 只需回答 multi / single。
_CLASSIFY_PROMPT = """判断以下用户消息是否需要多 agent 协作（拆解为多个子任务、由不同角色并行执行）才能最好地完成。
只需返回一个词：multi 或 single。
- multi：复杂任务、多步骤、需要搜集资料/研究/并行工作。例如"我需要学习量化交易，先搜集相关资料后，整理一份学习资料和操作指南"。
- single：简单问答、单步请求。例如"今天天气怎么样"、"解释什么是递归"。

用户消息: {message}

答案:"""

#: scratch 根目录名（data_dir 下）。
SCRATCH_ROOT = "orch_scratch"

#: worktree 根目录名（data_dir 下）—— 创建（_create_worktree_for）与
#: 崩溃残留清扫（_sweep_stale_worktrees）共用，保证路径推导一致。
WORKTREES_ROOT = "orch_worktrees"

#: A4 留存 worktree 的过期天数 —— 超过后按崩溃残留清扫
#: （_sweep_stale_worktrees 过期兜底；decision 路由对丢失 worktree 降级归档）。
WORKTREE_RETAIN_DAYS = 7

# 安全修复波 (2026-08-23): run_id 白名单 —— 客户端可控（ChatRequest.run_id /
# plan_override 路径无格式校验），却拼进 worktree/scratch 路径并参与
# ``shutil.rmtree``。不设白名单时 ``run_id="../../victim"`` 可路径穿越删除
# 任意目录；同 run_id 双活还会误删并发 run 的 worktree。首字符限字母数字
# （封死 ``-`` 开头被 git 当 flag、``.``/``_`` 开头歧义），后续允许字母数字、
# 下划线、连字符，上限 128 字符。生产生成值 ``orch-<uuid4>`` 天然合规。
_RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")

#: task_id 白名单 —— 与 run_id 同策略，防止 ``../../`` 路径穿越。
#: 生产值来自 LLM 计划（``t1``..``tN``）或自分配计数器，格式严格可控。
_TASK_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")

#: Phase 3 (2026-10-28): auto_confirm 步骤等待用户应答的上限秒数。
#: 超时按 abort 收口 —— 避免用户离开后 run 永久挂起。
STEP_CONFIRM_TIMEOUT_SECONDS = 600

#: Phase 3 (2026-10-28): 终态集合 —— ``in_flight`` 计算、级联取消、
#: ``task_status`` 终态分支统一引用。``skipped``（用户跳过 auto_confirm 步骤）
#: 必须与 done/failed/cancelled 同属终态，否则 dispatcher 会误判"仍在并行运行"。
#: 定义迁至 ``orchestration.cascade``（M7），与级联策略共用同一事实源。


async def _classify_orchestration_mode(
    message: str,
    orchestration_mode: str,
    llm_client: Optional[Any] = None,
) -> str:
    """语义判定消息是否进编排（multi）还是单 agent（single）。

    - ``force_multi`` / ``force_single``：用户 override，直接定，跳过 LLM
    - ``template:<id>``：模板即强制编排 → ``multi``（跳过 LLM；模板不存在
      时降级 single 由 decompose 层负责，这里不校验存在性）
    - ``auto``：轻量 LLM 二分类；无 client / 失败 → ``single``（= 没开编排）

    这是 tool-toggle 门的判定源：mode=single 时 producer 不注册
    dispatch_subagents 工具（简单任务在结构上无法被过度拆解）。
    """
    # P2-8 (2026-08-14): template:<id> 即强制编排 —— 跳过 LLM 二分类。
    # 模板存在性在 decompose_from_template 校验（不存在 → 降级 single）。
    if orchestration_mode.startswith("template:"):
        return "multi"
    if orchestration_mode == "force_multi":
        return "multi"
    if orchestration_mode == "force_single":
        return "single"
    if llm_client is None:
        return "single"
    # str.replace, NOT .format(): user message may contain literal { / }
    # (JSON / code snippets / template strings) which would make .format()
    # raise KeyError/IndexError and silently downgrade to single with a
    # misleading "判定失败" log.
    prompt = _CLASSIFY_PROMPT.replace("{message}", message)
    try:
        # 惰性导入避免导入环；注入的 client（多为 utility 客户端，带思考参数）
        # 失败时 helper 会回退不带思考参数的普通客户端再试一次，避免上游拒绝
        # reasoning_effort 时编排被静默关掉。
        from backend.orchestration.llm_factory import complete_with_plain_fallback

        response = await complete_with_plain_fallback(prompt, client=llm_client)
        return "multi" if "multi" in (response or "").strip().lower() else "single"
    except Exception as exc:  # noqa: BLE001 — 判定失败必须降级，绝不阻塞聊天
        logger.warning("编排语义判定失败，降级 single: %s", exc)
        return "single"


def _safe_depth(value: Any) -> int:
    """把计划里的 depth 安全转成非负整数 —— 手写 plan_json 可能是字符串或 None。

    解析失败一律回落 0（层级是展示信息，绝不因脏值让任务派发/取消失败）。
    """
    try:
        depth = int(value)
    except (TypeError, ValueError):
        return 0
    return max(0, depth)


@dataclass
class ChatTaskState:
    """单个子任务的可变状态（dispatcher 内存态，不落库）。"""

    task_id: str
    agent_id: str
    goal: str
    output_schema: Optional[Dict[str, Any]] = None
    parent_task_id: Optional[str] = None
    status: str = "queued"  # queued|running|done|failed
    output: Optional[str] = None
    error: Optional[str] = None
    started_at: Optional[float] = None
    finished_at: Optional[float] = None
    retry_count: int = 0
    # L2 (2026-08-23): followup_of 已携带但无法建立父依赖（不存在/未完成/自指）
    # → 降级为普通新任务并置位，聚合时对 conductor 显式提示不含续聊上下文。
    followup_degraded: bool = False
    # RD2 (round10): 重派原语 —— 本任务重派自哪个已失败/被取消的任务（继承
    # 其 scratch 现场 + error 注入 retry_hint）。None = 普通任务/降级。
    retry_of: Optional[str] = None
    # live-events P0: 派发本次批次的 conductor 工具调用 ID —— 前端聊天流内
    # 把 subagent_event 实时步骤关联到 "Delegate <goal>" 卡片的关联键。
    parent_tool_call_id: Optional[str] = None
    # Round 4 (2026-09-19, orch-acceptance-review-plan): 自动验收摘要
    # （executor 回传：{"all_passed": bool, "checks": [...]}）。None = 未跑
    # 验收（disabled / reviewer lane）。advisory 语义不变：不翻转任务结论。
    acceptance: Optional[Dict[str, Any]] = None
    # 任务层级：计划声明的父任务 ID。仅用于归属与展示，**不参与调度**；
    # 执行依赖一律由计划的 depends_on 决定（spec 2026-09-19 §设计原则）。
    depth: int = 0
    # 续聊父任务（由 followup_of 解析而来）：与计划层级父任务是两个概念 ——
    # 只有它构成隐式执行依赖并继承父任务对话历史。
    followup_parent_id: Optional[str] = None
    # M7（2026-12-04）：本任务的级联策略覆盖（fail/skip/continue）。
    # None = 跟随 ``OrchSettings.cascade_policy`` 全局默认。
    cascade_policy: Optional[str] = None
    # P2（2026-12-18）：计划验收标准（模板/LLM acceptance）—— 透传给
    # task_review / 计划级 reviewer 核对清单；None = 无。
    acceptance_criteria: Optional[str] = None
    # P2-S（2026-12-16）：子代理运行中 report 工具汇报（子→父）——
    # 进聚合块 / background_snapshot / conductor 系统通知。
    reports: Optional[List[Dict[str, Any]]] = None


def build_acceptance_block(states: Iterable[ChatTaskState]) -> str:
    """Round 4 (2026-09-19): 子任务验收摘要 → reviewer 输入区块。

    - 无任何验收记录（disabled / reviewer lane / 旧结果）→ 空串，
      review 目标与现状完全一致；
    - 有记录 → 头部统计 + 未通过明细行（task_id + check 名 + 摘要截断）；
    - 纯展示层组装，不做任何裁决（verdict 仍由 reviewer assertions 决定）。
    """
    entries: List[Tuple[str, Dict[str, Any]]] = []
    for state in states:
        acc = getattr(state, "acceptance", None)
        if isinstance(acc, dict) and acc.get("checks"):
            entries.append((getattr(state, "task_id", "?"), acc))
    if not entries:
        return ""
    failed_lines: List[str] = []
    failed_tasks = 0
    for task_id, acc in entries:
        failed = [
            c for c in acc.get("checks", [])
            if isinstance(c, dict) and not c.get("passed") and not c.get("skipped")
        ]
        if not failed:
            continue
        failed_tasks += 1
        detail = "; ".join(
            f"{c.get('name', 'check')}（{(c.get('summary') or '')[:120]}）"
            for c in failed
        )
        failed_lines.append(f"- [{task_id}] 验收未通过：{detail}")
    header = (
        f"本轮 {len(entries)} 个子任务执行了自动验收检查，"
        f"其中 {failed_tasks} 个存在未通过项。"
    )
    lines = ["## 验收检查结果", "", header]
    lines.extend(failed_lines)
    return "\n".join(lines)


def build_template_acceptance_block(states: Iterable[ChatTaskState]) -> str:
    """P2（2026-12-18）：计划验收标准 → 计划级 reviewer 输入区块。

    逐任务列出结构化 acceptance（来自计划模板/LLM acceptance 字段）；无任何
    条目返回空串（既有 review 目标逐字不变）。
    """
    lines: List[str] = []
    for state in states:
        criteria = getattr(state, "acceptance_criteria", None)
        if isinstance(criteria, str) and criteria.strip():
            tid = getattr(state, "task_id", "?")
            lines.append(f"- [{tid}] {criteria.strip()[:300]}")
    if not lines:
        return ""
    return (
        "## 模板验收标准\n"
        "以下为计划步骤声明的验收标准（逐项核对实现是否满足）：\n"
        + "\n".join(lines)
    )


# P2-9 (2026-08-14): 进程内活动 dispatcher 注册表 —— 供 run 级 cancel 端点
# 定位并置位取消事件。producer 在构造后注册、finally 注销（长连接结束即删）。
# live-events P1: 审批模式端点 / 审批 resolved 回填也经此定位 dispatcher。
_ACTIVE_DISPATCHERS: Dict[str, ChatDispatcher] = {}

#: 子代理审批模式合法取值（live-events P1）。
_APPROVAL_MODES = ("ask", "auto")


class ChatDispatcher(SubagentMessagingMixin):
    """并行执行子任务并向聊天流推送 task_status 事件的轻量调度器。"""

    def __init__(
        self,
        stream_id: str,
        entry_queue: asyncio.Queue[Dict[str, Any]],
        run_id: str,
        llm_config: Optional[Dict[str, Any]] = None,
        lane_registry: Optional[Any] = None,
        task_registry: Optional[Any] = None,
        event_recorder: Optional[EventRecorder] = None,
        total_tasks: Optional[int] = None,
        settings: Optional[OrchSettings] = None,
        workspace_root: Optional[str] = None,
        event_hub: Optional[Any] = None,
        session_id: Optional[str] = None,
        step_confirm: bool = False,
        # P2-U（2026-12-16）：权限快照 getter —— 首次派发时调用一次并从
        # 父 agent 捕获快照钉死（整 run 复用；None = 不启用快照，旧行为）。
        permission_snapshot_getter: Optional[Any] = None,
    ) -> None:
        # 安全修复波 (2026-08-23): 白名单校验必须在任何副作用（DB 连接、
        # worktree 清扫）之前 —— 非法 run_id 直接拒绝构造。
        if not _RUN_ID_RE.fullmatch(run_id):
            raise ValueError(f"非法 run_id: {run_id!r}")
        self.stream_id = stream_id
        self.entry_queue = entry_queue
        self.run_id = run_id
        self.llm_config = llm_config
        # P2-U（2026-12-16）：权限快照 —— 首次派发时经 getter 从父 agent
        # 捕获并钉死（整 run 复用；mid-run settings 改动不影响子任务）。
        self._permission_snapshot_getter = permission_snapshot_getter
        self._permission_snapshot: Optional[Any] = None
        # P2-9 (2026-08-14): 执行参数配置化 —— 模块常量改实例引用。
        # 不传 → load_orch_settings() 从持久化 app_settings 回落默认。
        self.settings = settings or load_orch_settings()
        # P0-1：子任务经 LaneExecutor 执行（lane 镜像 + RecoveryPolicy 重试）。
        self.lane_registry = lane_registry or LaneRegistry()
        self.task_registry = task_registry or TaskRegistry()
        self.event_recorder = event_recorder or EventRecorder()
        # P0-2：总任务数门控 —— 达到 plan 总量后跑 reviewer 验证环（Task 5）。
        self.total_tasks = total_tasks
        self.workspace_root = workspace_root
        self._worktree_dirs: List[Path] = []
        self._states: Dict[str, ChatTaskState] = {}
        self._histories: Dict[str, List[Dict[str, Any]]] = {}
        self._semaphore = asyncio.Semaphore(self.settings.max_concurrent_subagents)
        # M5 (2026-12-04): 前缀缓存闸门 —— 串行化 wave 首批派发，让首个请求把
        # 共享前缀写入 provider prompt cache，其余任务命中缓存降低 token 成本。
        self._cache_gate = PromptCacheGate(
            enabled=self.settings.prompt_cache_gate_enabled
        )
        # F1 (2026-08-12): run 内全局递增的 task 计数器。修复前每次 dispatch
        # 调用都从 t1 重编号，与 producer 计划的全局编号 t1..tN 错位 —— 前端
        # 按 task_id 合并 status，计划 t4-t6 永远收不到更新（UI 恒显 3/6）。
        self._next_task_index = 0
        # Wave 2 P1-4: repo 复用 LaneRepository 模式（self.db = get_database()）。
        # 构造不接 db_path —— 测试经 SAGE_DB_PATH env + 重置 _db 单例切 tmp DB。
        from backend.data.orch_run_repo import OrchRunRepository
        from backend.data.orch_task_repo import OrchTaskRepository

        self._orch_run_repo = OrchRunRepository()
        self._orch_task_repo = OrchTaskRepository()
        # P2-T: 持久化协作任务板 —— write-ahead claim（开跑前落 claim，终态释放）+
        # 有界续跑账本（lane_recovery 恢复路径共用同一 TaskBoard）。
        self._task_board = TaskBoard(repo=self._orch_task_repo)
        self._claim_owner = f"dispatcher:{self.run_id}:{id(self)}"
        # O3 (2026-09-08): 会话归因 —— 透传给 SubagentRunner → child.run_loop
        # → llm_client，让子代理 LLM 消耗落 usage_events.session_id（此前
        # 恒 NULL，会话级花费统计不含子代理）。init_orch_run 兜底再赋值。
        self.session_id = session_id
        # O1 (2026-09-08): steering 边界投递的 repo（构造失败降级 None，
        # 投递整体跳过 —— steering 是增强能力，绝不阻塞派发）。
        try:
            from backend.data.orch_context_repo import OrchestrationContextRepository

            self._context_repo = OrchestrationContextRepository()
        except Exception as exc:  # noqa: BLE001 — 降级铁律
            logger.debug("orch context repo 初始化失败，steering 投递停用: %s", exc)
            self._context_repo = None
        # Wave 2 P1-4 (2026-08-14): review 一次性守卫 —— 防重复 review 触发
        # IntegrityError（同一 run 二次 review 会撞唯一约束）；_first_dispatch_at
        # 记录首次 dispatch 时间（resume 场景前端展示用）。
        self._reviewed: bool = False
        self._first_dispatch_at: Optional[float] = None
        # P2-7 (2026-08-14): 计划权威 —— 首 dispatch 从 orch_runs.plan_json 读权威
        # 计划建索引；_dispatched_plan_ids 记录已派发的计划 task_id（review 门用）。
        self._plan_by_id: Dict[str, dict] = {}
        # C5（2026-12-05）：计划级验证记录（reviewer 结论回写 plan_json）。
        self._plan_verification: Optional[Dict[str, Any]] = None
        # P2-W：已批准计划快照缓存（内存漂移比对）+ 对账提示一次性标志。
        self._approved_plan_snapshot: Optional[Dict[str, Any]] = None
        self._approved_plan_digest: Optional[str] = None
        self._plan_reconciled: bool = False
        self._plan_loaded = False
        # M13 (2026-12-04): 计划修订序号 —— 每次 LLM 动态调整 +1，随
        # chat plan_updated / canonical run.plan.updated 下发并持久化。
        self._plan_revision = 0
        # P1-5（2026-12-11）：上一次发布的波内写范围重叠快照 —— 同批重派
        # 不重复发 plan_updated（仅告警，不参与调度）。
        self._write_overlap_snapshot: Dict[str, List[str]] = {}
        self._dispatched_plan_ids: Set[str] = set()
        # RP1 (round34, 2026-09-19): LLM 动态调整计划（re-plan Phase 1）——
        # conductor 经 update/cancel/add 三工具在 run 中调整计划层。
        # _cancelled_plan_ids: cancel_pending_task 置位；dispatch 时拒绝派发
        # （否则取消的任务会走"未知 task_id 回退 tool-passed 值"路径复活）。
        # _adjusted_plan_ids: 三工具任一动过的 task_id；前端展示"已调整"标记。
        self._cancelled_plan_ids: Set[str] = set()
        self._adjusted_plan_ids: Set[str] = set()
        # P2-9 (2026-08-14): 取消事件 —— cancel() 幂等 set；_run_one 开头检查。
        self._cancelled = asyncio.Event()
        # BU2 (round11): run 级 token 预算守门状态 —— 触发一次即置位
        # （_cancelled 随之置位收口剩余任务），dispatch 入口据此拒绝后续批次。
        self._budget_exceeded = False
        # BU17 (round31): 任务级消耗 memo —— _aggregate 块标题标注用；
        # 终态即定格，preset 回放（0 消耗）与查询失败（None）不缓存值。
        self._task_tokens: Dict[str, int] = {}
        # M4.3b: 任务级金额 memo（与 _task_tokens 同模式；只缓存非 None）。
        self._task_cost: Dict[str, float] = {}
        self._budget_limit = 0
        # BU7 (round18): 80% 预警一次性标志。
        self._budget_warned = False
        # BU11 (round21): run 级墙钟上限触发标志 + 记录值（分钟）。
        self._wall_clock_exceeded = False
        self._wall_clock_limit_min = 0
        # BD (round12): 后台派发句柄 —— 同一时刻至多一个在飞；collect 侧
        # shield 等待，超时/取消不杀派发本身。
        self._bg_task: Optional[asyncio.Task] = None
        # M2.2: 多个后台派发并存（collect 收全部在飞派发）。
        self._bg_tasks: Set[asyncio.Task] = set()
        # RD14 (round22): 每 run 重派（retry_of）计数 —— 超过
        # max_retry_of_chains 后降级普通任务。
        self._redeploy_count = 0
        # B3 (2026-09-09): 单任务跳过 —— task_id → skip 信号（cancel_task 置位）
        # 与 task_id → merged 取消事件（skip ∨ run 级取消，SubagentRunner 的
        # interrupt_event 消费）。_run_one 建档、finally 注销。
        self._task_skip_events: Dict[str, asyncio.Event] = {}
        self._task_cancel_events: Dict[str, asyncio.Event] = {}
        # M2.5: 任务级暂停控制器（task_id → PauseState）；每次子任务执行
        # 复用同一实例（重试不丢失暂停意愿）。
        self._task_pause_states: Dict[str, PauseState] = {}
        # M3.2: 已注入 re-plan 提示的失败任务（按 task 去重 + 每 run 上限）。
        self._replan_hinted_tasks: Set[str] = set()
        # P2-S（2026-12-16）：运行中双向消息 —— conductor send_message 每任务
        # 计数（幂等/防刷屏）、子代理 report 幂等键（run+task+tool_call）、
        # conductor 系统通知计数（每 run 上限）。
        self._tool_messages_per_task: Dict[str, int] = {}
        self._report_keys: Set[str] = set()
        self._report_note_count: int = 0
        # P2-S：followup 任务编号单调计数器（防并发 start_followup 撞 id）；
        # 捕获当前事件循环供同步工具在线程池执行时回投 canonical 事件。
        self._followup_seq: int = 0
        self._event_loop: Optional[asyncio.AbstractEventLoop] = None
        try:
            self._event_loop = asyncio.get_running_loop()
        except RuntimeError:
            self._event_loop = None
        # live-events P0: canonical RunEvent 通道（EventHub.publish）。None 时
        # 惰性解析 orch_run_control.get_event_hub()（启动即装配），再取不到
        # 则仅镜像聊天流 —— 双通道缺一不阻塞另一。
        self._event_hub = event_hub
        # live-events P0: 本批次 conductor 工具调用 ID（dispatch_subagents
        # 经 notify_tool_call 注入），落到每个 ChatTaskState.parent_tool_call_id。
        self._current_tool_call_id: Optional[str] = None
        # live-events P1: 子代理审批模式（run 级，默认继承全局 orch 设置）。
        self.approval_mode: str = getattr(self.settings, "subagent_approval_mode", "ask")
        # live-events P1: 待决审批表 request_id → task_id，供 answer 路由回填。
        self._pending_approvals: Dict[str, str] = {}
        # 2026-12-18：在跑子任务的活跃 sink（task_id → sink）—— resolve_approval
        # 用它通知 stall tracker 结束等待态（临时 sink 无 tracker）。
        self._live_sinks: Dict[str, SubagentEventSink] = {}
        # P2-U（2026-12-16）：活动审批租约 task_id → ApprovalNotifyLease
        # （取消/结束时逐个 release → 挂起审批即时 lease_released 收口）。
        self._active_approval_leases: Dict[str, Any] = {}
        # Phase 3 (2026-10-28): 待决步骤确认 —— task_id → (Future[str], loop)。
        # auto_confirm 步骤派发前创建，/runs/{run_id}/step-confirm 端点回填
        # continue/skip/abort；用户超时或取消则 abort。
        # 同步保存创建 Future 的 loop —— resolve 端点由 FastAPI 线程池调用
        # （sync def endpoint），必须用 ``loop.call_soon_threadsafe`` 唤醒 awaiter，
        # 否则 ``Future.set_result`` 不会触发 loop wakeup，awaiter 将卡到超时。
        self._pending_step_confirms: Dict[str, Tuple[asyncio.Future, asyncio.AbstractEventLoop]] = {}
        # Phase 3: 是否启用步骤级确认。开启后由 confirm_marker 规则引擎在
        # 派发前对每个计划条目的 goal 重新求值（计划被编辑后仍准确）。
        self._step_confirm_enabled = bool(step_confirm)
        # M1 终审 (2026-08-23): 崩溃残留机会性清扫 —— 同 run_id 重派时清掉上次
        # 进程崩溃遗留的孤儿 worktree 目录。必须在任何子任务创建 worktree 之前
        # 执行（构造期即完成）；失败全吞降级，绝不阻塞派发。
        self._sweep_stale_worktrees()

    def _sweep_stale_worktrees(self) -> None:
        """清扫 worktree 残留（A4 扩展：保护待验收留存 + 过期兜底）。

        - 本 run：逐 task 目录清扫，但 ``acceptance_pending`` 的 lane 跳过
          （同 run_id 重建 dispatcher 时不误删待验收产物）；
        - 其他 run：仅清 mtime 超过 ``WORKTREE_RETAIN_DAYS`` 的过期目录
          （新鲜目录不动，并发 run 不受影响）。
        路径推导与 ``_create_worktree_for`` 一致。任何异常全吞降级。
        """
        try:
            data_dir = Path(get_database().db_path).parent
            root = data_dir / WORKTREES_ROOT
            swept_any = self._sweep_own_run(root) | self._sweep_expired_runs(root)
            if swept_any:
                self._prune_after_sweep()
        except Exception as exc:  # noqa: BLE001 — 清扫失败不阻塞派发
            logger.debug("worktree 残留清扫跳过 run=%s err=%s", self.run_id, exc)

    def _sweep_own_run(self, root: Path) -> bool:
        """清本 run 残留；返回是否清过东西。

        无留存 task 时整体 rmtree（旧行为：空 run 根同样收走）；
        有留存时逐 task 目录清扫，跳过 ``acceptance_pending`` 的 lane。
        """
        own = root / self.run_id
        if not own.is_dir():
            return False
        try:
            children = list(own.iterdir())
        except OSError:
            return False
        pending = [
            c
            for c in children
            if c.is_dir() and self._is_lane_acceptance_pending(c.name)
        ]
        if not pending:
            try:
                shutil.rmtree(own)
                logger.debug("已清扫本 run 崩溃残留 run=%s", self.run_id)
                return True
            except OSError as exc:
                logger.debug("本 run 清扫失败（忽略）：%s %s", own, exc)
                return False
        swept = False
        for child in children:
            if not child.is_dir():
                # run 根下不应有散文件——旧行为整体 rmtree 会带走，保持一致。
                try:
                    child.unlink()
                    swept = True
                except OSError as exc:
                    logger.debug("散文件清扫失败（忽略）：%s %s", child, exc)
                continue
            if child in pending:
                logger.debug("跳过待验收留存目录：%s", child)
                continue
            try:
                shutil.rmtree(child)
                swept = True
            except OSError as exc:
                logger.debug("task 目录清扫失败（忽略）：%s %s", child, exc)
        if swept:
            logger.debug(
                "已清扫本 run 非留存目录（保留 %d 个留存）", len(pending)
            )
        return swept

    def _sweep_expired_runs(self, root: Path) -> bool:
        """清其他 run 的过期目录（mtime > RETAIN_DAYS）；返回是否清过东西。"""
        if not root.is_dir():
            return False
        now = time.time()
        try:
            children = list(root.iterdir())
        except OSError:
            return False
        swept = False
        for child in children:
            if not child.is_dir() or child.name == self.run_id:
                continue
            try:
                age_days = (now - child.stat().st_mtime) / 86400
            except OSError:
                continue
            if age_days <= WORKTREE_RETAIN_DAYS:
                continue
            try:
                shutil.rmtree(child)
                swept = True
                logger.debug("已清扫过期 worktree run=%s age=%.1fd", child.name, age_days)
            except OSError as exc:
                logger.debug("过期目录清扫失败（忽略）：%s %s", child, exc)
        return swept

    def _is_lane_acceptance_pending(self, task_id: str) -> bool:
        """task 目录是否对应待验收 lane；查询失败按非留存处理（fail-open 清扫）。"""
        try:
            lane = self.lane_registry.get_lane(self._lane_id_for(task_id))
        except Exception:  # noqa: BLE001 — 注册表异常不阻塞清扫
            return False
        return bool(lane is not None and (lane.metadata or {}).get("acceptance_pending"))

    def _lane_id_for(self, task_id: str) -> str:
        """聊天子任务 lane 键：run 前缀隔离并发 run 的同名任务（t1..tN）。

        2026-12-05：此前为 ``lane-<task_id>``，两个并发 run 的 t1 会经
        ``INSERT OR REPLACE`` 互相覆盖。run_id 已通过白名单校验（无路径分隔符）。
        """
        return f"lane-{self.run_id}-{task_id}"

    def _prune_after_sweep(self) -> None:
        """rmtree 成功后清理 git worktree 管理元数据（best-effort，全吞降级）。"""
        try:
            from backend.orchestration.worktree import prune_worktrees

            root = Path(self.workspace_root) if self.workspace_root else None
            if root is None or not root.is_dir():
                return
            if not prune_worktrees(root):
                logger.debug("worktree prune 未成功 workspace=%s", root)
        except Exception as exc:  # noqa: BLE001 — prune 失败不阻塞派发
            logger.debug("worktree prune 跳过 run=%s err=%s", self.run_id, exc)

    def cancel(self) -> bool:
        """置位取消事件。幂等：已 set 返回 False，否则 True。"""
        if self._cancelled.is_set():
            return False
        self._cancelled.set()
        # OPS4 (round51): 清理待决审批 —— 取消后残留条目会让后续
        # resolve_approval 误返回 True（看似命中），且造成状态泄露。
        if self._pending_approvals:
            logger.debug(
                "cancel: 清理 %d 条待决审批 run=%s",
                len(self._pending_approvals),
                self.run_id,
            )
            self._pending_approvals.clear()
        # P2-U：释放本 run 全部活动审批租约 —— 等待中的审批请求即时以
        # lease_released 收口，不再空挂到超时；迟到批准随 future 已 done 失败。
        self._release_approval_leases()
        # Phase 3: 唤醒并清空待决步骤确认 —— 等待中的任务以 abort 收口。
        if self._pending_step_confirms:
            logger.debug(
                "cancel: 清理 %d 条待决步骤确认 run=%s",
                len(self._pending_step_confirms),
                self.run_id,
            )
            self._resolve_all_step_confirms("abort")
        return True

    # ------------------------------------------------------------------
    # M2.5: 任务级 / run 级暂停与恢复
    # ------------------------------------------------------------------

    def _pause_state_for(self, task_id: str) -> PauseState:
        """取得（或惰性创建）任务级暂停控制器 —— 重试复用同一实例。"""
        state = self._task_pause_states.get(task_id)
        if state is None:
            state = PauseState()
            self._task_pause_states[task_id] = state
        return state

    def pause_task(self, task_id: str) -> bool:
        """暂停运行中的子任务（下一迭代边界生效）。

        仅 running 可暂停；queued/已暂停/终态返回 False（端点转 409）。
        暂停后状态下发 ``task_status(status="paused")`` + canonical
        ``task.paused`` 事件；子代理在下一迭代边界阻塞，不消耗 LLM token。
        """
        state = self._states.get(task_id)
        if state is None or state.status != "running":
            return False
        if not self._pause_state_for(task_id).request_pause():
            return False
        state.status = "paused"
        self._emit_task_status(state, lifecycle_override="task.paused")
        logger.info("子任务已暂停 run=%s task=%s", self.run_id, task_id)
        return True

    def resume_task(self, task_id: str) -> bool:
        """恢复已暂停的子任务。非 paused 状态返回 False。"""
        state = self._states.get(task_id)
        if state is None or state.status != "paused":
            return False
        if not self._pause_state_for(task_id).request_resume():
            return False
        state.status = "running"
        self._emit_task_status(state, lifecycle_override="task.resumed")
        logger.info("子任务已恢复 run=%s task=%s", self.run_id, task_id)
        return True

    def pause_run(self) -> int:
        """暂停本 run 所有 running 子任务，返回暂停数量。"""
        count = sum(1 for task_id in list(self._states) if self.pause_task(task_id))
        if count:
            self._publish_run_event("run.paused", {"paused": count})
        return count

    def resume_run(self) -> int:
        """恢复本 run 所有 paused 子任务，返回恢复数量。"""
        count = sum(1 for task_id in list(self._states) if self.resume_task(task_id))
        if count:
            self._publish_run_event("run.resumed", {"resumed": count})
        return count

    def _inject_replan_hint(self, state: ChatTaskState) -> None:
        """M3.2: 子任务最终失败 → 向主 agent 注入 re-plan 提示（下一迭代边界生效）。

        conductor 收到失败上下文后可自行决定：用 add_task_to_plan 追加替代
        任务、update_pending_task 调整未开始任务后再次 dispatch，或直接基于
        已完成结果汇总。按 task 去重 + 每 run 上限，注入失败绝不影响执行。
        """
        if state.task_id in self._replan_hinted_tasks:
            return
        if len(self._replan_hinted_tasks) >= MAX_REPLAN_HINTS_PER_RUN:
            return
        try:
            from backend.domain.active_agent_registry import (
                resolve_main_agent_for_session,
            )

            agent = resolve_main_agent_for_session(self.session_id)
            inject = getattr(agent, "inject_system_note", None)
            if not callable(inject):
                return
        except Exception:  # noqa: BLE001 — 解析失败不注入
            return
        goal = (state.goal or "").strip()[:80]
        error = (state.error or "unknown")[:200]
        note = (
            f"【编排提示】子任务 {state.task_id}（{goal}）经重试后仍失败：{error}。"
            "已完成任务的结果已保留。如需要，可调用 add_task_to_plan 追加替代任务、"
            "update_pending_task 调整未开始任务，然后再次 dispatch_subagents 继续；"
            "或直接基于已有结果汇总。"
        )
        try:
            if inject(note):
                self._replan_hinted_tasks.add(state.task_id)
                logger.info(
                    "re-plan 提示已注入 run=%s task=%s", self.run_id, state.task_id
                )
        except Exception:  # noqa: BLE001 — 提示是增强，绝不阻塞派发
            logger.debug("re-plan 提示注入失败", exc_info=True)

    def _publish_run_event(self, event_type: str, payload: Dict[str, Any]) -> None:
        """run 级 canonical 事件（fire-and-forget，观测尽力而为）。"""
        publisher = self._make_publisher()
        if publisher is None:
            return
        event = make_event(
            run_id=self.run_id,
            seq=0,
            event_type=event_type,
            producer="chat-dispatcher",
            entity={},
            payload=payload,
        )

        async def _run() -> None:
            try:
                await publisher(event)
            except Exception as exc:  # noqa: BLE001 — 观测尽力而为
                logger.debug("run 事件发布失败 %s: %s", event_type, exc)

        try:
            asyncio.get_running_loop().create_task(_run())
        except RuntimeError:  # pragma: no cover — 均在协程上下文调用
            return

    def cancel_task(self, task_id: str) -> bool:
        """B3 (2026-09-09): 单任务跳过 —— 只停一个子任务，不影响其余。

        queued（含等信号量槽位）→ acquire 后守卫直接转 cancelled（"skipped
        by user"）；running → merged 事件置位，SubagentRunner watcher 软中断
        子代理（同 run 级取消通道），下一迭代收口。

        Returns:
            True = 已受理；False = 任务不存在/已终态/重复跳过（端点转 409）。
            仅本批（已进 dispatch 的任务）可跳过 —— 尚未开波的后续批次任务
            还没有事件档案，返回 False。
        """
        skip = self._task_skip_events.get(task_id)
        if skip is None or skip.is_set():
            return False
        state = self._states.get(task_id)
        if state is None or state.status in _TERMINAL_STATUSES:
            return False
        skip.set()
        # P2-U：单任务跳过 → 释放其审批租约（等待中的审批即时收口）。
        self._release_approval_leases(task_id)
        return True

    # ------------------------------------------------------------------
    # RP1 (round34, 2026-09-19): LLM 动态调整计划（re-plan Phase 1）
    #
    # conductor 在 run 中发现原计划不再适用时，经三个工具主动调整：
    #   update_pending_task  —— 改未启动任务的 goal / agent
    #   cancel_pending_task  —— 取消不需要的任务
    #   add_task_to_plan     —— 添加新任务并声明依赖
    #
    # 为何必须走计划层：dispatch 的"计划权威"逻辑（本文件 dispatch()）在
    # task_id 命中 _plan_by_id 时以计划为准、忽略工具传入的 goal —— 因此
    # conductor 直接改 dispatch 参数无效，必须改计划本身。
    # ------------------------------------------------------------------

    def _plan_deps_map(self) -> Dict[str, List[str]]:
        """计划层依赖图 —— 环检测与波次重算共用。"""
        return {
            tid: [str(d) for d in (item.get("depends_on") or [])]
            for tid, item in self._plan_by_id.items()
        }

    def _mark_plan_adjusted(self, task_id: str) -> None:
        """记录"被 LLM 调整过"的 task_id（前端展示标记）。"""
        self._adjusted_plan_ids.add(task_id)

    def _record_plan_failure(self, state: ChatTaskState) -> None:
        """C4（2026-12-05）：最终失败回写计划 + 修订历史。

        ``_plan_by_id[task_id]`` 写入 ``execution_status`` / ``failure`` 并落库；
        同错误重复触发时跳过（幂等）。失败/异常只记 debug —— 计划回写是增强，
        绝不阻塞执行收口。
        """
        try:
            if state.status != "failed":
                return
            self._ensure_plan_loaded()
            item = self._plan_by_id.get(state.task_id)
            if not isinstance(item, dict):
                return
            error = (state.error or "unknown")[:500]
            # P1-2（2026-12-09）：恢复账本 —— 失败计划项留痕恢复方案
            # （场景/步骤/尝试次数/状态/升级策略），canonical 与 chat 事件
            # 同源同值。
            from backend.orchestration.failure_recovery import classify_failure

            recovery = classify_failure(
                state.error,
                attempt_count=state.retry_count,
                max_attempts=self.settings.max_retries,
            )
            existing = item.get("failure")
            # 幂等键包含 recovery 快照：同一 error 文本在不同 retry_count
            # 下重落账（重派/resume 复用 task_id）时仍刷新 state/attempt_count。
            if (
                isinstance(existing, dict)
                and existing.get("error") == error
                and existing.get("recovery") == recovery["recovery_plan"]
            ):
                return
            item["execution_status"] = "failed"
            item["failure"] = {
                "error": error,
                "at": int(time.time() * 1000),
                "recovery": recovery["recovery_plan"],
            }
            self._persist_plan(f"llm_failure:{state.task_id}")
            self._publish_plan_updated(
                {
                    "action": "failure",
                    "task_id": state.task_id,
                    "error": error,
                }
            )
        except Exception as exc:  # noqa: BLE001 — 计划回写增强不阻塞执行
            logger.debug(
                "plan failure 回写失败 task=%s: %s", state.task_id, exc
            )

    def _record_plan_verification(self, verification: Dict[str, Any]) -> None:
        """C5（2026-12-05）：reviewer 结论写入 plan_json + 修订 + 事件。

        fail-open：验证记录是增强信息，绝不阻塞聚合结果返回。
        """
        try:
            self._plan_verification = verification
            status = str(verification.get("status") or "FAIL")
            self._persist_plan(f"verify:{status}")
            self._publish_plan_updated(
                {"action": "verify", "verification": verification}
            )
        except Exception as exc:  # noqa: BLE001 — 验证回写不阻塞收口
            logger.debug("plan verification 回写失败: %s", exc)

    def _persist_plan(self, reason: Optional[str] = None) -> None:
        """把内存计划回写 orch_runs.plan_json（动态调整持久化）。

        保留原 JSON 的其他字段（team / reasoning 等），只替换 tasks ——
        resume 端点据此重建调整后的计划。成功后追加一条
        ``orch_plan_revisions``（2026-12-05：此前运行中 LLM 修订在修订面板
        不可见）。失败降级（logger.warning）：调整已生效于内存态，持久化是
        增强而非必需。
        """
        try:
            run = self._orch_run_repo.get(self.run_id)
            if run is None:
                return
            raw: Dict[str, Any] = {}
            if run.plan_json:
                try:
                    loaded = json.loads(run.plan_json)
                    if isinstance(loaded, dict):
                        raw = loaded
                except (ValueError, TypeError):
                    raw = {}
            raw["tasks"] = list(self._plan_by_id.values())
            raw["revision"] = self._plan_revision
            if self._plan_verification is not None:
                raw["verification"] = self._plan_verification
            run.plan_json = json.dumps(raw, ensure_ascii=False)
            self._orch_run_repo.upsert(run)
            try:
                revision_raw = raw
                if "approved_plan" in raw:
                    # P1-6：修订快照不重复存冻结计划全量副本（run 主记录
                    # 已保留完整快照）——修订只留 digest/frozen_at/revision。
                    frozen = raw.get("approved_plan") or {}
                    revision_raw = {
                        key: value
                        for key, value in raw.items()
                        if key != "approved_plan"
                    }
                    if isinstance(frozen, dict):
                        revision_raw["approved_plan"] = {
                            "digest": frozen.get("digest"),
                            "frozen_at": frozen.get("frozen_at"),
                            "revision": frozen.get("revision"),
                        }
                record_plan_revision(
                    self.run_id,
                    json.dumps(revision_raw, ensure_ascii=False),
                    reason=reason,
                )
            except Exception as rev_exc:  # noqa: BLE001 — 修订落库不阻塞计划调整
                logger.warning(
                    "plan 修订落库失败 run_id=%s err=%s", self.run_id, rev_exc
                )
        except Exception as exc:  # noqa: BLE001 — 降级铁律
            logger.warning("plan 回写失败 run_id=%s err=%s", self.run_id, exc)

    def _publish_run_lifecycle(
        self, event_type: str, payload: Optional[Dict[str, Any]] = None
    ) -> None:
        """run 级生命周期事件（run.created/run.started）生产端（2026-12-08）。

        fire-and-forget：EventHub 未装配或事件构造失败静默降级，绝不阻塞
        派发循环。seq 由 EventHub 在锁内重排，故这里恒传 0。
        """
        publisher = self._make_publisher()
        if publisher is None:
            return
        event = make_event(
            run_id=self.run_id,
            seq=0,
            event_type=event_type,
            producer="chat-dispatcher",
            entity={},
            payload=dict(payload or {}),
        )

        async def _run() -> None:
            try:
                await publisher(event)
            except Exception as exc:  # noqa: BLE001 — 观测尽力而为
                logger.debug("%s 发布失败: %s", event_type, exc)

        try:
            asyncio.get_running_loop().create_task(_run())
        except RuntimeError:  # pragma: no cover — 同步上下文无事件循环
            return

    def _publish_plan_updated(self, change: Dict[str, Any]) -> None:
        """计划修订 → chat ``plan_updated`` + canonical ``run.plan.updated``。

        M13 (2026-12-04): 计划被 LLM 动态调整后前端/编排页需要即时可见。
        chat 事件走 entry_queue（与 task_status 同通道）；canonical 事件走
        EventHub（快照/回放）。两者均尽力而为，绝不阻塞工具返回。
        """
        self._plan_revision += 1
        payload: Dict[str, Any] = {
            "revision": self._plan_revision,
            "plan_change": change,
            "plan": list(self._plan_by_id.values()),
        }
        if self._plan_verification is not None:
            payload["verification"] = self._plan_verification
        self._emit_chat_event(
            {"state": "plan_updated", "run_id": self.run_id, **payload}
        )
        publisher = self._make_publisher()
        if publisher is None:
            return
        event = make_event(
            run_id=self.run_id,
            seq=0,
            event_type=RunEventType.RUN_PLAN_UPDATED.value,
            producer="chat-dispatcher",
            entity={"task_id": str(change.get("task_id", ""))},
            payload=payload,
        )

        async def _run() -> None:
            try:
                await publisher(event)
            except Exception as exc:  # noqa: BLE001 — 观测尽力而为
                logger.debug("run.plan.updated 发布失败: %s", exc)

        try:
            asyncio.get_running_loop().create_task(_run())
        except RuntimeError:  # 同步上下文（工具调用/测试）无事件循环
            return

    def _annotate_write_overlaps(self) -> None:
        """P1-5（2026-12-11）：全计划波内写范围重叠 —— 仅告警注解。

        以 ``_plan_by_id`` 全量计划为单位重算（与 legacy_routes 的派发前
        静态注解同源），旧注解随重算清除；快照变化才发布 plan_updated
        （action=write_overlap）+ 落库。**不改变调度**：不加依赖、不封锁、
        不报错。
        """
        plan_items = list(self._plan_by_id.values())
        overlaps = annotate_plan_write_overlaps(plan_items)
        snapshot = {task_id: list(peers) for task_id, peers in overlaps.items()}
        if snapshot == self._write_overlap_snapshot:
            return
        self._write_overlap_snapshot = snapshot
        self._publish_plan_updated({"action": "write_overlap", "overlaps": snapshot})
        self._persist_plan("write_overlap")

    def _freeze_approved_plan(self) -> None:
        """P1-6（2026-12-11）：首次派发冻结已批准计划（plan_json.approved_plan）。

        计划锁定后的审计基线：一次写入永不覆写，不产生修订记录、不改调度。
        fail-open（冻结失败只记 debug）。
        """
        try:
            run = self._orch_run_repo.get(self.run_id)
            if run is None or not run.plan_json:
                return
            raw = json.loads(run.plan_json)
            if not isinstance(raw, dict):
                return
            existing = raw.get("approved_plan")
            if isinstance(existing, dict) and existing.get("digest"):
                self._approved_plan_snapshot = existing
                self._approved_plan_digest = str(existing.get("digest") or "") or None
                return
            if existing:
                return
            from backend.orchestration.plan_freeze import freeze_approved_plan

            snapshot = freeze_approved_plan(run.plan_json, int(time.time() * 1000))
            if snapshot is None:
                return
            raw["approved_plan"] = snapshot
            run.plan_json = json.dumps(raw, ensure_ascii=False)
            self._orch_run_repo.upsert(run)
            self._approved_plan_snapshot = snapshot
            self._approved_plan_digest = str(snapshot.get("digest") or "") or None
        except Exception as exc:  # noqa: BLE001 — 冻结元数据 fail-open
            logger.debug("计划冻结失败 run=%s: %s", self.run_id, exc)

    def update_pending_task(
        self,
        task_id: str,
        goal: Optional[str] = None,
        agent_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """修改未启动任务的 goal / agent_id（计划层）。

        只操作 ``_plan_by_id`` —— 已派发任务拒改：运行层（``_states``）的
        goal 已被 ``_run_one_inner`` 读走，改动存在竞态且不保证生效。需要
        调整已派发任务时，conductor 应 cancel 后 add 重建。

        Returns:
            ``{"success": bool, ...}`` —— 失败含 ``error`` 文案（工具层回传
            conductor 自纠）。
        """
        self._ensure_plan_loaded()
        if not goal and not agent_id:
            return {"success": False, "error": "至少需要提供 goal 或 agent_id 之一"}
        if task_id in self._dispatched_plan_ids:
            return {
                "success": False,
                "error": (
                    f"任务 {task_id} 已派发，无法修改。如需调整，请用 "
                    "cancel_pending_task 取消后 add_task_to_plan 重建。"
                ),
            }
        if task_id in self._cancelled_plan_ids:
            return {"success": False, "error": f"任务 {task_id} 已取消，无法修改"}
        item = self._plan_by_id.get(task_id)
        if item is None:
            return {
                "success": False,
                "error": f"任务 {task_id} 不在计划中（可用 task_plan 的 t1..tN 编号）",
            }
        updated: List[str] = []
        if goal:
            item["goal"] = goal
            updated.append("goal")
        if agent_id:
            item["agent_id"] = agent_id
            updated.append("agent_id")
        self._mark_plan_adjusted(task_id)
        self._publish_plan_updated(
            {
                "action": "update",
                "task_id": task_id,
                "updated_fields": updated,
                "goal": item.get("goal"),
                "agent_id": item.get("agent_id"),
            }
        )
        self._persist_plan(f"llm_update:{task_id}")
        return {
            "success": True,
            "task_id": task_id,
            "updated_fields": updated,
            "new_goal": item.get("goal"),
            "new_agent_id": item.get("agent_id"),
        }

    def cancel_pending_task(
        self, task_id: str, reason: Optional[str] = None
    ) -> Dict[str, Any]:
        """取消任务（未派发的计划任务 or 已派发的 queued/running）。

        两段路由：
        - 已派发（``_states`` 命中）→ 复用 ``cancel_task`` 的 skip 事件通道
          （queued 排队守卫短路 / running 软中断），语义与 HTTP 端点一致。
        - 未派发（仅计划层）→ 记入 ``_cancelled_plan_ids``；dispatch 时拒绝
          派发（否则会走"未知 task_id 回退 tool-passed 值"路径复活）。
        """
        self._ensure_plan_loaded()
        if task_id in self._cancelled_plan_ids:
            return {"success": False, "error": f"任务 {task_id} 已是取消状态"}
        state = self._states.get(task_id)
        if state is not None:
            if state.status in _TERMINAL_STATUSES:
                return {
                    "success": False,
                    "error": f"任务 {task_id} 已终态（{state.status}），无法取消",
                }
            if not self.cancel_task(task_id):
                return {
                    "success": False,
                    "error": f"任务 {task_id} 取消信号置位失败（可能刚进终态），请重试",
                }
            self._mark_plan_adjusted(task_id)
            self._publish_plan_updated(
                {"action": "cancel", "task_id": task_id, "reason": reason}
            )
            return {
                "success": True,
                "task_id": task_id,
                "status": "cancelling",
                "reason": reason,
            }
        if task_id not in self._plan_by_id:
            return {"success": False, "error": f"任务 {task_id} 不存在"}
        item = self._plan_by_id[task_id]
        self._cancelled_plan_ids.add(task_id)
        self._mark_plan_adjusted(task_id)
        if reason:
            item["cancel_reason"] = reason
        self._publish_plan_updated(
            {"action": "cancel", "task_id": task_id, "reason": reason}
        )
        self._persist_plan(f"llm_cancel:{task_id}")
        # RP1: 未派发任务从未进过任务树 —— 补一条 cancelled 事件让前端即时
        # 可见（否则用户看到的是任务凭空消失，无法区分"取消"与"遗漏"）。
        self._emit_task_status(
            ChatTaskState(
                task_id=task_id,
                agent_id=str(item.get("agent_id", "")),
                goal=str(item.get("goal", "")),
                parent_task_id=item.get("parent_task_id"),
                depth=_safe_depth(item.get("depth", 0)),
                status="cancelled",
                error=(
                    f"cancelled by llm: {reason}" if reason else "cancelled by llm"
                ),
            )
        )
        return {
            "success": True,
            "task_id": task_id,
            "status": "cancelled",
            "reason": reason,
        }

    def add_task_to_plan(  # noqa: PLR0911
        self,
        task_id: str,
        goal: str,
        agent_id: str,
        depends_on: Optional[List[str]] = None,
        parent_task_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """添加新任务到计划，可声明依赖（计划层）。

        悬空依赖与环均在写入前校验并拒绝 —— 拒绝时不落任何状态（原子）。
        新任务立即进 ``_plan_by_id``，之后 dispatch 即可派发；``depends_on``
        的下游任务在依赖完成前会被拓扑分波自动阻塞。
        """
        self._ensure_plan_loaded()
        if not task_id or not goal or not agent_id:
            return {"success": False, "error": "task_id / goal / agent_id 均必填"}
        if task_id in self._plan_by_id or task_id in self._states:
            return {"success": False, "error": f"任务 {task_id} 已存在"}
        deps = [str(d) for d in (depends_on or [])]
        if task_id in deps:
            return {"success": False, "error": "任务不能依赖自身"}
        known = set(self._plan_by_id) | set(self._states)
        dangling = [d for d in deps if d not in known]
        if dangling:
            return {
                "success": False,
                "error": f"depends_on 引用了不存在的任务: {dangling}（只能引用已有 task_id）",
            }
        item: Dict[str, Any] = {
            "task_id": task_id,
            "goal": goal,
            "agent_id": agent_id,
            "depends_on": deps,
            "added_by_llm": True,
        }
        if parent_task_id is not None:
            item["parent_task_id"] = str(parent_task_id)
        # 新增任务的父级校验（只针对新边，避免既有脏数据连坐拒绝 —— 旧
        # plan_json 可能残留已失效的 parent 引用，不应阻塞无关的新增）。
        known = set(self._plan_by_id) | set(self._states)
        new_parent = item.get("parent_task_id")
        if new_parent is not None and new_parent not in known:
            return {
                "success": False,
                "error": f"parent_task_id 引用了不存在的任务: {new_parent}",
            }
        # 归一化：先剔除既有条目中已失效的 parent 引用（fail-open，与
        # Planner 同风格），再对新任务施加严格校验。剥离判据必须与
        # normalize 的论域一致（只在计划内的条目）—— 否则指向"仅在 _states"
        # 的父引用会被保留，仍导致无关新任务被连坐拒绝。
        plan_ids = set(self._plan_by_id)
        baseline: List[Dict[str, Any]] = []
        for existing in self._plan_by_id.values():
            entry = dict(existing)
            parent = entry.get("parent_task_id")
            if parent is not None and str(parent) not in plan_ids:
                entry.pop("parent_task_id", None)
            baseline.append(entry)
        candidate_plan = baseline + [item]
        try:
            normalized_plan = normalize_task_hierarchy(candidate_plan)
        except HierarchyError as exc:
            # 新任务的父级可能指向"仅在 _states"（已派发未进计划）的任务 ——
            # 此时归一化论域（计划内）无法解析该父边。此类父级已在上面按
            # known 校验通过，这里退化为只归一化计划内图，并手工置 depth=1。
            if new_parent is not None and new_parent not in plan_ids:
                item_without_parent = dict(item)
                item_without_parent.pop("parent_task_id", None)
                try:
                    normalized_plan = normalize_task_hierarchy(
                        baseline + [item_without_parent]
                    )
                except HierarchyError:
                    return {"success": False, "error": str(exc)}
                for candidate in normalized_plan:
                    if candidate["task_id"] == task_id:
                        candidate["parent_task_id"] = new_parent
                        candidate["depth"] = 1
            else:
                return {"success": False, "error": str(exc)}
        candidate_deps = {
            candidate["task_id"]: [str(dep) for dep in candidate.get("depends_on", [])]
            for candidate in normalized_plan
        }
        cycle = find_cycle(candidate_deps)
        if cycle:
            return {
                "success": False,
                "error": "新增依赖引入环，已拒绝：" + " -> ".join(cycle),
            }
        self._plan_by_id = {
            candidate["task_id"]: candidate for candidate in normalized_plan
        }
        self._mark_plan_adjusted(task_id)
        normalized_item = self._plan_by_id[task_id]
        self._publish_plan_updated(
            {
                "action": "add",
                "task_id": task_id,
                "goal": goal,
                "agent_id": agent_id,
                "depends_on": deps,
                "parent_task_id": normalized_item.get("parent_task_id"),
            }
        )
        self._persist_plan(f"llm_add:{task_id}")
        return {
            "success": True,
            "task_id": task_id,
            "goal": goal,
            "agent_id": agent_id,
            "depends_on": deps,
            "parent_task_id": normalized_item.get("parent_task_id"),
            "depth": normalized_item.get("depth", 0),
        }

    def adjusted_plan_ids(self) -> Set[str]:
        """被 LLM 动态调整过的 task_id 集合（前端"已调整"标记用）。"""
        return set(self._adjusted_plan_ids)

    def _ensure_plan_loaded(self) -> None:
        """首 dispatch 时从 orch_runs.plan_json 读权威计划建索引（DB 单源）。

        计划卡 update_plan 在派发前落库 → 首派发即读到编辑后计划。读库失败/空 →
        _plan_by_id 保持空，后续走未知/缺省路由（不强制闭环）。只建一次。
        """
        if self._plan_loaded:
            return
        self._plan_loaded = True
        try:
            run = self._orch_run_repo.get(self.run_id)
            if run and run.plan_json:
                raw = json.loads(run.plan_json)
                tasks = raw.get("tasks", []) if isinstance(raw, dict) else []
                self._plan_by_id = {
                    t["task_id"]: t
                    for t in tasks
                    if isinstance(t, dict) and t.get("task_id")
                }
                # P1-5（2026-12-11）：用已落库的注解播种重叠快照 —— 首派发
                # 重算结果相同时不重复发布，也不多记一条 write_overlap 修订。
                self._write_overlap_snapshot = {
                    str(t["task_id"]): [
                        str(peer) for peer in t["write_overlap_with"]
                    ]
                    for t in tasks
                    if isinstance(t, dict)
                    and t.get("task_id")
                    and isinstance(t.get("write_overlap_with"), list)
                    and t.get("write_overlap_with")
                }
                if isinstance(raw, dict):
                    # 2026-12-08（评审 M1）：max 而非覆盖 —— 初始计划已占
                    # orch_plan_revisions 的 revision 1，内存计数不得被
                    # plan_json.revision（缺省 0）重置回去。
                    self._plan_revision = max(
                        self._plan_revision, int(raw.get("revision", 0) or 0)
                    )
        except Exception as exc:  # noqa: BLE001 — 读库失败降级，不阻塞派发
            logger.warning("计划权威索引构建失败 run=%s err=%s", self.run_id, exc)

    def start_background_dispatch(
        self, tasks: List[Dict[str, str]]
    ) -> Optional[asyncio.Task]:
        """BD (round12) + M2.2: 以后台任务启动派发，立即返回句柄（不阻塞）。

        M2.2 起允许多个后台派发并存；达到 ``MAX_CONCURRENT_BACKGROUND_DISPATCHES``
        时返回 None（conductor 应先 collect_subagents 收走已完成的派发）。
        """
        in_flight = [t for t in self._bg_tasks if not t.done()]
        if len(in_flight) >= MAX_CONCURRENT_BACKGROUND_DISPATCHES:
            return None
        task = asyncio.create_task(
            self.dispatch(tasks), name=f"bg-dispatch-{self.run_id}"
        )
        self._bg_tasks.add(task)
        self._bg_task = task
        return task

    def start_followup(
        self, parent_task_id: str, content: str
    ) -> Optional[Dict[str, Any]]:
        """M2.3: 对已完成子任务继续对话。

        复用 ``followup_of`` 语义：新任务以追问内容为 goal，继承父任务
        agent/profile 与 ``_histories[parent]`` 的子代理对话历史；以后台
        派发方式执行（不阻塞 REST 端点）。要求 parent 在本 dispatcher 内存
        状态中且已 done —— 进程重启后不再支持（跨重启续聊留待后续）。

        Returns:
            ``{"task_id": <新任务 id>}``；parent 不可追问 / 内容非法 /
            后台派发超限时返回 None。
        """
        text = (content or "").strip()
        if not text:
            return None
        parent = self._states.get(parent_task_id)
        if parent is None or parent.status != "done":
            return None
        # P2-S（2026-12-16）：单调计数器选 fuN —— 后台 dispatch 尚未注册
        # _states 前，两次同步连续调用不能撞同一 id（并发完成两个任务
        # 各自有 queued new_followup 的场景）。
        while True:
            self._followup_seq += 1
            new_task_id = f"fu{self._followup_seq}"
            if new_task_id not in self._states:
                break
        handle = self.start_background_dispatch(
            [
                {
                    "task_id": new_task_id,
                    "agent_id": parent.agent_id,
                    "goal": text,
                    "followup_of": parent_task_id,
                }
            ]
        )
        if handle is None:
            return None
        logger.info(
            "子代理续聊已派发 run=%s parent=%s new=%s",
            self.run_id,
            parent_task_id,
            new_task_id,
        )
        return {"task_id": new_task_id}

    def _task_tokens_used(self, task_id: str) -> Optional[int]:
        """BU17 (round31): 任务级累计 tokens（RT23 归因，run 内 memoize）。

        查询失败返 None（不缓存，下次聚合重试）；成功后缓存 —— 调用方
        保证仅终态块查询（终态消耗定格，memo 安全）。
        """
        if task_id in self._task_tokens:
            return self._task_tokens[task_id]
        if not self.session_id or not self._first_dispatch_at:
            return None
        try:
            from backend.services.usage_tracker import UsageTracker

            used = UsageTracker().task_usage_since(
                self.session_id, task_id, int(self._first_dispatch_at * 1000)
            )
        except Exception:  # noqa: BLE001 — 增强信息，失败跳过
            return None
        self._task_tokens[task_id] = used
        return used

    def _task_cost_usd(self, task_id: str) -> Optional[float]:
        """M4.3b: 任务级累计金额（已知定价行合计，run 内 memoize）。

        金额以 ``usage_events`` 为唯一真相源，按 (run_id, task_id) 聚合 ——
        不落 ``orch_tasks``，因为该表主键 task_id 跨 run 复用会互相覆盖。

        无已定价行 → None（渲染层隐藏金额，不把"未知"显示成 0）；
        查询失败返 None 且不缓存（下次聚合重试）。调用方仅终态块查询
        （终态金额定格，memo 安全）。
        """
        if task_id in self._task_cost:
            return self._task_cost[task_id]
        if not self.run_id:
            return None
        try:
            from backend.data.usage_cost_repo import UsageCostRepository

            cost = UsageCostRepository().task_cost_usd(self.run_id, task_id)
        except Exception:  # noqa: BLE001 — 增强信息，失败跳过
            return None
        if cost is not None:
            self._task_cost[task_id] = cost
        return cost

    def background_snapshot(self) -> Dict[str, Any]:
        """BD3 (round13): 非阻塞快照 —— 各子任务当前状态与结果预览。

        status: none（从未后台派发）/ running（在飞）/ completed（已终态）。
        BD7 (round18): 增 ``aggregate``（当前部分聚合 markdown，与超时
        partial 载荷同源）与 ``budget_exceeded`` 标志 —— conductor 在
        wait=false 快照上即可见"已完成什么/是否触顶"。
        """
        if not self._bg_tasks:
            status = "none"
        elif any(not t.done() for t in self._bg_tasks):
            status = "running"
        else:
            status = "completed"
        tasks = []
        for s in self._states.values():
            entry: Dict[str, Any] = {
                "task_id": s.task_id,
                "status": s.status,
                "output_preview": self._preview(s),
                "error": (s.error[:200] if s.error else None),
            }
            # P2-S：子代理运行中汇报摘要（仅非空时带键，保持旧形状不变）。
            if s.reports:
                entry["reports"] = [
                    {
                        "summary": r.get("summary", ""),
                        "status": r.get("status", "success"),
                    }
                    for r in s.reports
                ]
            tasks.append(entry)
        snapshot: Dict[str, Any] = {"status": status, "tasks": tasks}
        # BD7: 聚合预览 —— 仅在已有后台派发时提供（none 态无 states 可聚合）。
        if self._bg_tasks:
            snapshot["aggregate"] = self._aggregate(list(self._states.values()))
            snapshot["dispatches_in_flight"] = sum(
                1 for t in self._bg_tasks if not t.done()
            )
        snapshot["budget_exceeded"] = self._budget_exceeded
        # BU14 (round28): 墙钟触顶标志与预算对称透出 —— conductor 在
        # wait=false 快照上可区分"还在跑"与"守门已停派"。
        snapshot["wall_clock_exceeded"] = self._wall_clock_exceeded
        return snapshot

    async def wait_background(self, timeout: Optional[float] = None) -> str:
        """等待后台派发完成，返回聚合 markdown。

        ``asyncio.shield`` 保证 collect 的超时/取消不会杀掉派发本身
        （任务板照常推进，conductor 可再次 collect）。无在飞后台派发时
        抛 RuntimeError。
        """
        if not self._bg_tasks:
            raise RuntimeError("no_background_dispatch: 尚无后台派发可收集")
        in_flight = [t for t in self._bg_tasks if not t.done()]
        if not in_flight:
            return self._aggregate(list(self._states.values()))

        async def _wait_all() -> None:
            await asyncio.gather(*(asyncio.shield(t) for t in in_flight))

        # shield 让超时只收回本次 collect，不杀派发本身。
        await asyncio.wait_for(_wait_all(), timeout)
        return self._aggregate(list(self._states.values()))

    def partial_aggregate(self) -> Dict[str, Any]:
        """BD6 (round17): collect 超时时返回已完成部分聚合。

        基于当前 ``_states`` 调既有 ``_aggregate``，外层标注 partial 语义：
        conductor 拿到已完成产出后可决定提前汇总或继续等（再次 collect）。
        无在飞后台派发时抛 RuntimeError。
        """
        if not self._bg_tasks:
            raise RuntimeError("no_background_dispatch: 尚无后台派发可收集")
        states = list(self._states.values())
        total = len(states)
        done = sum(1 for s in states if s.status == "done")
        aggregate = self._aggregate(states)
        # BD8 (round28): 守门归因 —— 触顶时载荷带标志且在聚合文本尾部注入
        # 说明行，conductor 的 LLM 语境直接可读（"没跑完"≠"还在跑"）。
        notes = ""
        if self._budget_exceeded:
            notes = "\n\n[预算已触顶，剩余任务已停止派发]"
        elif self._wall_clock_exceeded:
            notes = "\n\n[墙钟上限已到，剩余任务已停止派发]"
        return {
            "status": "partial",
            "done": done,
            "total": total,
            "aggregate": aggregate + notes,
            "budget_exceeded": self._budget_exceeded,
            "wall_clock_exceeded": self._wall_clock_exceeded,
        }

    # ==================== P2-U（2026-12-16）：权限快照与审批租约 ====================

    def _capture_permission_snapshot(self) -> None:
        """首次派发时从父 agent 捕获权限快照并钉死（整 run 复用）。

        getter 缺失/异常/返回 None → 不启用快照（SubagentRunner 侧回落
        settings 快照），行为与旧版一致。观测与安全增强绝不阻塞派发。
        """
        if self._permission_snapshot is not None:
            return
        getter = self._permission_snapshot_getter
        if getter is None:
            return
        try:
            snap = getter()
        except Exception as exc:  # noqa: BLE001 — 快照失败回落旧行为
            logger.debug("permission snapshot getter 失败 run=%s: %s", self.run_id, exc)
            snap = None
        if snap is None:
            return
        self._permission_snapshot = snap
        with contextlib.suppress(Exception):  # 日志失败忽略
            logger.info(
                "run=%s 权限快照已钉死 digest=%s mode=%s",
                self.run_id,
                snap.digest(),
                getattr(getattr(snap, "mode", None), "value", "?"),
            )

    def _approval_channel_deliverable(self) -> bool:
        """当前 run 的审批通道可投递性（P2-U 审批租约 deliverable 回调）。

        - ``stream_id`` 为空（测试/纯 API run）→ True（不启用检查，旧行为）；
        - 否则查活跃流注册表：entry 存在且未被取消即可送达前端；流已结束
          （background 派发父轮已完成）→ False（fail-closed 立即拒绝）。
          探测失败按 True（观测不可用不误杀）。
        """
        if not self.stream_id:
            return True
        try:
            from backend.api.chat_stream_state import _ACTIVE_STREAMS

            entry = _ACTIVE_STREAMS.get(self.stream_id)
            return isinstance(entry, dict) and not entry.get("cancelled")
        except Exception:  # noqa: BLE001 — 注册表不可用不误杀
            return True

    def _make_approval_lease(self, task_id: str) -> Any:
        """P2-U：为子任务创建审批通知租约（构造失败返回 None → 旧行为）。"""
        try:
            from backend.services.permission_gate import ApprovalNotifyLease

            return ApprovalNotifyLease(
                key=f"{self.run_id}:{task_id}",
                deliverable=self._approval_channel_deliverable,
            )
        except Exception as exc:  # noqa: BLE001 — 租约是增强，失败降级
            logger.debug("审批租约创建失败（忽略）task=%s: %s", task_id, exc)
            return None

    def _release_approval_leases(self, task_id: Optional[str] = None) -> None:
        """P2-U：取消/结束时释放审批租约（挂起审批即时 lease_released 收口）。

        ``task_id`` 为 None 释放全 run 租约（run 级 cancel）；否则只释放该任务。
        跨线程取消（FastAPI 线程池）由 ``ApprovalNotifyLease.release`` 内部
        经 ``loop.call_soon_threadsafe`` 收口 future。失败静默降级。
        """
        leases = getattr(self, "_active_approval_leases", None)
        if not isinstance(leases, dict):
            return
        if task_id is None:
            items = list(leases.values())
            leases.clear()
        else:
            lease = leases.pop(task_id, None)
            items = [lease] if lease is not None else []
        for lease in items:
            with contextlib.suppress(Exception):
                lease.release()

    def _consume_pending_approval(self, request_id: str) -> bool:
        """P2-U：非 GUI 结局的审批收口 —— 若 request_id 仍在待决表则弹出并
        返回 True（GUI 路径 resolve_approval 已弹出 → 返回 False 不重复投影）。"""
        pending = getattr(self, "_pending_approvals", None)
        if not isinstance(pending, dict):
            return False
        return pending.pop(request_id, None) is not None

    def _drop_task_pending_approvals(self, task_id: str) -> None:
        """P2-U：任务结束/取消时清理其名下待决审批映射（残留条目不外泄）。"""
        pending = getattr(self, "_pending_approvals", None)
        if not isinstance(pending, dict):
            return
        for request_id in [
            rid for rid, tid in pending.items() if tid == task_id
        ]:
            pending.pop(request_id, None)

<<<<<<< HEAD
    async def dispatch(self, tasks: List[Dict[str, str]]) -> str:
=======
    async def dispatch(
        self, tasks: List[Dict[str, str]], *, internal: bool = False
    ) -> str:
>>>>>>> origin/main
        """并行执行子任务，返回聚合 markdown（截断后进 conductor 上下文）。

        P2-7 (2026-08-14): 三态路由 —— task_id 匹配计划 → 计划权威（DB 单源；
        与 producer 的 t1..tN 对齐）；未知 task_id → 回退 tool-passed 值；
        缺 task_id → 自分配（计数器仅作缺省）。

        Args:
            tasks: ``[{"task_id": ..., "agent_id": ..., "goal": ...}]``。
<<<<<<< HEAD
=======
            internal: True = workflow 脚本等内部派发（2026-12-19）：不触发
                计划生命周期副作用（首次派发时间戳 / update_plan 编辑窗口
                关闭 / 批准快照冻结 / plan 验证环 / 计划对账提示）。
>>>>>>> origin/main
        Returns: 聚合 markdown（截断后进 conductor 上下文，错误隔离聚合）。
        """
        # BU2 (round11): 预算触顶后拒绝后续批次 —— conductor 收到明确错误
        # 可停止重试派发（错误文本随工具结果进上下文）。
        if self._budget_exceeded:
            raise ValueError(
                f"budget_exceeded: 本 run token 预算（{self._budget_limit}）已耗尽，"
                "派发被拒绝。请直接基于已有结果输出最终汇总。"
            )
        if self._wall_clock_exceeded:
            raise ValueError(
                f"wall_clock_exceeded: 本 run 墙钟上限（{self._wall_clock_limit_min} 分钟）"
                "已到，派发被拒绝。请直接基于已有结果输出最终汇总。"
            )
        # P2-U：首次派发钉死权限快照（父 agent 生效权限，整 run 复用）。
        self._capture_permission_snapshot()
        enforce_plan_approval(self.run_id)
        # Wave 2 P1-4: 首次 dispatch 时间戳（放函数开头，resume 场景多轮
        # dispatch 只记第一次）。P1-5: 同步落库 dispatched_at —— update_plan
        # 据此返回 409（编辑生效窗口 = 首次派发前）。落库失败降级不阻塞。
        if self._first_dispatch_at is None and not internal:
            self._first_dispatch_at = time.time()
            self._mark_run_dispatched(int(self._first_dispatch_at * 1000))
            # 2026-12-08：run.started 生产端（此前仅 run.completed/failed/
            # cancelled 有生产，快照起始状态依赖默认值而非事件）。
            self._publish_run_lifecycle("run.started")
        # P2-7: 首 dispatch 从 orch_runs.plan_json 读权威计划建索引（只建一次）。
        self._ensure_plan_loaded()
        # P1-6（2026-12-11）：计划已锁定 —— 冻结批准快照（仅元数据，幂等）。
<<<<<<< HEAD
        self._freeze_approved_plan()
=======
        if not internal:
            self._freeze_approved_plan()
>>>>>>> origin/main
        states: List[ChatTaskState] = []
        # RP1 (round34): 被 cancel_pending_task 取消、本次派发请求中被跳过的
        # 任务编号 —— 聚合尾部显式告知 conductor，避免其反复重派已取消任务。
        skipped_cancelled: List[str] = []
        for raw in tasks:
            raw_task_id = raw.get("task_id")
            # RP1 (round34): 已取消任务拒绝派发 —— cancel_pending_task 对未派发
            # 任务只置计划层标记，若放行会走下方"未知 task_id 回退 tool-passed
            # 值"路径复活（旧行为下取消形同虚设）。
            if raw_task_id and raw_task_id in self._cancelled_plan_ids:
                skipped_cancelled.append(str(raw_task_id))
                logger.info(
                    "跳过已取消任务 task_id=%s run=%s", raw_task_id, self.run_id
                )
                continue
            raw_schema = raw.get("output_schema")
            output_schema = raw_schema if isinstance(raw_schema, dict) else None
            if raw_task_id and raw_task_id in self._plan_by_id:
                # P2-7 计划权威：goal/agent 以计划为准（计划卡
                # 编辑在派发前生效的杠杆点）。depends_on 直接随 plan_json 透传。
                plan_item = self._plan_by_id[raw_task_id]
                task_id = raw_task_id
                agent_id = str(plan_item.get("agent_id", raw.get("agent_id", "primary")))
                goal = str(plan_item.get("goal", raw.get("goal", "")))
                self._dispatched_plan_ids.add(task_id)
            elif raw_task_id:
                # 未知 task_id（不在计划）→ 回退 tool-passed 值，允许 conductor 动态加任务。
                task_id = raw_task_id
                agent_id = str(raw.get("agent_id", "primary"))
                goal = str(raw.get("goal", ""))
            else:
                # 缺 task_id（malformed/旧客户端）→ 自分配（保留 _next_task_index 作缺省计数器）。
                # 跳过循环：候选号撞计划编号或已用状态则递增（计划权威下 t1..tN 已占用）。
                task_id = f"t{self._next_task_index + 1}"
                while task_id in self._plan_by_id or task_id in self._states:
                    self._next_task_index += 1
                    task_id = f"t{self._next_task_index + 1}"
                self._next_task_index += 1
                agent_id = str(raw.get("agent_id", "primary"))
                goal = str(raw.get("goal", ""))
            # 安全前置：task_id 白名单校验，防止路径穿越。
            if not _TASK_ID_RE.fullmatch(task_id):
                safe_id = re.sub(r"[^A-Za-z0-9_-]", "_", task_id)[:64] or "t_unsafe"
                logger.warning("task_id 不合规，已替换: %r -> %s", task_id, safe_id)
                task_id = safe_id
            followup_of = raw.get("followup_of")
            plan_item = self._plan_by_id.get(task_id)
            raw_acceptance = plan_item.get("acceptance") if plan_item else None
            acceptance_criteria = normalize_plan_acceptance(raw_acceptance)
            plan_parent_task_id = (
                plan_item.get("parent_task_id") if plan_item else None
            )
            plan_depth = _safe_depth(plan_item.get("depth", 0)) if plan_item else 0
            # L1 (2026-08-23): 自指 followup 守卫 —— task 引用自身不构成有效续聊。
            # 缺守卫时隐式自环依赖会被 build_waves 判环拒掉整批；改为 warning 后
            # 降级普通任务（与其余无效 followup_of 同一降级路径）。
            parent_task_id = (
                followup_of
                if isinstance(followup_of, str)
                and followup_of != task_id
                and followup_of in self._states
                and self._states[followup_of].status == "done"
                else None
            )
            # L2 (2026-08-23): 降级可见性 —— followup_of 已携带但无法建立父依赖
            # （不存在/未完成/自指）→ 置位，_aggregate 对 conductor 显式提示。
            followup_degraded = followup_of is not None and parent_task_id is None
            if parent_task_id is not None:
                # 续聊必须复用父任务的 agent/profile，避免历史 system prompt
                # 与新任务角色不一致；调用方传入的 agent_id 仅用于普通任务。
                agent_id = self._states[parent_task_id].agent_id
                # 续聊 goal 是新的 user 消息，不能被计划中的原始 goal 覆盖。
                goal = str(raw.get("goal", ""))
            # M7（2026-12-04）：任务级级联策略覆盖 —— 非法值一律忽略，
            # 回落 ``OrchSettings.cascade_policy`` 全局默认。
            raw_cascade = raw.get("cascade_policy")
            cascade_policy = (
                raw_cascade
                if isinstance(raw_cascade, str)
                and raw_cascade in CASCADE_POLICIES
                else None
            )
            state = ChatTaskState(
                task_id=task_id,
                agent_id=agent_id,
                goal=goal,
                output_schema=output_schema,
                parent_task_id=plan_parent_task_id,
                depth=plan_depth,
                followup_parent_id=parent_task_id,
                followup_degraded=followup_degraded,
                parent_tool_call_id=self._current_tool_call_id,
                cascade_policy=cascade_policy,
                acceptance_criteria=acceptance_criteria,
            )
            if followup_of is not None and state.followup_parent_id is None:
                logger.warning(
                    "无效 followup_of=%r，任务 %s 降级为普通新任务",
                    followup_of,
                    task_id,
                )
            # RD2/RD13 (round10/13): 重派原语 —— 源任务须本 run 内存在、非
            # 自身、且未 done（done 用 followup_of 续聊）。同批场景下源在
            # 解析时可能尚未执行（queued/running 也接受），失败原因由
            # _apply_retry_inheritance 在执行期读取。无效（不存在/done/自指）
            # 降级普通新任务（与无效 followup_of 同款降级路径）。
            retry_of_raw = raw.get("retry_of")
            state.retry_of = (
                retry_of_raw
                if isinstance(retry_of_raw, str)
                and retry_of_raw != task_id
                and retry_of_raw in self._states
                and self._states[retry_of_raw].status != "done"
                else None
            )
            # RD14 (round22): 重派链防失控上限 —— 每 run 重派次数超
            # max_retry_of_chains 时降级普通任务，防止 conductor 误判时
            # 无限链式重派（t3←t2←t1…）导致 token/时长成本失控。
            _retry_cap = getattr(self.settings, "max_retry_of_chains", 10)
            if state.retry_of is not None:
                self._redeploy_count += 1
                if self._redeploy_count > _retry_cap:
                    logger.warning(
                        "重派次数 %d 超过上限 %d，任务 %s 降级为普通新任务",
                        self._redeploy_count,
                        _retry_cap,
                        task_id,
                    )
                    state.retry_of = None
            if retry_of_raw is not None and state.retry_of is None:
                logger.warning(
                    "无效 retry_of=%r，任务 %s 降级为普通新任务",
                    retry_of_raw,
                    task_id,
                )
            # P2-R: 单 run 子代理总数上限（0 = 不限）—— 超限任务显式标 failed
            # 并参与聚合/级联，不进入 wave 执行。
            _cap_limit = getattr(self.settings, "max_total_subagents_per_run", 24)
            _cap_ok, _cap_used = get_subagent_governor().try_reserve_total(
                self.run_id, limit=_cap_limit
            )
            if not _cap_ok:
                state.status = "failed"
                state.error = (
                    f"subagent_limit_per_run: 本 run 子代理总数上限"
                    f"（{_cap_limit}）已达（{_cap_used}），拒绝派发任务 {task_id}"
                )
                state.finished_at = time.time()
                logger.warning(
                    "run %s 子代理总数超限（limit=%s used=%s），任务 %s 拒绝派发",
                    self.run_id,
                    _cap_limit,
                    _cap_used,
                    task_id,
                )
            self._states[state.task_id] = state
            states.append(state)
            self._emit_task_status(state)  # queued

        # P1 拓扑调度 (spec 2026-08-21): 派发前环预检 —— 拒单时未发任何
        # 子代理、仅 queued 事件。错误经工具层回传 conductor 可自纠重派。
        batch_plan_deps: Dict[str, List[str]] = {}
        for raw_item in tasks:
            rid = raw_item.get("task_id")
            if rid and rid in self._plan_by_id:
                batch_plan_deps[str(rid)] = [
                    str(d)
                    for d in (self._plan_by_id[rid].get("depends_on") or [])
                ]
        cycle = find_cycle(batch_plan_deps)
        if cycle:
            raise ValueError(
                "任务依赖存在环，拒绝派发：" + " -> ".join(cycle)
                + "。请修正 depends_on 后重新派发。"
            )

        def _register_cancel_events(state: ChatTaskState) -> None:
            """登记任务的 skip / merged 取消事件档案（B3 单任务跳过通道）。

            M5 (2026-12-04): 前缀缓存闸门串行化 wave 首批派发，第二个任务
            的 ``_run_one`` 要等首个跑完才开始。若事件档案也随 ``_run_one``
            懒登记，排队中的任务在首个完成前无法被 ``cancel_task`` 受理 ——
            故改为派发前整波预登记。
            """
            if state.task_id in self._task_skip_events:
                return
            self._task_skip_events[state.task_id] = asyncio.Event()
            self._task_cancel_events[state.task_id] = asyncio.Event()

        async def _run_one(state: ChatTaskState) -> None:
            # B3 (2026-09-09): 单任务跳过 —— 每任务一对事件：``skip``（用户
            # 单任务跳过信号，cancel_task 置位）与 ``merged``（run 级取消 ∨
            # skip 的合并事件）。SubagentRunner 的 interrupt watcher 只收
            # 单个事件，故经 relay 把两个源都汇入 merged；runner 拿 merged
            # 后，run 级取消与单任务跳过走同一条软中断通道。
            _register_cancel_events(state)
            skip = self._task_skip_events[state.task_id]
            merged = self._task_cancel_events[state.task_id]

            async def _relay(src: asyncio.Event) -> None:
                await src.wait()
                merged.set()

            relays = [
                asyncio.ensure_future(_relay(self._cancelled)),
                asyncio.ensure_future(_relay(skip)),
            ]
            # 源事件已置位时同步汇入 —— relay 任务尚未获得调度机会，
            # 否则 cancel-before-dispatch 场景守卫会漏判（历史语义回归）。
            if self._cancelled.is_set() or skip.is_set():
                merged.set()
            try:
                await _run_one_inner(state, skip, merged)
            finally:
                self._task_skip_events.pop(state.task_id, None)
                self._task_cancel_events.pop(state.task_id, None)
                for relay_task in relays:
                    relay_task.cancel()

        async def _run_one_inner(
            state: ChatTaskState,
            task_skip: asyncio.Event,
            merged_cancel: asyncio.Event,
        ) -> None:
            async with self._semaphore, get_subagent_governor().seat(self.run_id):
                # P2-9 (2026-08-14) + P0-3 (2026-08-20): 取消后 queued 任务不再启动
                # （转 cancelled）。守卫在 acquire 之后 —— 排队等槽的任务 cancel 前
                # 已越过入口，拿到槽后再判一次才真正短路；running 子任务经
                # SubagentRunner interrupt watcher 打断（interrupt_event=merged）。
                # B3: run 级取消与单任务跳过共用该守卫，error 文案区分。
                if merged_cancel.is_set():
                    state.status = "cancelled"
                    # BU6 (round16): 归因细分 —— 预算触顶 / 用户取消 / 单任务跳过
                    # 三者互斥。预算触顶经 _cancelled 传播收口，故须先判
                    # _budget_exceeded（否则全部误归因为用户取消）；与 dispatch
                    # 入口拒绝同前缀（budget_exceeded），任务树与排障可 grep。
                    if self._budget_exceeded:
                        state.error = (
                            f"budget_exceeded: 本 run token 预算"
                            f"（{self._budget_limit}）已耗尽"
                        )
                    elif self._wall_clock_exceeded:
                        state.error = (
                            f"wall_clock_exceeded: 本 run 墙钟上限"
                            f"（{self._wall_clock_limit_min} 分钟）已到"
                        )
                    elif self._cancelled.is_set():
                        state.error = "cancelled by user"
                    else:
                        state.error = "skipped by user"
                    self._emit_task_status(state)
                    return
                # Phase 3 (2026-10-28): auto_confirm 步骤在执行前暂停，
                # 等待用户 continue/skip/abort。取消/单任务跳过/超时统一收口。
                _confirm_action = await self._await_step_confirm(state, task_skip)
                if _confirm_action == "abort":
                    state.status = "cancelled"
                    state.error = "aborted at step confirmation"
                    state.finished_at = time.time()
                    self._emit_task_status(state)
                    return
                if _confirm_action == "skip":
                    state.status = "skipped"
                    state.error = "skipped at step confirmation"
                    state.finished_at = time.time()
                    self._emit_task_status(state)
                    return
                state.status = "running"
                state.started_at = time.time()
                self._emit_task_status(state)
                # 让其他子任务也有机会 emit running,保证 queued/running/done 三阶段序
                await asyncio.sleep(0)
                # RV1 (round8): 已完成任务回放 —— 计划条目带 preset_output
                # （rerun-failed 场景由端点注入原 output_preview）时直接收口
                # done：不建 lane、不派子代理、零 LLM 调用；histories 注入
                # user/assistant 对供 followup 回放与下游聚合。
                _plan_item = self._plan_by_id.get(state.task_id)
                _preset = _plan_item.get("preset_output") if _plan_item else None
                if isinstance(_preset, str) and _preset.strip():
                    preset_text = _preset.strip()
                    state.status = "done"
                    state.output = preset_text
                    self._histories[state.task_id] = [
                        {"role": "user", "content": state.goal},
                        {"role": "assistant", "content": preset_text},
                    ]
                    state.finished_at = time.time()
                    self._consume_queued_messages(state)
                    self._emit_task_status(state)
                    return
                # RT23 (round23) / M4.3b: 设置任务 + run 归因 ContextVar ——
                # 子代理执行期间 LLM 用量自动携带 task_id/run_id（ContextVar
                # 随 asyncio 任务传播）。必须位于 preset 回放早退之后：回放
                # 不产生 LLM 调用，且早退路径不经 finally 清理（设置在早退
                # 之前会泄漏归因到下一个任务）。
                # P2-T: write-ahead claim —— 真正开跑前先落 claim（owner + 租约），
                # 崩溃恢复据此判定孤儿并做有界自动续跑；其他活跃执行者占用时
                # 任务明确失败（防并发重复执行）。
                try:
                    _claimed = self._task_board.claim(
                        self.run_id, state.task_id, self._claim_owner
                    )
                except Exception:  # noqa: BLE001 — 任务板故障不阻断执行
                    _claimed = True
                if not _claimed:
                    state.status = "failed"
                    state.error = (
                        f"task_claim_conflict: 任务 {state.task_id} 已被其他执行者占用"
                    )
                    state.finished_at = time.time()
                    self._emit_task_status(state)
                    return
                set_current_task_id(state.task_id)
                set_current_run_id(self.run_id)
                # O2 (2026-09-08): wall-clock 超时 —— wait_for 取消内层协程
                # （子 run_loop 的 async for 在取消点收口，同 agent_tool 异步
                # 通路的 L12 根修语义）。0 = 关闭。超时任务置 failed（error
                # 前缀 task_timeout:），下游依赖任务由既有级联闭包收口。
                task_timeout = getattr(self.settings, "subagent_task_timeout_s", 0)
                try:
                    if task_timeout and task_timeout > 0:
                        content = await asyncio.wait_for(
                            self._run_subagent(state), timeout=task_timeout
                        )
                    else:
                        content = await self._run_subagent(state)
                    state.status = "done"
                    state.output = content
                    # P2-S：任务成功 → 消费 queued（new_followup）消息转 followup。
                    self._consume_queued_messages(state)
                except asyncio.TimeoutError:  # noqa: UP041 — py3.8 下 ≠ 内建 TimeoutError
                    state.status = "failed"
                    state.error = (
                        f"task_timeout: 子任务执行超过 {task_timeout} 秒，已强制终止"
                    )
                    logger.warning(
                        "subagent %s 超时（%ss），已终止", state.task_id, task_timeout
                    )
                except Exception as exc:  # noqa: BLE001 — 单任务失败隔离
                    # P0-3 (2026-08-20): cancel 触发的异常 → cancelled 而非 failed
                    # （SubagentRunner 已有 interrupt 通道，见 P0-1/P0-3）。
                    # B3: 单任务跳过（merged 置位但 run 未取消）同归 cancelled。
                    # R95 (2026-09-22): merged 由 relay 任务异步汇入 —— 若
                    # cancel()/skip 与子任务异常之间没有 await 让 relay 获得调度
                    # （本测试即此场景），merged 尚未置位会被误判 failed。此处
                    # 并查两个源事件，消除对 relay 调度时序的依赖。
                    state.status = (
                        "cancelled"
                        if (
                            merged_cancel.is_set()
                            or self._cancelled.is_set()
                            or task_skip.is_set()
                        )
                        else "failed"
                    )
                    state.error = str(exc)
                    logger.warning("subagent %s failed: %s", state.task_id, exc)
                finally:
                    state.finished_at = time.time()
                    self._emit_task_status(state)
                    # M3.2: 失败终态 → 向 conductor 注入带失败上下文的 re-plan 提示
                    if state.status == "failed":
                        self._record_plan_failure(state)
                        self._inject_replan_hint(state)
                    # BU2 (round11): 每任务终态后预算守门 —— 超限置位
                    # _cancelled，同批 queued 任务经既有 merged 守卫收口。
                    self._check_run_budget()
                    # BU11 (round21): 墙钟守门 —— run 整体时长超限同款收口。
                    self._check_run_wall_clock()
                    # RT23 (round23) / M4.3b: 清除任务/run 归因 ContextVar。
                    set_current_task_id(None)
                    set_current_run_id(None)

        # P1 拓扑调度 (spec 2026-08-21): 依 depends_on 分波执行。
        # - 波内 asyncio.gather 全并行（信号量限流不变）
        # - 波间屏障：上一波全部终态才进下一波
        # - 级联取消：上游 failed/stopped → 传递闭包内未启动下游直接置 failed
        #   （不发子代理运行），error 前缀 blocked_by_failed:<根因上游>。
        # 用户全局取消时不做级联标注（下游由 _run_one 统一转 cancelled）。
        deps_by_id: Dict[str, List[str]] = {}
        for state in states:
            plan_item = self._plan_by_id.get(state.task_id)
            raw_deps = (
                [str(d) for d in (plan_item.get("depends_on") or [])]
                if plan_item
                else []
            )
            deps_by_id[state.task_id] = [
                d for d in raw_deps if d in self._states and d != state.task_id
            ]
            # 仅续聊父任务构成隐式执行依赖；计划层级父任务不参与调度
            # （spec 2026-09-19 §设计原则：parent 只表达归属与展示）。
            if (
                state.followup_parent_id
                and state.followup_parent_id not in deps_by_id[state.task_id]
            ):
                deps_by_id[state.task_id].append(state.followup_parent_id)

        # RD13 (round13): 重派任务剥离指向重派源的依赖 —— 源在同批先行失败
        # 时，波间闭包会把依赖它的重派任务连带判死（blocked_by_failed:），
        # 重派语义要求其独立执行（其余依赖保留波次语义）。
        for state in states:
            if state.retry_of and state.retry_of in deps_by_id.get(state.task_id, []):
                deps_by_id[state.task_id] = [
                    dep for dep in deps_by_id[state.task_id] if dep != state.retry_of
                ]

        try:
            waves = build_waves([s.task_id for s in states], deps_by_id)
        except DependencyCycleError as exc:  # 预检漏网（自指等）兜底
            raise ValueError(
                "任务依赖存在环，拒绝派发：" + " -> ".join(exc.cycle)
            ) from exc

        # P1-5（2026-12-11）：波内写范围重叠注解 —— 按全量计划重算（覆盖
        # 运行中动态调整的计划），仅告警，失败绝不阻塞派发。
        try:
            self._annotate_write_overlaps()
        except Exception as exc:  # noqa: BLE001 — 告警增强不阻塞派发
            logger.debug("写范围重叠注解失败 run=%s: %s", self.run_id, exc)

        by_id = {s.task_id: s for s in states}
        cumulative_failed: Set[str] = set()
        total_waves = len(waves)
        for wave_idx, wave in enumerate(waves):
            self._emit_wave(wave_started_event(wave_idx, total_waves, wave))
            runnable = [
                by_id[tid]
                for tid in wave
                if by_id[tid].status not in ("failed", "cancelled")
            ]
            # M5: 闸门串行化首批派发 —— 取消事件档案须在派发前整波登记，
            # 否则排队中的任务在首个任务完成前无法被 cancel_task 受理。
            for state in runnable:
                _register_cancel_events(state)
            await self._cache_gate.gather(
                [_run_one(s) for s in runnable],
                prefix_key=f"wave-{wave_idx}",
            )
            self._emit_wave(wave_completed_event(wave_idx, total_waves, wave))
            if self._cancelled.is_set():
                continue
            newly_failed = {
                s.task_id for s in runnable if s.status in ("failed", "cancelled")
            }
            if not newly_failed:
                continue
            # M7（2026-12-04）：级联策略下沉到 ``orchestration.cascade`` ——
            # fail（下游判死，默认）/ skip（下游标记跳过）/ continue
            #（仅记录不阻断，下游照常执行）。
            apply_cascade_failure(
                by_id,
                deps_by_id,
                newly_failed,
                cumulative_failed,
                self._emit_task_status,
                policy=self.settings.cascade_policy,
            )
        # RP1 (round34): 本次请求的任务全部已被取消 —— 直接回错误，不跑聚合
        # 与 reviewer（空 states 会让复核收到无意义载荷）。
        if not states and skipped_cancelled:
            raise ValueError(
                "all_tasks_cancelled: 本次请求的任务（"
                + ", ".join(skipped_cancelled)
                + "）均已被取消，未派发任何子任务。如需执行请先用 "
                "add_task_to_plan 重新添加。"
            )
        aggregated = self._aggregate(states)
        # P0-2 验证环：仅当本次调用已覆盖 plan 全部任务后跑 reviewer；
        # 失败降级跳过（绝不阻塞聊天）。
        # Wave 2 P1-4: 加 _reviewed 一次性守卫 —— 同一 run 只 review 一次。
        # 2026-09-06: repo 层已改为 INSERT OR REPLACE（幂等 upsert），不再
        # 因重复 task_id 抛 IntegrityError，但保留 _reviewed 守卫避免浪费
        # token 重复跑 reviewer。
        # P2-9/A8 fix round 1 (2026-08-14): 取消后不再拉 reviewer —— 单批全量
        # dispatch 中 cancel 时 plan_covered 已满足，跳过验证环避免浪费 token /
        # 落 review / 给已取消 run 推 task_review 事件。
        if (
            not internal
            and self.total_tasks
            and not self._reviewed
            and not self._cancelled.is_set()
        ):
            if self._plan_by_id:
                # 计划权威下：计划全部 task_id 已派发 → 触发验证环
                plan_covered = set(self._plan_by_id).issubset(self._dispatched_plan_ids)
            else:
                # 无计划（DB 空/读失败）→ 回退旧门（计数器覆盖 total）
                plan_covered = self._next_task_index >= self.total_tasks
            if plan_covered:
                self._reviewed = True
                aggregated = await self._run_plan_verification(states, aggregated)
        # RP1 (round34): 部分跳过时显式告知 —— 否则 conductor 看到"已收到
        # X/X"会误判全部完成，或反复重派已取消任务。
        if skipped_cancelled:
            aggregated += (
                "\n\n[注意] 以下任务已被取消，本次未派发："
                + ", ".join(skipped_cancelled)
                + "。请勿重派；如需执行请用 add_task_to_plan 重新添加。"
            )
<<<<<<< HEAD
=======
        if internal:
            return aggregated
>>>>>>> origin/main
        return self._maybe_append_plan_reconciliation(aggregated)

    def _maybe_append_plan_reconciliation(self, aggregated: str) -> str:
        """P2-W：计划漂移 / 未完成计划对账提示（每 run 至多一次，非递归）。

        - 漂移：当前内存计划与已批准基线 digest 不一致；
        - 未完成：全部计划任务已派发（plan_covered）但仍有非 done 任务；
        - 命中时向聚合文本追加一次 ``[计划对账]`` 提示（不递归、不额外发工具
          调用；``_plan_reconciled`` 保证每 run 至多一次），异常 fail-open。
        """
        if self._plan_reconciled or not self._plan_by_id:
            return aggregated
        try:
            from backend.orchestration.plan_freeze import (
                build_plan_drift,
                canonical_plan_digest,
            )

            current_tasks = list(self._plan_by_id.values())
            drift: Optional[Dict[str, Any]] = None
            if self._approved_plan_snapshot:
                drift = build_plan_drift(
                    self._approved_plan_snapshot,
                    current_tasks,
                    current_revision=self._plan_revision,
                )
            elif self._approved_plan_digest:
                current_digest = canonical_plan_digest(current_tasks)
                if current_digest != self._approved_plan_digest:
                    drift = {
                        "approved_digest": self._approved_plan_digest,
                        "current_digest": current_digest,
                        "added_task_ids": [],
                        "removed_task_ids": [],
                        "changed_task_ids": [],
                        "drift_count": 1,
                    }
            plan_ids = set(self._plan_by_id)
            plan_covered = plan_ids.issubset(self._dispatched_plan_ids)
            incomplete: List[str] = []
            if plan_covered:
                for tid in self._plan_by_id:
                    state = self._states.get(tid)
                    status = (
                        getattr(state, "status", "pending")
                        if state is not None
                        else "pending"
                    )
                    if status != "done":
                        incomplete.append(tid)
            if drift is None and not incomplete:
                return aggregated
            self._plan_reconciled = True
            parts: List[str] = []
            if drift:
                parts.append(
                    "计划相对已批准基线发生漂移"
                    f"（approved={drift.get('approved_digest')} → "
                    f"current={drift.get('current_digest')}；"
                    f"新增 {drift.get('added_task_ids') or []} / "
                    f"删除 {drift.get('removed_task_ids') or []} / "
                    f"修改 {drift.get('changed_task_ids') or []}）"
                )
            if incomplete:
                parts.append("计划仍有未完成子任务：" + ", ".join(incomplete[:10]))
            logger.warning("run %s 计划对账提示：%s", self.run_id, "；".join(parts))
            return aggregated + (
                "\n\n[计划对账] " + "；".join(parts)
                + "。请核对计划与实际结果：若需调整计划请使用 update_pending_task / "
                "cancel_pending_task / add_task_to_plan 并说明；否则基于现有结果直接给出"
                "最终汇总。（每 run 至多一次对账提示）"
            )
        except Exception as exc:  # noqa: BLE001 — 对账增强不阻塞聚合
            logger.debug("plan reconciliation note skipped: %s", exc)
            return aggregated

    async def _run_subagent(self, state: ChatTaskState) -> str:
        """执行单个子任务；成功留存 worktree 待验收（A4），失败则清理。"""
        workspace_dir = await self._create_worktree_for(state)
        succeeded = False
        try:
            out = await self._run_subagent_impl(state, workspace_dir)
            succeeded = True
            return out
        finally:
            if workspace_dir is not None:
                if succeeded:
                    await self._retain_worktree_for_acceptance(state, workspace_dir)
                else:
                    await self._remove_worktree_best_effort(state, workspace_dir)

    async def _remove_worktree_best_effort(
        self, state: ChatTaskState, workspace_dir: Path
    ) -> None:
        """失败/异常路径的 worktree 清理（原 finally 逻辑，原样下沉）。"""
        from backend.orchestration.worktree import remove_worktree_async

        try:
            await remove_worktree_async(workspace_dir)
        except Exception as exc:  # noqa: BLE001 — 清理不得覆盖任务结果
            logger.warning(
                "子任务 %s worktree 清理异常（忽略）: %s",
                state.task_id,
                exc,
            )
        if workspace_dir in self._worktree_dirs:
            self._worktree_dirs.remove(workspace_dir)

    async def _retain_worktree_for_acceptance(
        self, state: ChatTaskState, workspace_dir: Path
    ) -> None:
        """A4：成功 lane 的 worktree 留存待验收；标记失败则回落清理。"""
        lane_id = self._lane_id_for(state.task_id)
        try:
            lane = self.lane_registry.get_lane(lane_id)
            if lane is None:
                raise LookupError(f"lane 缺失：{lane_id}")
            lane.metadata["acceptance_pending"] = True
            lane.metadata["acceptance_retained_at"] = int(time.time() * 1000)
            if not self.lane_registry.update_lane(lane):
                raise RuntimeError("update_lane 返回 False")
            logger.info("子任务 %s worktree 已留存待验收：%s", state.task_id, workspace_dir)
        except Exception as exc:  # noqa: BLE001 — 标记失败回落清理，防孤儿
            logger.warning(
                "子任务 %s 留存标记失败，回落清理 worktree：%s", state.task_id, exc
            )
            await self._remove_worktree_best_effort(state, workspace_dir)

    def _upstream_results_block(self, task_id: str) -> str:
        """C1（2026-12-05）：直接依赖任务的已完成输出 → 下游 prompt 区块。

        只收集计划 ``depends_on`` 直接依赖：done 任务给输出正文（单条截断
        ``UPSTREAM_ITEM_MAX_CHARS``），失败任务给错误摘要；整体截断
        ``UPSTREAM_TOTAL_MAX_CHARS``。无依赖/无可收集结果 → 空串，调用方
        不加参数（旧 prompt 逐字不变）。
        """
        self._ensure_plan_loaded()
        item = self._plan_by_id.get(task_id)
        if not isinstance(item, dict):
            return ""
        deps = item.get("depends_on")
        if not isinstance(deps, list) or not deps:
            return ""
        parts: List[str] = []
        for dep in deps:
            state = self._states.get(str(dep))
            if state is None:
                continue
            if state.status == "done" and state.output:
                parts.append(
                    f"### {state.task_id}（{state.agent_id}）\n"
                    f"{state.output[:UPSTREAM_ITEM_MAX_CHARS]}"
                )
            elif state.status == "failed":
                err = (state.error or "unknown")[:200]
                parts.append(
                    f"### {state.task_id}（{state.agent_id}）[失败]\n{err}"
                )
        if not parts:
            return ""
        return "\n\n".join(parts)[:UPSTREAM_TOTAL_MAX_CHARS]

    async def _run_subagent_impl(
        self, state: ChatTaskState, workspace_dir: Optional[Path]
    ) -> str:
        """经 LaneExecutor 执行子任务（P0-1）：创建 lane+task，复用重试策略。

        子 agent 优先使用 worktree 的 ToolPolicy 根目录；不可用时回落 scratch。
        """
        task_id = f"task-{state.task_id}"
        lane_id = self._lane_id_for(state.task_id)
        scratch_dir = self._scratch_dir_for(state)
        scratch_dir.mkdir(parents=True, exist_ok=True)
        # P2-U（2026-12-16）：审批通知租约 —— 该子任务的审批请求经当前 SSE
        # 流投递；流已结束/被取消（不可投递）即 fail-closed，任务结束释放。
        approval_lease = self._make_approval_lease(state.task_id)
        if approval_lease is not None:
            self._active_approval_leases[state.task_id] = approval_lease

        parameters = {
            "goal": state.goal,
            "agent_id": state.agent_id,
            "scratch_dir": str(scratch_dir),
            "workspace_dir": str(workspace_dir) if workspace_dir else None,
        }
        if state.acceptance_criteria:
            # P2（2026-12-18）：计划验收标准透传给 LaneExecutor/task_review。
            parameters["acceptance_criteria"] = state.acceptance_criteria
        # M12 (2026-12-04): 事实账本回读 —— 规划期已确认的事实随任务包下发
        # 给子代理，减少重复侦察。账本不可用/无事实时保持原 prompt 不变。
        from backend.orchestration.fact_context import load_fact_context

        _fact_context = load_fact_context(self.session_id, run_id=self.run_id)
        if _fact_context:
            parameters["fact_context"] = _fact_context
        # C1（2026-12-05）：直接依赖任务的输出随任务包下发，建立真正的
        # 信息流（此前 depends_on 只决定执行顺序）。
        _upstream = self._upstream_results_block(state.task_id)
        if _upstream:
            parameters["upstream_results"] = _upstream
        self._apply_retry_inheritance(state, parameters)
        if state.followup_parent_id is not None:
            parameters["history"] = self._histories.get(state.followup_parent_id, [])
        elif state.parent_task_id:
            # P2: 规划层级父任务 → 子代理结构化交接（有界、仅供参考）。
            # 无父任务历史时保持 prompt 与旧版逐字一致。
            from backend.orchestration.handoff_context import (
                build_handoff_for_parent,
            )

            _handoff = build_handoff_for_parent(
                self._histories, state.parent_task_id
            )
            if _handoff:
                parameters["handoff_context"] = _handoff
        if state.output_schema is not None:
            parameters["output_schema"] = state.output_schema

        task = Task(
            task_id=task_id,
            name=f"Subtask {state.task_id}",
            description=state.goal,
            parameters=parameters,
            packet=TaskPacket(
                objective=state.goal,
                recovery_policy=RecoveryPolicy(
                    on_failure="retry", max_retries=self.settings.max_retries
                ),
            ),
        )
        # RT10 (round7): 重试退避配置（RecoveryPolicy.retry_backoff_secs）传入
        # 重试环——字段此前无消费者，重试是立即连发。
        _backoff_secs = task.packet.recovery_policy.retry_backoff_secs
        self.task_registry.create_task(task)
        self.task_registry.mark_running(task_id)

        lane = Lane(
            lane_id=lane_id,
            task_id=task_id,
            run_id=self.run_id,
            agent_id=state.agent_id,
            worktree=str(workspace_dir) if workspace_dir else None,
            metadata={"task_id": state.task_id},
        )
        self.lane_registry.create_lane(lane)

        # 2026-12-18：停滞分级守护 —— 每子任务一个进度 tracker（idle 450s /
        # in-tool 1200s），看门狗按退避节奏发 task.stalled 事件 + run 通知。
        from backend.orchestration.stall_guard import (
            StallConfig,
            StallTracker,
            watch_stall,
        )

        _stall_cfg = StallConfig.from_env()
        _stall_tracker = StallTracker(_stall_cfg) if _stall_cfg.enabled else None

        # live-events P0: 子代理中间事件投影 —— 聊天镜像 + canonical
        # task.step.*。双通道均尽力而为，缺一不阻塞另一。
        sink = SubagentEventSink(
            run_id=self.run_id,
            task_id=state.task_id,
            entity_task_id=state.task_id,
            agent_id=state.agent_id,
            goal=state.goal,
            parent_tool_call_id=state.parent_tool_call_id,
            emit_chat=self._emit_chat_event,
            publish_event=self._make_publisher(),
            note_approval=lambda request_id: self._pending_approvals.setdefault(
                request_id, state.task_id
            ),
            # P2-S：子代理 report 汇报（子→父）—— 记账 + conductor 系统通知。
            note_report=lambda report, tool_call_id: self._record_task_report(
                state, report, tool_call_id
            ),
            # P2-U：审批租约 —— 不可投递时不发等待态（no_channel 立即拒绝）；
            # 非 GUI 结局（lease_released/timeout/interrupted）经 consume 收口。
            approval_deliverable=(
                approval_lease.deliverable
                if approval_lease is not None
                else None
            ),
            consume_approval=self._consume_pending_approval,
            stall_tracker=_stall_tracker,
        )
        self._live_sinks[state.task_id] = sink

        # M1: 与状态事件并行落盘过程消息（思考/正文/工具全文），供任务详情
        # 的 Transcript 视图回看；recorder 自身吞错，不影响执行与状态投影。
        transcript = TaskTranscriptRecorder(
            run_id=self.run_id,
            task_id=state.task_id,
            goal=state.goal,
            agent_id=state.agent_id,
        )

        async def _event_sink(evt: Any) -> None:
            await sink(evt)
            await transcript(evt)

        # P2（2026-12-19）：AgentExecutor 接缝 —— inprocess（默认）仍走
        # SubagentRunner；SAGE_AGENT_EXECUTOR=external 时路由到外部命令执行器。
        _lane_interrupt = self._task_cancel_events.get(
            state.task_id, self._cancelled
        )
        executor = LaneExecutor(
            lane_registry=self.lane_registry,
            task_registry=self.task_registry,
            event_recorder=self.event_recorder,
            run_event_sink=build_run_event_sink(self._make_publisher()),
            run_id=self.run_id,
<<<<<<< HEAD
            agent_runner=SubagentRunner(
                self.llm_config,
                # B3: 消费本任务 merged 取消事件（run 级取消 ∨ 单任务跳过）；
                # 无档案（理论不可达，防御）回落 run 级事件。
                interrupt_event=self._task_cancel_events.get(
                    state.task_id, self._cancelled
                ),
                # M1: 经 _event_sink 扇出到状态投影 + transcript 落盘。
                event_sink=_event_sink,
                approval_mode=self.approval_mode,
                session_id=self.session_id,
                context_repo=self._context_repo,
                # O1: 投递用 canonical task_id（t1..tN，与 steer 端点一致），
                # 不是 lane 空间的 "task-tN"。
                context_task_id=state.task_id,
                # P2-S：run 隔离（并发 run 同名 task_id 不互相注入）。
                run_id=self.run_id,
                # M2.5: 任务级暂停（重试复用同一 PauseState）。
                pause_state=self._pause_state_for(state.task_id),
                # P2-U：父权限快照（仅收紧交集）+ 审批通知租约。
                permission_snapshot=self._permission_snapshot,
                approval_lease=approval_lease,
=======
            agent_runner=wrap_agent_runner(
                SubagentRunner(
                    self.llm_config,
                    # B3: 消费本任务 merged 取消事件（run 级取消 ∨ 单任务跳过）；
                    # 无档案（理论不可达，防御）回落 run 级事件。
                    interrupt_event=_lane_interrupt,
                    # M1: 经 _event_sink 扇出到状态投影 + transcript 落盘。
                    event_sink=_event_sink,
                    approval_mode=self.approval_mode,
                    session_id=self.session_id,
                    context_repo=self._context_repo,
                    # O1: 投递用 canonical task_id（t1..tN，与 steer 端点一致），
                    # 不是 lane 空间的 "task-tN"。
                    context_task_id=state.task_id,
                    # P2-S：run 隔离（并发 run 同名 task_id 不互相注入）。
                    run_id=self.run_id,
                    # M2.5: 任务级暂停（重试复用同一 PauseState）。
                    pause_state=self._pause_state_for(state.task_id),
                    # P2-U：父权限快照（仅收紧交集）+ 审批通知租约。
                    permission_snapshot=self._permission_snapshot,
                    approval_lease=approval_lease,
                ),
                interrupt_event=_lane_interrupt,
>>>>>>> origin/main
            ),
        )
        # O5 (2026-09-08): 子代理执行期间置位嵌套深度 —— AgentTool 据此
        # 拒绝孙代理派生（自定义 profile 白名单含 agent 工具时防穿透）。
        from backend.orchestration.depth import (
            current_subagent_depth,
            enter_subagent_depth,
            exit_subagent_depth,
        )

        # M15 (2026-12-04): 聊天子任务写入统一执行账本（fail-open）。
        from backend.orchestration.subtask_ledger import (
            begin_subtask_ledger,
            finish_subtask_ledger,
            task_tokens,
        )

        ledger_run_id = begin_subtask_ledger(
            self.run_id, state.task_id, self.session_id
        )
        _ledger_started = time.time()
        _ledger_error: Optional[str] = None
        _ledger_cancelled = False
        depth_token = enter_subagent_depth(current_subagent_depth() + 1)
        _stall_task: Optional[asyncio.Task] = None
        try:
            if _stall_tracker is not None:
                async def _on_stall_verdict(verdict: Any) -> None:
                    await sink.emit_task_stalled(verdict.to_payload())

                def _stall_paused() -> bool:
                    # 2026-12-18：用户主动暂停的子任务不计停滞（暂停阻塞在迭代
                    # 边界，无事件；否则 450s 后误报 task.stalled）。
                    ps = self._task_pause_states.get(state.task_id)
                    return bool(getattr(ps, "paused", False))

                _stall_task = asyncio.create_task(
                    watch_stall(
                        _stall_tracker,
                        _on_stall_verdict,
                        poll_interval_s=_stall_cfg.poll_interval_s,
                        pre_poll=_stall_paused,
                    )
                )
            # RT10: backoff 仅对接受该 kwarg 的实现传递 —— 测试桩常见
            # (executor, lane, agent_id) 三参签名。mock.patch(side_effect=…)
            # 包装的 MagicMock 签名恒为 (*args, **kwargs)，须穿透到
            # side_effect 真实函数探测（run_lane_accepts_backoff），否则
            # kwarg 照样落进三参 fake 的 TypeError（CI 实证）。
            _pass_backoff = run_lane_accepts_backoff(run_lane_with_retry)
            # 2026-12-08：重试回调同样按签名探测后再传（旧三参桩兼容）。
            _pass_on_retry = run_lane_accepts_on_retry(run_lane_with_retry)
            _lane_kwargs: Dict[str, Any] = {}
            if _pass_backoff:
                _lane_kwargs["backoff_secs"] = _backoff_secs
            if _pass_on_retry:
                _lane_kwargs["on_retry"] = lambda _r: self._publish_task_retrying(
                    state, _r
                )
            result = await run_lane_with_retry(
                executor, lane, state.agent_id, **_lane_kwargs
            )
            # Wave 2 Minor 2 fix: 防御性 max-iteration guard。run_lane_with_retry
            # 理论上内循环会收敛（max_retries 耗尽 → failed 终态），但防未来
            # executor 退化一直返回 retrying 导致 hang，调用层设硬上限。
            iterations = 0
            while result.get("status") == "retrying":
                iterations += 1
                if iterations >= self.settings.max_lane_iterations:
                    raise RuntimeError(
                        f"MAX_ITERATIONS_EXCEEDED: retry loop exceeded "
                        f"max_iterations={self.settings.max_lane_iterations}"
                    )
                result = await run_lane_with_retry(
                    executor, lane, state.agent_id, **_lane_kwargs
                )
            # M15: 失败/异常状态在 try 内登记错误，供 finally 写 ledger
            # （后续 raise 发生在 finally 之后，不重复入账）。
            if result.get("status") == "failed":
                _ledger_error = str(result.get("error", "subtask failed"))
            elif result.get("status") != "succeeded":
                _ledger_error = (
                    f"subtask unexpected status: {result.get('status')}"
                )
        except asyncio.CancelledError:
            _ledger_cancelled = True
            raise
        except Exception as exc:  # noqa: BLE001 — 先记账再原样抛出
            _ledger_error = str(exc)
            raise
        finally:
            self._live_sinks.pop(state.task_id, None)
            if _stall_task is not None:
                _stall_task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await _stall_task
            exit_subagent_depth(depth_token)
            # P2-U：租约释放 → 该子任务名下挂起审批立即以 lease_released 收口。
            if approval_lease is not None:
                self._active_approval_leases.pop(state.task_id, None)
                with contextlib.suppress(Exception):  # 释放尽力而为
                    approval_lease.release()
            # P2-U：任务收尾清理其名下待决审批映射（非 GUI 结局残留不外泄）。
            self._drop_task_pending_approvals(state.task_id)
            finish_subtask_ledger(
                ledger_run_id,
                error=_ledger_error,
                cancelled=_ledger_cancelled,
                seconds_used=time.time() - _ledger_started,
                tokens_used=task_tokens(
                    self.session_id, state.task_id, _ledger_started
                ),
            )

        # 重试信息回填 state → task_status 事件携带
        state.retry_count = lane.metadata.get("retry_count", 0) if lane.metadata else 0
        # Round 4 (2026-09-19): 验收摘要回填 → 聚合时注入 reviewer 输入。
        raw_acceptance = result.get("acceptance")
        if isinstance(raw_acceptance, dict):
            state.acceptance = raw_acceptance
        if result.get("status") == "failed":
            raise RuntimeError(result.get("error", "subtask failed"))
        if result.get("status") != "succeeded":
            raise RuntimeError(f"subtask unexpected status: {result.get('status')}")
        result_payload = result.get("result")
        if isinstance(result_payload, dict):
            messages = result_payload.get("messages")
            if isinstance(messages, list):
                self._histories[state.task_id] = list(messages)
        return result_payload["output"]

    def _apply_retry_inheritance(
        self, state: ChatTaskState, parameters: Dict[str, Any]
    ) -> None:
        """RD2 (round10): 重派继承（就地改 parameters）。

        源任务 scratch 现场延续（避免重派=从零再来）+ error 注入 retry_hint
        （RT9 消费端前置"【重试 · 第 N 次】上次执行失败…"进子代理 prompt）。
        非 retry 任务（state.retry_of 为空）无操作。
        """
        if not state.retry_of:
            return
        src_state = self._states.get(state.retry_of)
        src_task = self.task_registry.get_task(f"task-{state.retry_of}")
        src_scratch = (
            src_task.parameters.get("scratch_dir") if src_task is not None else None
        )
        if isinstance(src_scratch, str) and src_scratch:
            parameters["scratch_dir"] = src_scratch
        parameters["retry_hint"] = {
            "attempt": (src_state.retry_count if src_state is not None else 0) + 1,
            "last_error": str(
                (src_state.error if src_state is not None else None) or "unknown"
            )[:2000],
        }
        logger.info(
            "任务 %s 为 %s 的重派（继承 scratch 现场 + 失败原因）",
            state.task_id,
            state.retry_of,
        )

    async def _create_worktree_for(self, state: ChatTaskState) -> Optional[Path]:
        """按配置为任务创建 worktree；任何不可用情况都回落 scratch。

        所有 git/路径操作在线程中执行，异常一律降级为 None —— 绝不阻塞聊天。
        """
        if not self.settings.worktree_isolation or not self.workspace_root:
            return None
        try:
            from backend.orchestration.worktree import (
                create_worktree_async,
                is_git_repo_async,
            )

            repo = Path(self.workspace_root)
            if not await is_git_repo_async(repo):
                logger.warning(
                    "worktree 隔离不可用，子任务 %s 回落 scratch", state.task_id
                )
                return None
            worktree_dir = (
                Path(get_database().db_path).parent
                / WORKTREES_ROOT
                / self.run_id
                / state.task_id
            )
            if await create_worktree_async(repo, worktree_dir):
                self._worktree_dirs.append(worktree_dir)
                return worktree_dir
            logger.warning("worktree 隔离不可用，子任务 %s 回落 scratch", state.task_id)
            return None
        except Exception as exc:  # noqa: BLE001 — 创建异常降级 scratch
            logger.warning(
                "worktree 隔离创建异常，子任务 %s 回落 scratch: %s",
                state.task_id,
                exc,
            )
            return None

    def _scratch_dir_for(self, state: ChatTaskState) -> Path:
        """子任务隔离目录：``<data_dir>/orch_scratch/<run_id>/<task_id>``。"""
        data_dir = Path(get_database().db_path).parent
        root = (data_dir / self.settings.scratch_root / self.run_id).resolve()
        candidate = (root / state.task_id).resolve()
        # containment: resolve() 后必须仍在 root 内，防符号链接或 ".." 逃逸。
        # Windows fix (2026-09-06): 原实现用 ``startswith(str(root) + "/")``,
        # 而 Windows 分隔符是 ``\`` —— 判断恒 False,每次 dispatch 都误报
        # "task_id 路径穿越"。改用 ``Path.relative_to``（语义等价且跨平台,
        # py3.8 兼容的 try/except 写法）。
        try:
            candidate.relative_to(root)
        except ValueError:
            raise ValueError(f"task_id 路径穿越: {state.task_id!r}") from None
        return candidate

    def _check_run_budget(self) -> None:
        """BU2 (round11): 任务终态后预算守门 —— 超限触发 run 级取消。

        预算键 ``OrchSettings.run_token_budget``（0 = 关闭）。用量窗口 =
        首次派发时间戳起的本 session 累计 total_tokens（O3 使子代理用量
        归因到同一 session）。只触发一次；usage 读取 fail-open 返 0，
        守门降级绝不误触发。
        BU7 (round18): 80% 跨越点一次性预警（WARNING 日志），提前暴露
        "即将触顶"，用户/排障可感知；不改变守门行为。
        """
        budget = getattr(self.settings, "run_token_budget", 0)
        if budget <= 0 or self._budget_exceeded:
            return
        if not self.session_id or not self._first_dispatch_at:
            return
        from backend.services.usage_tracker import UsageTracker

        used = UsageTracker().session_usage_since(
            self.session_id, int(self._first_dispatch_at * 1000)
        )
        if used > budget:
            self._budget_exceeded = True
            self._budget_limit = budget
            logger.warning(
                "run %s 触发 token 预算上限：已用 %d > 预算 %d，剩余任务停止派发",
                self.run_id,
                used,
                budget,
            )
            self._cancelled.set()
        elif used >= budget * 4 // 5:
            # BU7: 80% 预警 —— 一次性（_budget_warned 防重复刷日志），不改变守门行为。
            if not self._budget_warned:
                self._budget_warned = True
                logger.warning(
                    "run %s 接近 token 预算上限：已用 %d / 预算 %d（≥80%%）",
                    self.run_id,
                    used,
                    budget,
                )

    def _check_run_wall_clock(self) -> None:
        """BU11 (round21): run 级墙钟守门 —— 超限时触发与预算同款收口。

        预算键 ``OrchSettings.run_wall_clock_limit_min``（分钟，0 = 关闭）。
        窗口 = 首次派发起的墙钟时长（每个任务都正常也可能整体跑飞，token
        预算管不住这种失控形态）。触发后经 ``_cancelled`` 传播收口；任务级
        归因 ``wall_clock_exceeded: …``（先于用户取消判断，避免误归因）。
        """
        limit_min = getattr(self.settings, "run_wall_clock_limit_min", 0)
        if limit_min <= 0 or self._wall_clock_exceeded:
            return
        if not self._first_dispatch_at:
            return
        elapsed_ms = int(time.time() * 1000) - int(self._first_dispatch_at * 1000)
        if elapsed_ms >= limit_min * 60_000:
            self._wall_clock_exceeded = True
            self._wall_clock_limit_min = limit_min
            logger.warning(
                "run %s 触发墙钟上限：%d 分钟，剩余任务停止派发",
                self.run_id,
                limit_min,
            )
            self._cancelled.set()

    def _emit_task_status(
        self, state: ChatTaskState, *, lifecycle_override: Optional[str] = None
    ) -> None:
        """推 task_status 事件；队列满/关闭静默降级（进度尽力而为）。"""
        event: Dict[str, Any] = {
            "state": "task_status",
            "run_id": self.run_id,
            "task_id": state.task_id,
            "status": state.status,
            "agent_id": state.agent_id,
            "goal": state.goal,
            "error": state.error,
            "retry_count": state.retry_count,
            "output_preview": self._preview(state),
            "parent_tool_call_id": state.parent_tool_call_id,
            "parent_task_id": state.parent_task_id,
            "depth": state.depth,
        }
        # M14 (2026-12-04): 失败任务附带结构化恢复动作 —— 前端运行摘要
        # 据此渲染恢复 chips（重试/跳过/审批…），不再只有错误文本。
        if state.status == "failed":
            from backend.orchestration.failure_recovery import classify_failure

            event.update(
                classify_failure(
                    state.error,
                    attempt_count=state.retry_count,
                    max_attempts=self.settings.max_retries,
                )
            )
        # RD13+ (round15): 重派任务向前端透出 retry_of —— 任务树可标注
        # "重派"徽章（用户可追溯哪些任务是重做的）。None 时不带键。
        if state.retry_of:
            event["retry_of"] = state.retry_of
        # RP1 (round34): 被 LLM 动态调整过计划的任务透出 adjusted —— 任务树
        # 标"已调整"徽章，用户可追溯哪些任务是 conductor 在 run 中改过目标/
        # 新增/取消的。False 时不带键（保持事件体精简）。
        if state.task_id in self._adjusted_plan_ids:
            event["adjusted"] = True
        # BU13 (round24): 任务级消耗与时长可见性 —— 终态事件携带本任务真实
        # token 消耗与执行时长。BU9 曾带 run 窗口累计值（各任务重复计入，
        # 且被 run_token_budget>0 门槛挡住）；RT23 task_id 归因就绪后改查
        # task_usage_since（since 仍取 run 首派发，窗口不跨 run）。
        # 预算关闭也可见（对标 Claude Code per-task token 始终展示）；
        # queued/running 不查询（进行中用量意义有限，减少 DB 次数）。
        if (
            state.status in _TERMINAL_STATUSES
            and self.session_id
            and self._first_dispatch_at
        ):
            try:
                from backend.services.usage_tracker import UsageTracker

                event["used_tokens"] = UsageTracker().task_usage_since(
                    self.session_id,
                    state.task_id,
                    int(self._first_dispatch_at * 1000),
                )
            except Exception:  # noqa: BLE001 — 增强字段，失败不带键
                logger.debug("task_usage_since lookup skipped", exc_info=True)
            # M4.3b: 任务级金额（仅已知定价行；无已定价行不带键）。
            _used_cost = self._task_cost_usd(state.task_id)
            if _used_cost is not None:
                event["used_cost_usd"] = _used_cost
            # BU13 (round24): 执行时长（秒级时间戳差 ×1000）；两脚齐备才带键。
            if state.started_at and state.finished_at:
                event["duration_ms"] = int(
                    (state.finished_at - state.started_at) * 1000
                )
        try:
            self.entry_queue.put_nowait(event)
        except Exception:  # noqa: BLE001
            logger.debug("task_status 推送失败（队列满/关闭），忽略")
        # Wave 2 P1-4: 状态迁移同步写库。失败在 _persist_task_state 内部降级，
        # 绝不阻塞聊天进度推送。
        self._persist_task_state(state)
        self._publish_task_lifecycle(state, event_type=lifecycle_override)

    def _publish_task_retrying(
        self, state: ChatTaskState, result: Dict[str, Any]
    ) -> None:
        """executor 返回 retrying 时发布 canonical ``task.retrying``（2026-12-08）。

        此前 ``task.retrying`` 只有枚举与快照消费端、没有生产端；重试次数
        随任务状态回填，事件载荷携带最新 ``retry_count`` 供看板徽章。
        """
        retry_count = result.get("retry_count")
        if isinstance(retry_count, int):
            state.retry_count = retry_count
        self._publish_task_lifecycle(state, event_type="task.retrying")

    def _emit_wave(self, event: Dict[str, Any]) -> None:
        """推 wave_progress 事件；队列满/关闭静默降级（进度尽力而为）。"""
        try:
            self.entry_queue.put_nowait(event)
        except Exception:  # noqa: BLE001
            logger.debug("wave_progress 推送失败（队列满/关闭），忽略")

    # ==================== live-events P0/P1 ====================

    def notify_tool_call(self, tool_call_id: Optional[str]) -> None:
        """记录本批次 conductor 的 dispatch_subagents 工具调用 ID。

        由 ``DispatchSubagentsTool.execute_async`` 在 dispatch 前调用；
        ``subagent_event`` / ``task_status`` 载荷携带它，前端据此把子代理
        实时步骤关联到聊天流里的 "Delegate <goal>" 卡片。
        """
        self._current_tool_call_id = tool_call_id

    _TASK_LIFECYCLE_EVENTS = {
        "queued": "task.queued",
        "running": "task.started",
        "done": "task.succeeded",
        "failed": "task.failed",
        "cancelled": "task.cancelled",
        "skipped": "task.skipped",  # Phase 3: 用户跳过的 auto_confirm 步骤
    }

    def _publish_task_lifecycle(
        self, state: ChatTaskState, event_type: Optional[str] = None
    ) -> None:
        """任务状态迁移 → canonical ``task.*`` 事件（fire-and-forget）。

        canonical 流（Drawer/快照/observe_subagents 的事实源）此前在 chat
        派发路径没有任务级事件源，task.step.* 事件会被快照层因"task 未建"
        丢弃。这里把 task_status 迁移同步投影为 task.queued/started/
        succeeded/failed/cancelled，让 step/审批事件有归属的 task 实体。
        发布失败全吞（观测尽力而为，绝不阻塞派发循环）。

        M6（2026-12-04）：payload 扩展 —— 所有事件携带 ``retry_count`` 与
        ``parent_task_id``（供前端渲染父子关系与重派链），终态事件额外携带
        ``used_tokens`` / ``duration_ms`` / ``model``（供 LaneCard 徽章与
        BoardSummaryBar 聚合；查询均 fail-open，缺失时不带键）。
        """
        event_type = event_type or self._TASK_LIFECYCLE_EVENTS.get(state.status)
        publisher = self._make_publisher()
        if event_type is None or publisher is None:
            return
        payload: Dict[str, Any] = {"goal": state.goal, "agent_id": state.agent_id}
        # P2-U：权限快照摘要（观测字段；无快照不带键）。
        _snap = getattr(self, "_permission_snapshot", None)
        if _snap is not None:
            try:
                payload["permission_mode"] = getattr(
                    getattr(_snap, "mode", None), "value", None
                )
                payload["permission_digest"] = _snap.digest()
            except Exception:  # noqa: BLE001 — 观测字段失败不带键
                payload.pop("permission_mode", None)
                payload.pop("permission_digest", None)
        # 2026-12-08：依赖与标签透传 —— 依赖图（TaskDependencyGraph）与
        # 任务树摘要的数据源；计划项缺失时只有 label（goal 截断）。
        _plan_item = self._plan_by_id.get(state.task_id) or {}
        _deps = _plan_item.get("depends_on")
        if isinstance(_deps, (list, tuple)) and _deps:  # noqa: UP038 - Py3.8 win7 LTS requires tuple form
            payload["blocked_by"] = [str(dep) for dep in _deps]
        if state.goal:
            payload["label"] = state.goal[:120]
        # M6：所有事件携带层级与重试信息。
        payload["retry_count"] = state.retry_count
        if state.parent_task_id is not None:
            payload["parent_task_id"] = state.parent_task_id
        if state.status == "done":
            payload["output_preview"] = self._preview(state)
        elif state.status == "skipped":
            # 评审 M2：跳过原因进入快照/前端（snapshot_store 读 payload.reason）。
            payload["reason"] = state.error or "skipped"
        elif state.status == "failed":
            payload["error"] = state.error
            # M14 (2026-12-04): canonical task.failed 同步携带恢复动作。
            from backend.orchestration.failure_recovery import classify_failure

            payload.update(
                classify_failure(
                    state.error,
                    attempt_count=state.retry_count,
                    max_attempts=self.settings.max_retries,
                )
            )
        # M6：终态事件附带可观测性数据（token / 时长 / 模型）。
        if state.status in _TERMINAL_STATUSES:
            payload.update(self._terminal_observability(state))
        event = make_event(
            run_id=self.run_id,
            seq=0,
            event_type=event_type,
            producer="chat-dispatcher",
            entity={"task_id": state.task_id, "agent_id": state.agent_id},
            payload=payload,
        )

        async def _run() -> None:
            try:
                await publisher(event)
            except Exception as exc:  # noqa: BLE001 — 观测尽力而为
                logger.debug("task lifecycle 事件发布失败 task=%s: %s",
                             state.task_id, exc)

        try:
            asyncio.get_running_loop().create_task(_run())
        except RuntimeError:  # pragma: no cover — 均在协程上下文调用
            return

    def _terminal_observability(self, state: ChatTaskState) -> Dict[str, Any]:
        """M6：终态任务的可观测性 payload（``used_tokens`` / ``duration_ms`` / ``model``）。

        查询均 fail-open（异常 / 缺失条件 → 不带对应键，不阻断事件发布）。
        - ``duration_ms``：两脚时间戳齐备才计算（``started_at`` + ``finished_at``）。
        - ``used_tokens``：经 ``UsageTracker.task_usage_since`` 查 ``usage_events``
          表按 ``(session_id, task_id)`` 归因的累计 token。
        - ``model``：取本任务最近一次 LLM 调用的模型名（同一 ``usage_events`` 行）。
        """
        result: Dict[str, Any] = {}
        if state.started_at and state.finished_at:
            result["duration_ms"] = int((state.finished_at - state.started_at) * 1000)
        if not self.session_id or not self._first_dispatch_at:
            return result
        try:
            from backend.services.usage_tracker import UsageTracker

            result["used_tokens"] = UsageTracker().task_usage_since(
                self.session_id,
                state.task_id,
                int(self._first_dispatch_at * 1000),
            )
        except Exception:  # noqa: BLE001 — 增强字段，失败不带键
            logger.debug("terminal_observability: task_usage_since skipped", exc_info=True)
        try:
            from backend.data.database import _SQLITE_LOCK, get_database

            with _SQLITE_LOCK:
                row = get_database().get_connection().execute(
                    "SELECT model FROM usage_events"
                    " WHERE session_id = ? AND task_id = ?"
                    " ORDER BY created_at DESC LIMIT 1",
                    (self.session_id, state.task_id),
                ).fetchone()
            if row and row["model"]:
                result["model"] = row["model"]
        except Exception:  # noqa: BLE001 — 增强字段，失败不带键
            logger.debug("terminal_observability: model lookup skipped", exc_info=True)
        return result

    def set_approval_mode(self, mode: str) -> bool:
        """切换本 run 的子代理审批模式（"ask" | "auto"）；非法值返回 False。

        影响尚未启动的子任务（已运行中的子代理 enforcer 在构造时已定）。
        切换成功即向聊天流推 ``approval_mode`` 事件，前端任务树头部开关回显。
        """
        if mode not in _APPROVAL_MODES:
            return False
        self.approval_mode = mode
        self._emit_chat_event({
            "state": "approval_mode",
            "run_id": self.run_id,
            "mode": mode,
        })
        return True

    def _emit_chat_event(self, event: Optional[Dict[str, Any]]) -> None:
        """聊天流入队（subagent_event / approval_mode 镜像），降级同 task_status。"""
        if not event:
            return
        try:
            self.entry_queue.put_nowait(event)
        except Exception:  # noqa: BLE001 — 队列满/关闭不阻塞执行
            logger.debug("聊天镜像事件推送失败（队列满/关闭），忽略")

    def _make_publisher(self):
        """返回 canonical RunEvent 发布协程（EventHub.publish），未装配 → None。"""
        hub = self._event_hub
        if hub is None:
            try:
                from backend.api.orch_run_control import get_event_hub

                hub = get_event_hub()
            except Exception:  # noqa: BLE001 — 观测通道缺失不阻塞执行
                hub = None
        if hub is None:
            return None

        async def _publish(event: RunEvent) -> None:
            await hub.publish(event)

        return _publish

    def _task_producer_generation(self, task_id: str) -> int:
        """任务级 producer_generation（P2-S：供 SubagentMessagingMixin 发布
        ``task.context.*`` 时与新世代对齐；观测通道缺失回落 0）。

        放在 dispatcher 而非 mixin：``subagent_messaging`` 被 tools 链引用，
        import-linter 禁止该链静态 import ``backend.api``。
        """
        try:
            from backend.api.orch_run_control import get_snapshot_store

            store = get_snapshot_store()
            if store is not None:
                return store.get_task_producer_generation(self.run_id, task_id)
        except Exception:  # noqa: BLE001 — 观测通道缺失不阻塞
            return 0
        return 0

    async def resolve_approval(self, request_id: str, approved: bool) -> bool:
        """审批已应答 —— 回填 canonical ``task.approval_resolved`` + 聊天镜像。

        由 ``/permissions/{request_id}/answer`` 路由在 gate.answer 成功后调用
        （best-effort：未知 request_id / 通道缺失静默返回 False）。返回是否
        命中本 dispatcher 的待决审批。
        """
        task_id = self._pending_approvals.pop(request_id, None)
        if task_id is None:
            return False
        # 2026-12-18：审批已应答 —— 通知活跃 sink 结束等待态并刷新进度时钟
        # （临时 sink 无 tracker；审批通过后的工具执行期需回到 in-tool 计时）。
        live_sink = self._live_sinks.get(task_id)
        if live_sink is not None:
            live_sink.note_approval_resolved(request_id)
        state = self._states.get(task_id)
        publisher = self._make_publisher()
        if publisher is not None:
            sink = SubagentEventSink(
                run_id=self.run_id,
                task_id=task_id,
                entity_task_id=task_id,
                agent_id=state.agent_id if state is not None else "",
                goal=state.goal if state is not None else "",
                parent_tool_call_id=(
                    state.parent_tool_call_id if state is not None else None
                ),
                emit_chat=self._emit_chat_event,
                publish_event=publisher,
            )
            await sink.emit_approval_resolved(request_id, approved)
        return True

    # ------------------------------------------------------------------
    # Phase 3 (2026-10-28): 步骤级确认 —— auto_confirm 步骤派发前暂停
    # ------------------------------------------------------------------

    def _plan_item_auto_confirm(self, task_id: str) -> bool:
        """计划条目是否需要派发前确认。

        仅当本 run 启用 step_confirm 时才求值；用 confirm_marker 规则引擎
        对当前 goal 重新评估（计划经 update_plan 编辑后仍以最新文本为准）。
        引擎异常/缺 goal → 放行。
        """
        if not self._step_confirm_enabled:
            return False
        item = self._plan_by_id.get(task_id)
        if not item:
            return False
        try:
            from backend.orchestration.confirm_marker import mark

            return mark(item)
        except Exception as exc:  # noqa: BLE001 — 规则引擎故障不阻塞派发
            logger.debug("confirm_marker 求值失败 task=%s: %s", task_id, exc)
            return False

    def _resolve_all_step_confirms(self, action: str) -> None:
        """以统一动作唤醒并清空全部待决步骤确认（取消/中途收口用）。

        唤醒必须经 ``loop.call_soon_threadsafe`` —— 该方法可能在 FastAPI
        线程池调用方（cancel 端点）或 run 协程自身两种上下文被调用，前者
        跨线程，后者同线程但 ``Future.set_result`` 不会主动 wake 等待协程。
        ``call_soon_threadsafe`` 两条路径都安全。
        """
        pending, self._pending_step_confirms = self._pending_step_confirms, {}
        for fut, loop in pending.values():
            if not fut.done():
                loop.call_soon_threadsafe(fut.set_result, action)

    def resolve_step_confirm(self, task_id: str, action: str) -> bool:
        """用户应答步骤确认 —— 回填对应 Future。

        由 ``/orch/runs/{run_id}/step-confirm`` 端点调用。返回是否命中待决
        确认（未命中 → 端点转 409）。非法动作按 abort 处理。
        """
        if action not in ("continue", "skip", "abort"):
            action = "abort"
        entry = self._pending_step_confirms.pop(task_id, None)
        if entry is None:
            return False
        fut, loop = entry
        if fut.done():
            return False
        loop.call_soon_threadsafe(fut.set_result, action)
        return True

    async def _await_step_confirm(
        self,
        state: ChatTaskState,
        task_skip: Optional[asyncio.Event] = None,
    ) -> str:
        """发出 awaiting_step_confirm 并按用户应答返回动作。

        仅计划条目带 ``auto_confirm`` 的任务弹确认；其余直接 continue。
        取消/超时 → abort；单任务跳过（``cancel_task`` 置位的 ``task_skip``）
        → skip —— 否则对话框会挂到 600s 超时才收口（code review #15）。
        返回值：continue / skip / abort。
        """
        if not self._plan_item_auto_confirm(state.task_id):
            return "continue"
        if self._cancelled.is_set():
            return "abort"
        if task_skip is not None and task_skip.is_set():
            return "skip"
        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        self._pending_step_confirms[state.task_id] = (fut, loop)
        plan_item = self._plan_by_id.get(state.task_id) or {}
        self._emit_chat_event(
            {
                "state": "awaiting_step_confirm",
                "run_id": self.run_id,
                "task_id": state.task_id,
                "step_confirm": {
                    "goal": state.goal,
                    "stepId": state.task_id,
                    "categories": list(plan_item.get("confirm_categories") or []),
                },
            }
        )
        # 取消 / 单任务跳过 / 用户应答三方竞速 —— 任一先到即收口，避免无应答时挂死。
        cancel_wait = asyncio.ensure_future(self._cancelled.wait())
        skip_wait = (
            asyncio.ensure_future(task_skip.wait()) if task_skip is not None else None
        )
        waiters = {fut, cancel_wait}
        if skip_wait is not None:
            waiters.add(skip_wait)
        try:
            done, _pending = await asyncio.wait(
                waiters,
                timeout=STEP_CONFIRM_TIMEOUT_SECONDS,
                return_when=asyncio.FIRST_COMPLETED,
            )
        finally:
            cancel_wait.cancel()
            if skip_wait is not None:
                skip_wait.cancel()
            self._pending_step_confirms.pop(state.task_id, None)
        if fut in done and not fut.cancelled():
            return fut.result()
        if skip_wait is not None and skip_wait in done:
            return "skip"
        return "abort"  # 取消或超时

    def init_orch_run(self, session_id: str, plan_json: str, original_request: str = "") -> None:
        """由 caller (legacy_routes) 在第一次 dispatch 前调一次。失败降级。

        original_request: resume 恢复流的原始请求（前端逐字重发）。
        """
        # O3: 构造未传 session_id 时兜底赋值（调用方总是持有会话 id）。
        if session_id and not self.session_id:
            self.session_id = session_id
        try:
            from backend.data.orch_run_repo import OrchRun

            self._orch_run_repo.upsert(OrchRun(
                run_id=self.run_id,
                session_id=session_id or "",
                status="running",
                created_at=int(time.time() * 1000),
                plan_json=plan_json,
                original_request=original_request or None,
            ))
        except Exception as exc:  # noqa: BLE001 — 降级铁律
            logger.warning("orch_run 落库失败 run_id=%s err=%s", self.run_id, exc)
        # 2026-12-08：run.created 生产端 + 初始计划落修订 1（修订面板可见
        # 「原始计划」；此前首个 revision 只在 LLM 调整/验证时产生）。
        self._publish_run_lifecycle("run.created", {"session_id": session_id or ""})
        try:
            from backend.orchestration.plan_revisions import list_plan_revisions

            existing_revisions = list_plan_revisions(self.run_id)
            if plan_json and not existing_revisions:
                record_plan_revision(self.run_id, plan_json, reason="initial")
            if existing_revisions:
                # 内存修订计数与表格对齐（评审 M1）：initial 已占 revision 1，
                # 后续 run.plan.updated 的 revision 不得再从 1 重新起算。
                self._plan_revision = max(
                    self._plan_revision,
                    int(existing_revisions[-1].get("revision", 0) or 0),
                )
            elif plan_json:
                self._plan_revision = max(self._plan_revision, 1)
        except Exception as exc:  # noqa: BLE001 — 修订落库失败不阻塞派发
            logger.debug("初始计划修订落库失败 run_id=%s: %s", self.run_id, exc)

    def _mark_run_dispatched(self, dispatched_at: int) -> None:
        """首次派发落库 dispatched_at（幂等）。run 行不存在则跳过,失败降级。"""
        try:
            self._orch_run_repo.mark_dispatched(self.run_id, dispatched_at)
        except Exception as exc:  # noqa: BLE001 — 降级铁律
            logger.warning(
                "orch_run 派发标记失败 run_id=%s err=%s", self.run_id, exc
            )

    def _persist_task_state(self, state: ChatTaskState) -> None:
        """状态迁移同步写库；写失败降级（logger.warning，绝不阻塞聊天）。"""
        try:
            # RT24 (round32): 终态携带任务级用量/时长（BU17 memo 查询 +
            # started/finished 差），run 历史回看有量化数据。非终态不传。
            _terminal = state.status in _TERMINAL_STATUSES
            self._orch_task_repo.upsert_state(
                task_id=state.task_id,
                run_id=self.run_id,
                agent_id=state.agent_id,
                goal=state.goal,
                status=state.status,
                retry_count=state.retry_count,
                error=state.error,
                output_preview=self._preview(state),
                started_at=int(state.started_at * 1000) if state.started_at else None,
                finished_at=int(state.finished_at * 1000) if state.finished_at else None,
                used_tokens=self._task_tokens_used(state.task_id) if _terminal else None,
                # RT26 (round49): 重派来源持久化 —— 历史任务树"重派"徽章。
                retry_of=state.retry_of,
                duration_ms=(
                    int((state.finished_at - state.started_at) * 1000)
                    if _terminal and state.started_at and state.finished_at
                    else None
                ),
                parent_task_id=state.parent_task_id,
                depth=state.depth,
            )
            if _terminal:
                try:
                    self._task_board.release(
                        self.run_id, state.task_id, owner=self._claim_owner
                    )
                except Exception:  # noqa: BLE001 — claim 释放失败不阻断
                    logger.debug("task claim 释放失败 task_id=%s", state.task_id)
        except Exception as exc:  # noqa: BLE001 — 降级铁律
            logger.warning("orch_task 落库失败 task_id=%s err=%s", state.task_id, exc)

    def _preview(self, state: ChatTaskState) -> Optional[str]:
        """done → output 前 500 字；failed → error 前 500 字。"""
        if state.status == "done" and state.output:
            return state.output[:MAX_OUTPUT_PREVIEW_CHARS]
        if state.status == "failed" and state.error:
            return state.error[:MAX_OUTPUT_PREVIEW_CHARS]
        return None

    def _aggregate(self, states: List[ChatTaskState]) -> str:
        """聚合 markdown：成功子结果 + 失败摘要，每项截断。

        P0-1（进度可视化）：首部追加「已收到 X/N 子任务结果」摘要，
        让 conductor 看到还没齐时不要急着汇总。所有子任务完成时
        header 退化为单行声明，不展示"仍在并行运行"等干扰信息。
        P2-9/A8 fix round 1 (2026-08-14)：cancelled 从 in_flight 扣除，
        聚合头单列「已取消」—— 取消的任务不再显示为"仍在并行运行"，
        避免误导 conductor 继续等待/重复 dispatch。
        """
        total = len(states)
        done = sum(1 for s in states if s.status == "done")
        failed = sum(1 for s in states if s.status == "failed")
        cancelled = sum(1 for s in states if s.status == "cancelled")
        skipped = sum(1 for s in states if s.status == "skipped")
        in_flight = total - done - failed - cancelled - skipped

        if in_flight > 0:
            header = (
                f"## 子任务进度摘要（部分完成）\n\n"
                f"- 已收到 {done}/{total} 子任务结果"
                + (f"（{failed} 失败）" if failed else "")
                + (f"（{cancelled} 已取消）" if cancelled else "")
                + (f"（{skipped} 已跳过）" if skipped else "")
                + f",{in_flight} 个仍在并行运行。\n"
                f"- 提醒：在剩余 {in_flight} 个子任务未完成前，"
                f"本次回答只能基于当前结果。"
                f"请等待所有子任务完成后给出最终汇总。\n\n"
            )
        else:
            header = (
                f"## 子任务进度摘要（全部完成）\n\n"
                f"- 已收到 {done}/{total} 子任务结果"
                + (f"（{failed} 失败）" if failed else "")
                + (f"（{cancelled} 已取消）" if cancelled else "")
                + (f"（{skipped} 已跳过）" if skipped else "")
                + "。\n\n"
            )
        # BU3 (round11): 预算触顶提示 —— 让 conductor 知道取消原因是预算
        # 而非失败，直接基于已有结果汇总。
        # BU11 (round21): 墙钟触顶标注 —— 与预算触顶同款措辞（互斥时墙钟优先）。
        if self._budget_exceeded:
            header += (
                f"- ⚠ 已触发 run 级 token 预算上限（>{self._budget_limit} tokens），"
                "剩余任务已停止派发。请基于以上已有结果直接给出最终汇总。\n"
            )
        elif self._wall_clock_exceeded:
            header += (
                f"- ⚠ 已触发 run 级墙钟上限（{self._wall_clock_limit_min} 分钟），"
                "剩余任务已停止派发。请基于以上已有结果直接给出最终汇总。\n"
            )
        # BU8 (round19): 预算开启时头部展示消耗进度 —— conductor 判断"是否
        # 提前汇总"与用户感知均有量化依据。fail-open（查询失败跳过该行）。
        elif getattr(self.settings, "run_token_budget", 0) > 0 and self.session_id and self._first_dispatch_at:
            try:
                from backend.services.usage_tracker import UsageTracker

                used = UsageTracker().session_usage_since(
                    self.session_id, int(self._first_dispatch_at * 1000)
                )
                pct = min(100, used * 100 // self.settings.run_token_budget)
                # BU18 (round34): 剩余额度 —— conductor 判断"是否值得再派
                # 一轮"的直接输入。
                remaining = max(0, self.settings.run_token_budget - used)
                # BU21 (round38): 近 5 分钟消耗速率 —— 剩余额度在快烧/慢烧
                # 下含义不同，趋势让 conductor 提前一轮预判触顶。fail-open：
                # 速率查询失败省略该段，不影响总量行。
                try:
                    recent = UsageTracker().session_usage_since(
                        self.session_id, int((time.time() - 300) * 1000)
                    )
                    rate_note = f"，近5分钟 {recent}"
                except Exception:  # noqa: BLE001
                    rate_note = ""
                header += (
                    f"- 已消耗 {used} / 预算 {self.settings.run_token_budget} tokens"
                    f"（{pct}%），剩余 {remaining}{rate_note}。\n"
                )
            except Exception:  # noqa: BLE001 — 消耗行是增强信息，失败跳过
                logger.debug("run_token_budget usage header skipped", exc_info=True)

        # BU18 (round34): 墙钟进度行 —— 启用未触顶时给出已用/上限分钟数，
        # 与触顶标注（BU11）互斥；未启用不出现。
        if not self._wall_clock_exceeded and not self._budget_exceeded:
            limit_min = getattr(self.settings, "run_wall_clock_limit_min", 0)
            if limit_min > 0 and self._first_dispatch_at:
                elapsed_min = int((time.time() - self._first_dispatch_at) // 60)
                header += (
                    f"- 已运行 {elapsed_min} 分钟 / 上限 {limit_min} 分钟。\n"
                )

        # BU22 (round53): 最耗时子任务排行 —— conductor 快速识别瓶颈。
        # 仅统计有起止时间的终态任务，按耗时降序取前 3。
        _terminal_durations: List[Tuple[str, float]] = []
        for state in states:
            if (
                state.status in ("done", "failed")
                and state.started_at
                and state.finished_at
            ):
                dur = state.finished_at - state.started_at
                if dur > 0:
                    _terminal_durations.append((state.task_id, dur))
        if len(_terminal_durations) >= 2:
            _terminal_durations.sort(key=lambda x: x[1], reverse=True)
            top3 = _terminal_durations[:3]
            desc = "、".join(
                f"{tid}（{dur:.0f}s）" for tid, dur in top3
            )
            header += f"- 耗时排行：{desc}。\n"

        # BU23 (round57): per-agent 工作量分布 —— conductor 了解负载分布。
        _agent_counts: Dict[str, int] = {}
        for s in states:
            _agent_counts[s.agent_id] = _agent_counts.get(s.agent_id, 0) + 1
        if len(_agent_counts) > 1:
            dist = "、".join(
                f"{aid}×{cnt}"
                for aid, cnt in sorted(
                    _agent_counts.items(), key=lambda x: x[1], reverse=True
                )
            )
            header += f"- Agent 分布：{dist}。\n"

        # BU24 (round61): per-agent token 分布 —— 多 agent 时头部显示各
        # agent 消耗汇总（conductor 判断哪个 agent 烧得多）。
        _agent_tokens: Dict[str, int] = {}
        for s in states:
            if s.status in ("done", "failed"):
                _used = self._task_tokens_used(s.task_id)
                if _used:
                    _agent_tokens[s.agent_id] = (
                        _agent_tokens.get(s.agent_id, 0) + _used
                    )
        if len(_agent_tokens) > 1:
            dist = "、".join(
                f"{aid}×{tokens}"
                for aid, tokens in sorted(
                    _agent_tokens.items(), key=lambda x: x[1], reverse=True
                )
            )
            header += f"- Agent token 分布：{dist}。\n"

        # P2-L：子任务正文是上游数据（untrusted_data）—— 头部提示 +
        # 每块 trust 包裹（提示注入防线，见 subagent_settlement）。
        header = header.rstrip("\n") + f"\n- {TRUST_NOTICE}\n\n"

        blocks: List[str] = []
        for state in states:
            header_item = f"## 子任务 {state.task_id}（{state.agent_id}）"
            # BU17 (round31): 任务级消耗标注 —— RT23 归因查询 + run 内
            # memoize；仅终态块标注（running 查询会缓存滞后值）；
            # N>0 才显（preset 回放 0 / 查询失败不显）。
            # BU20 (round36): 并排追加任务级耗时（state 起止差，秒级）——
            # conductor 判断"哪个子任务拖慢整体"的直接输入。
            _terminal = state.status in _TERMINAL_STATUSES
            _used = (
                self._task_tokens_used(state.task_id) if _terminal else None
            )
            _stats: List[str] = []
            if _used:
                _stats.append(f"消耗 {_used} tokens")
            _duration_s = (
                int(state.finished_at - state.started_at)
                if _terminal and state.started_at and state.finished_at
                else None
            )
            if _duration_s is not None:
                _stats.append(f"耗时 {_duration_s} 秒")
            if _stats:
                header_item += f"（{' · '.join(_stats)}）"
            # P2-S：子代理运行中汇报（report）→ 每任务块前「运行中汇报」段；
            # 无汇报时为空串，旧聚合文本逐字不变。
            _reports = self._reports_block(state)
            _cap = self.settings.max_subagent_result_chars
            if state.status == "done" and state.output:
                if _reports:
                    # L3：汇报块与正文共享同一字符预算（不因前置而超限）。
                    _tail = max(0, _cap - len(_reports) - 1)
                    _body_text = (
                        f"{_reports}\n{state.output[:_tail]}"
                        if _tail > 0
                        else _reports[:_cap]
                    )
                else:
                    _body_text = state.output[:_cap]
                body = wrap_subagent_result(_body_text)
                block = f"{header_item}\n\n{body}"
            elif state.status == "failed":
                err = (state.error or "未知错误")[:_cap]
                if _reports:
                    _tail = max(0, _cap - len(_reports) - 1)
                    err = (
                        f"{_reports}\n{err[:_tail]}"
                        if _tail > 0
                        else _reports[:_cap]
                    )
                block = f"{header_item}\n\n[失败] {wrap_subagent_result(err)}"
            else:
                # P2-S：汇报内容来自子代理 LLM —— 任何状态分支都经 untrusted
                # 包裹（与 P2-L 边界一致，防提示注入）。
                status_line = f"[状态: {state.status}]"
                if _reports:
                    status_line = (
                        f"{wrap_subagent_result(_reports)}\n{status_line}"
                    )
                block = f"{header_item}\n\n{status_line}"
            # L2 (2026-08-23): followup 降级对 conductor 可见 —— 提示本块不含续聊上下文。
            if state.followup_degraded:
                block += _FOLLOWUP_DEGRADED_NOTE
            blocks.append(block)
        result = header + "\n\n".join(blocks)
        # F3 (2026-08-12): maxItems 放宽到 8 后单批聚合体积翻倍，整体截断兜底
        # （保留头部进度摘要 + 前部子任务），防一次性灌爆 conductor 上下文。
        if len(result) > self.settings.max_aggregate_chars:
            result = (
                result[: self.settings.max_aggregate_chars]
                + "\n\n[聚合结果超过上限，已截断；详见各子任务输出]"
            )
        return result

    def _parse_assertions(self, raw: str) -> List[Assertion]:
        """解析 reviewer 输出的 assertion 行（Wave 3 B1 委托 review.parse_assertions）。

        保留方法壳：测试经 ``patch.object(dispatcher, "_parse_assertions", ...)``
        桩依赖此属性；实现体已搬至 ``backend.orchestration.review``，行为不变。
        """
        from backend.orchestration.review import parse_assertions

        return parse_assertions(raw)

    def _verification_gate_states(
        self, batch_states: List[ChatTaskState]
    ) -> List[ChatTaskState]:
        """确定性 gate 的状态口径 —— 计划任务取 run 级终态。

        ``dispatch(states)`` 只含本批派发的任务；多批派发时早批的失败不在
        其中。gate 只看任务终态（与 reviewer 的聚合文本口径解耦）——有计划
        时用 run 级 ``_states`` 中属于计划的任务；无计划（ad-hoc）回落本批。
        """
        if not self._plan_by_id:
            return batch_states
        plan_ids = set(self._plan_by_id)
        plan_states = [
            state for task_id, state in self._states.items() if task_id in plan_ids
        ]
        return plan_states or batch_states

    async def _run_plan_verification(
        self, states: List[ChatTaskState], aggregated: str
    ) -> str:
        """P1-6（2026-12-11）：计划级验证 —— 确定性 gate 先行，未命中回退 reviewer。

        确定性 gate 只短路 FAIL（失败/取消/跳过任务、零交付）—— PASS /
        PARTIAL 永远交 reviewer 裁决，绝不"没检查就放行"。gate 命中时跳过
        LLM reviewer（省 token 且结论稳定），照常写回 lane verdict、推
        ``task_review`` 事件、落计划级验证记录。reviewer 失败降级
        （绝不影响聚合结果返回）。
        """
        from backend.orchestration.plan_verify_gate import (
            build_deterministic_block,
            deterministic_plan_verdict,
        )

        gate = deterministic_plan_verdict(self._verification_gate_states(states))
        if gate is not None:
            # gate 分支与 reviewer 分支同一不变量：验证失败绝不阻塞聚合。
            try:
                self._stamp_review_verdict(states, "fail", 0)
                self._emit_task_review(
                    f"task-review-{self.run_id}",
                    "fail",
                    0,
                    f"确定性门禁：{gate.get('reason')}",
                )
                self._record_plan_verification(gate)
                return aggregated + build_deterministic_block(gate)
            except Exception as exc:  # noqa: BLE001 — 验证记录失败降级
                logger.warning("确定性验证记录失败，跳过: %s", exc)
                return aggregated
        try:
            # Round 4 (2026-09-19): 验收检查结果注入 reviewer 输入
            # （advisory → 经 NEGATIVE_EVIDENCE 规则联动 verdict）。
            acceptance_block = build_acceptance_block(states)
            template_block = build_template_acceptance_block(states)
            if template_block:
                acceptance_block = (
                    f"{acceptance_block}\n\n{template_block}"
                    if acceptance_block
                    else template_block
                )
            review = await self._run_review(
                aggregated,
                acceptance_block=acceptance_block,
                policy_root=self.workspace_root,
            )
            # A4：verdict 写回各子 lane + review lane 自身 metadata，
            # 交付抽屉经 listLanes 直接展示（review.submitted 事件只
            # 落在 review lane 下，子 lane 另无 run 关联可查）。
            self._stamp_review_verdict(
                states,
                review["verdict"],
                review["assertion_count"],
            )
            # C5（2026-12-05）：计划级验证记录（PASS/PARTIAL/FAIL +
            # evidence）写回 plan_json 与 plan_updated。
            from backend.orchestration.review import build_plan_verification

            self._record_plan_verification(build_plan_verification(review))
            return aggregated + review["block"]
        except Exception as exc:  # noqa: BLE001 — 复核失败降级
            logger.warning("编排复核失败，跳过验证: %s", exc)
            return aggregated

    async def _run_review(
        self, aggregated: str, acceptance_block: str = "", policy_root: Optional[str] = None
    ) -> dict:
        """P0-2 验证环 —— 委托 review.run_review（Wave 3 B1 提取，行为不变）。

        Round 4 (2026-09-19): ``acceptance_block`` 非空时注入 reviewer 目标
        （验收检查结果 + NEGATIVE_EVIDENCE 裁决指令）。
        """
        from backend.orchestration.review import run_review

        return await run_review(
            acceptance_block=acceptance_block,
            run_id=self.run_id,
            aggregated=aggregated,
            task_registry=self.task_registry,
            lane_registry=self.lane_registry,
            event_recorder=self.event_recorder,
            llm_config=self.llm_config,
            max_chars=MAX_SUBAGENT_RESULT_CHARS,
            emit_review=self._emit_task_review,
            # P1-6：reviewer 只读工具的工作区根（编排 workspace 绑定）。
            policy_root=policy_root,
        )

    def _stamp_review_verdict(
        self, states: List[ChatTaskState], verdict: str, assertion_count: int
    ) -> None:
        """A4：复核结论写回 lane metadata（best-effort，逐 lane 隔离失败）。

        子 lane（``lane-<task_id>``）与 review lane 自身都写；lane 缺失
        或更新失败只记 debug，不影响聚合返回（调用方 try 已兜底）。
        """
        lane_ids = [self._lane_id_for(s.task_id) for s in states]
        lane_ids.append(f"lane-review-{self.run_id}")
        for lane_id in lane_ids:
            try:
                lane = self.lane_registry.get_lane(lane_id)
                if lane is None:
                    continue
                meta = dict(lane.metadata or {})
                meta["review_verdict"] = verdict
                meta["review_assertion_count"] = assertion_count
                lane.metadata = meta
                if not self.lane_registry.update_lane(lane):
                    logger.debug("verdict 写回失败 lane=%s", lane_id)
            except Exception as exc:  # noqa: BLE001 — 逐 lane 隔离
                logger.debug("verdict 写回异常 lane=%s: %s", lane_id, exc)

    def _emit_task_review(
        self,
        task_id: str,
        verdict: str,
        assertion_count: int,
        summary: str,
    ) -> None:
        """推 task_review NDJSON 事件；队列满/关闭静默降级（spec §8）。"""
        event: Dict[str, Any] = {
            "state": "task_review",
            "run_id": self.run_id,
            "task_id": task_id,
            "reviewer_id": "reviewer",
            "verdict": verdict,
            "assertion_count": assertion_count,
            "summary": summary,
        }
        try:
            self.entry_queue.put_nowait(event)
        except Exception:  # noqa: BLE001 — 降级铁律
            logger.debug("task_review 推送失败（队列满/关闭），忽略")


def find_dispatcher_for_approval(request_id: str) -> Optional[ChatDispatcher]:
    """在活动 dispatcher 注册表中定位持有该审批请求的 run（未命中 → None）。

    live-events P1: ``/permissions/{request_id}/answer`` 路由在 gate.answer
    成功后经此定位 dispatcher 并回填 ``task.approval_resolved`` 事件。
    """
    for dispatcher in _ACTIVE_DISPATCHERS.values():
        if request_id in dispatcher._pending_approvals:
            return dispatcher
    return None
