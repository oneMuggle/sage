"""
SageAgent - 核心对话引擎
基于 ReAct 模式的 Agent 实现
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import enum
import functools
import hashlib
import inspect
import json
import logging
import os
import time
import uuid
from collections import deque
from threading import Lock
from typing import TYPE_CHECKING, Any, AsyncIterator, Callable, Dict, List, Optional, Tuple

from backend.application.services.harness_recorder import HarnessProbe
from backend.chat.cache_clock import CacheClock
from backend.chat.empty_response_guard import (
    EMPTY_RESPONSE_FALLBACK_TEXT,
    EMPTY_RESPONSE_SYSTEM_PROMPT,
    empty_response_max_retries,
)
from backend.chat.overflow_recovery import (
    contains_media,
    request_digest,
    strip_media_for_retry,
)
from backend.chat.spill import SpillStore
from backend.chat.token_estimator import estimate_messages_tokens
from backend.chat.token_meter import UsageAnchor
from backend.chat.tool_result_cap import (
    DEFAULT_TOOL_RESULT_CAP_CHARS,
    ENV_TOOL_RESULT_CAP_CHARS,
    cap_tool_result_for_context,
    resolve_tool_result_run_budget_chars,
)
from backend.core.errors import LLMError, LLMErrorType
from backend.core.exceptions import AgentError, ToolCallError
from backend.core.legacy.agent_state import AgentEvent, AgentState, ToolCallRequest, ToolCallResult
from backend.core.legacy.context_first_aid import (
    BUFFER_TOKENS,
    first_aid_compact,
    first_aid_keep_recent,
    run_ctx_budget_tokens,
)
from backend.core.legacy.iteration_budget import (
    BudgetConfig,
    BudgetLevel,
    audit_window,
    build_budget_info,
    build_step_record,
    estimate_initial_budget,
)
from backend.core.legacy.iteration_ceiling import (
    FINAL_STEP_NOTICE,
    build_ceiling_question,
    parse_ceiling_answer,
    plan_ceiling,
)
from backend.core.legacy.llm_client import (
    FailoverEvent,
    LLMClient,
    LLMConfig,
    LLMResponse,
    RetryAttemptStartedEvent,
    RetryEvent,
)
from backend.core.legacy.runaway_guard import RunawayGuard
from backend.data.database import get_database
from backend.data.session_repo import Message as DbMessage, MessageRepository, SessionRepository
from backend.domain.scheduler import SchedulerServicePort
from backend.domain.tool_names import is_plugin_tool_name, tool_name_in_allowlist
from backend.domain.tool_policy import DEFAULT_MAX_TOOL_CALLS_PER_RUN, ToolPolicy

# ===== M6 HOOKS BEGIN: user-defined hooks around tool execution =====
from backend.hooks.config import HookConfig, load_hooks
from backend.hooks.runner import build_payload, run_event_hooks, validate_modified_args

# ===== M6 HOOKS END =====
from backend.memory import ConsolidationPipeline
from backend.orchestration.complexity_classifier import estimate_budget_level
from backend.services.permission_gate import (
    DEFAULT_APPROVAL_TIMEOUT_S,
    ApprovalAnswer,
    ApprovalRequest,
    get_permission_gate,
)
from backend.services.question_gate import (
    DEFAULT_QUESTION_TIMEOUT_S,
    LateAnswerHandler,
    QuestionAnswer,
    QuestionRequest,
    get_question_gate,
)
from backend.services.todo_service import get_todo_service
from backend.services.worklog_service import get_worklog_service
from backend.tools import ToolRegistry, register_all_tools
from backend.tools.ask_user_tool import (
    ASK_USER_QUESTION_TOOL_NAME,
    format_late_answer_message,
    resolve_timed_timeout,
    validate_ask_user_args,
)
from backend.tools.base import ToolResult, normalize_tool_display, normalize_tool_error
from backend.tools.executor import TIMEOUT_EXCEPTIONS, tool_timeout_message

if TYPE_CHECKING:  # 仅类型标注用，避免 core → ports 的运行期导入边
    from backend.ports.llm import ModelCapabilities

#: M2b 审查加固: 连续未应答提问上限。超时软结果使循环继续, 若无此限,
#: 被操纵/犯错的 LLM 可循环提问持续骚扰用户。超限后直接返回错误结果。
#: 注意：实际值由 OrchSettings 动态配置驱动，此常量仅作为 fail-safe 默认。
MAX_CONSECUTIVE_UNANSWERED_QUESTIONS = 3


def _load_max_consecutive_unanswered() -> int:
    """从 OrchSettings 加载连续未应答提问上限。

    Fail-safe：读取失败回落硬编码常量 MAX_CONSECUTIVE_UNANSWERED_QUESTIONS。
    """
    try:
        from backend.orchestration.orch_settings import load_orch_settings

        orch = load_orch_settings()
        return orch.max_consecutive_unanswered_questions
    except Exception:  # noqa: BLE001 — 读配置失败回落硬编码默认
        logger.debug("max_consecutive_unanswered_questions 读取失败，回落默认值", exc_info=True)
        return MAX_CONSECUTIVE_UNANSWERED_QUESTIONS

#: ``run_loop`` 的迭代兜底值——仅在既没显式传 ``max_iterations``、
#: profile 也没有该键时生效（profile 加载失败等降级路径）。
#: 与 ``agents/profiles.py`` 的 dataclass 默认、``data/database.py``
#: 的 DB 列默认保持一致，避免降级路径静默砍半预算。
DEFAULT_MAX_ITERATIONS = 10

#: ``OrchSettings.max_iterations`` 的默认值（backend/orchestration/orch_settings.py）。
#: run_loop 用它区分"用户未配置"（→ 启用动态预算）与"用户显式设置"
#: （→ 作为硬上限，不自动延长）。0 仍保留"按各 agent profile 分别设置"语义。
DEFAULT_ORCH_MAX_ITERATIONS = 25

#: RT2 (round7): 上下文溢出急救压缩的最大重试次数。按 P1-B 阶梯逐档收紧保留区
#: （6 → 2 → 1 条）；仍溢出再进入溢出恢复（激进剪枝 + shadow）。
_MAX_FIRST_AID_ATTEMPTS = 3

#: P2-A: 溢出急救第 0 档 —— 每轮最多剥离媒体块一次（保留全部文本）。
_MAX_MEDIA_STRIP_ATTEMPTS = 1

#: v2: 溢出恢复（第三级）的最大尝试次数。first_aid 两轮都压不下时，
#: 改走 ``overflow_recovery`` —— 工具结果激进剪枝 + shadow 最旧消息。
#: 对标 deepseek-harness compaction-basic 的 overflow recovery。
_MAX_OVERFLOW_RECOVERY_ATTEMPTS = 1

#: 预防性压缩的熔断阈值：连续这么多次迭代压不下来（压完仍超预算）就停止
#: 继续尝试，把 token 花在真正的 LLM 调用上而不是反复改写历史。
#: 对标 ZCode ``compact/policy.ts`` 的 MAX_CONSECUTIVE_AUTOCOMPACT_FAILURES。
_MAX_CONSECUTIVE_COMPACT_FAILURES = 3

#: rapid-refill 判据：压缩后剩余量仍高于压缩前的这个比例，说明省下的空间
#: 立刻被新内容填回去了（典型是超长单条工具结果，或估算口径失真）。
#: 命中时记 warning 并计入熔断计数。
_RAPID_REFILL_RATIO = 0.9

#: P1-9: 只有本地估算且软超限（≤ 预算 × 此比例）时，先发一轮真实请求等
#: provider 实报再决定是否压缩 —— 估算误差不应触发无谓的机械压缩（会破坏
#: prompt cache）。硬超限（> 此比例）仍立即压缩，避免超大请求直接撞 provider。
_DEFER_SOFT_OVERAGE_RATIO = 1.25

#: P1-8-lite: 最终准入的触发门槛（相对预算）。只超 5% 以内不触发 ——
#: 估算本身有误差，为 1-2% 的超限一次性删掉大量历史得不偿失；此时仍按
#: 既有语义计入熔断失败，由熔断与 overflow recovery 兜底。
_FINAL_ADMISSION_TRIGGER_RATIO = 1.05

#: P0: 单次请求图片 JSON 载荷总预算（base64 后字节）。超限时按"最新恒留"
#: 丢弃更早的图片，防止个别网关对超大请求体直接 413。
_MAX_REQUEST_IMAGE_BYTES = 10 * 1024 * 1024


def _final_admission_enabled() -> bool:
    """P1-8-lite: 最终准入开关（默认开）。

    ``SAGE_COMPACT_FINAL_ADMISSION=0`` 可关闭 —— 用于需要严格"保结构"
    迭代边界（不删消息）的排障场景。
    """
    raw = os.environ.get("SAGE_COMPACT_FINAL_ADMISSION", "1").strip().lower()
    return raw not in ("0", "false", "off", "no")


def _select_images_within_budget(
    images: List[str], max_bytes: int
) -> Tuple[List[str], int]:
    """按"最新恒留"裁剪图片列表，返回 ``(kept, dropped_count)``。

    从最新一张向前累计编码后字节数；超预算时丢弃更早的图片。最新一张
    即使单独超预算也保留（请求里至少要有用户这次发的图）。
    """
    kept: List[str] = []
    total = 0
    for image in reversed(images):
        size = len(str(image).encode("utf-8"))
        if kept and total + size > max_bytes:
            break
        kept.append(image)
        total += size
    kept.reverse()
    return kept, len(images) - len(kept)

#: DSH 对标 R3 (B2): 单个并发池组的工具数上限（有界滚动池）。超过即
#: 开新池组——避免一次超大 READ 批把 executor 线程池占满（默认池仅
#: min(32, cpu+4) 个 worker）。
_PARALLEL_POOL_SIZE = 8

#: M2: 同一条 assistant 消息里并发执行的 agent 子代理上限。
_AGENT_CONCURRENT_LIMIT = 4

from backend.tools.bash_validation import validate_bash
from backend.tools.context import current_tool_context
from backend.tools.permission_snapshot import (
    build_enforcer_from_snapshot,
    snapshot_from_enforcer,
)
from backend.tools.permissions import (
    DEFAULT_PERMISSION_MODE,
    PermissionDecision,
    PermissionEnforcer,
    ToolCapability,
    classify_tool,
    enter_approved_paths,
    exit_approved_paths,
    load_enforcer_from_settings,
    make_office_path_boundary,
)
from backend.utils import py_compat

logger = logging.getLogger(__name__)


def _json_default(value: Any) -> Any:
    """JSON 序列化兜底：dataclass → dict、Enum → value（2026-11-15）。

    工具返回值里常见 `MediaRef` 等 dataclass；原先按 `str` 兜底会把它们
    变成 Python repr 字符串，前端拿不到 `id/mime_type`，图片工具无法内联渲染。
    """
    if isinstance(value, enum.Enum):
        return value.value
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return dataclasses.asdict(value)
    return str(value)

#: 单张图片 OCR 文本注入上限（防止编辑结果/异常长文本挤爆上下文）
_OCR_TEXT_MAX_CHARS_PER_IMAGE = 20_000
#: 多图 OCR 文本总注入上限
_OCR_TEXT_MAX_TOTAL_CHARS = 60_000
_OCR_TEXT_TRUNCATION_MARKER = "\n…[OCR 文本已截断]"

#: 临时视觉反馈消息的固定前缀 —— 每轮迭代据此清理，绝不落持久化历史。
TOOL_IMAGE_FEEDBACK_MARKER = "【SAGE_TOOL_IMAGE_FEEDBACK】"
_TOOL_IMAGE_FEEDBACK_VISION_TEXT = (
    "以下是浏览器当前页面截图，请结合画面判断（此消息为临时视觉输入）："
)
_TOOL_IMAGE_FEEDBACK_OCR_HEADER = "以下是从浏览器截图 OCR 出的文字："
_TOOL_IMAGE_FEEDBACK_UNAVAILABLE = (
    "当前页面无法进行视觉识别；请使用 browser_snapshot(mode=text/full) 或让用户接管。"
)
_TOOL_IMAGE_FEEDBACK_OCR_MAX_CHARS = 8_000


def _tool_image_payload_from_content(content: Any) -> Optional[Dict[str, str]]:
    """从工具结果 JSON 中提取截图附件（仅 ``return_image=true`` 会带）。"""
    if not isinstance(content, str) or "attach_image_to_next_turn" not in content:
        return None
    try:
        data = json.loads(content)
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("attach_image_to_next_turn") is not True:
        return None
    data_url = data.get("image_data_url")
    if not isinstance(data_url, str) or not data_url.startswith("data:image/"):
        return None
    path = data.get("path")
    return {
        "image_data_url": data_url,
        "path": path if isinstance(path, str) else "",
    }


def _tool_signature(tc: Any) -> str:
    """B2 复读守卫: 规范化工具调用签名为 "工具名:排序参数JSON"。

    参数解析失败时退化为原始字符串 —— 签名只用于重复检测，永不抛异常。
    """
    raw = tc.arguments if isinstance(tc.arguments, str) else "{}"
    try:
        canonical = json.dumps(
            json.loads(raw), sort_keys=True, ensure_ascii=False
        )
    except (json.JSONDecodeError, TypeError, ValueError):
        canonical = str(raw)
    return f"{tc.name}:{canonical}"


class QueryCache:
    """
    简单内存缓存
    最近查询结果缓存，TTL=5分钟
    """

    def __init__(self, ttl: int = 300, max_size: int = 100):
        """
        初始化缓存

        Args:
            ttl: 缓存生存时间（秒），默认5分钟
            max_size: 缓存最大条目数
        """
        self.ttl = ttl
        self.max_size = max_size
        self._cache: deque = deque(maxlen=max_size)
        self._lock = Lock()

    def _generate_key(self, session_id: str, message: str) -> str:
        """
        生成缓存键

        Args:
            session_id: 会话ID
            message: 消息内容

        Returns:
            缓存键的哈希值
        """
        key_str = f"{session_id}:{message}"
        return hashlib.md5(key_str.encode()).hexdigest()

    def get(self, session_id: str, message: str) -> Dict[str, Any] | None:
        """
        获取缓存结果

        Args:
            session_id: 会话ID
            message: 消息内容

        Returns:
            缓存结果，如果不存在或已过期返回None
        """
        key = self._generate_key(session_id, message)

        with self._lock:
            for item in self._cache:
                if item["key"] == key:
                    # 检查是否过期
                    if time.time() - item["timestamp"] < self.ttl:
                        logger.debug(f"缓存命中: {key[:8]}...")
                        return item["result"]
                    else:
                        # 已过期，移除
                        self._cache.remove(item)
                        break
        return None

    def set(self, session_id: str, message: str, result: Dict[str, Any]) -> None:
        """
        设置缓存

        Args:
            session_id: 会话ID
            message: 消息内容
            result: 结果数据
        """
        key = self._generate_key(session_id, message)

        with self._lock:
            # 移除已存在的相同键
            self._cache = deque(
                (item for item in self._cache if item["key"] != key), maxlen=self.max_size
            )

            # 添加新条目
            self._cache.append(
                {
                    "key": key,
                    "session_id": session_id,
                    "message": message,
                    "result": result,
                    "timestamp": time.time(),
                }
            )

    def clear(self) -> None:
        """清空缓存"""
        with self._lock:
            self._cache.clear()

    def cleanup(self) -> int:
        """
        清理过期缓存

        Returns:
            清理的条目数
        """
        now = time.time()
        removed = 0

        with self._lock:
            original_len = len(self._cache)
            self._cache = deque(
                (item for item in self._cache if now - item["timestamp"] < self.ttl),
                maxlen=self.max_size,
            )
            removed = original_len - len(self._cache)

        if removed > 0:
            logger.debug(f"清理了 {removed} 个过期缓存条目")

        return removed


def _streaming_enabled_from_settings() -> bool:
    """读 ``app_settings.streaming``（设置页「流式输出」）。缺省 / 读失败 → True。

    2026-10-28 修复：此前该字段只被持久化与展示，没有任何代码消费，
    用户关闭「流式输出」后上游仍收到 ``stream: true``。读取失败必须回退
    为开启，避免配置库异常把整条聊天链路降级成非流式。
    """
    try:
        from backend.data.settings_repo import SettingsRepository

        raw = SettingsRepository().get_json("app_settings") or {}
        if isinstance(raw, dict):
            value = raw.get("streaming")
            if isinstance(value, bool):
                return value
    except (ImportError, OSError, ValueError, TypeError):
        pass
    return True


def _retry_info_from_event(ev: RetryEvent) -> Dict[str, Any]:
    """把 RetryEvent 转成前端 retry_info 字典。

    流式与非流式两条路径共用，避免字段漂移（2026-11-02 曾因重复构造
    导致非流式回退路径漏掉预算字段）。
    """
    return {
        "attempt": ev.attempt,
        "max_attempts": ev.max_attempts,
        "error_type": ev.error_type,
        "error_message": ev.error_message,
        "delay": ev.delay,
        "phase": "backoff",
        "elapsed_s": ev.elapsed_s,
        "attempt_timeout_s": ev.attempt_timeout_s,
        "budget_total_s": ev.budget_total_s,
        "budget_remaining_s": ev.budget_remaining_s,
    }


def _retry_started_info_from_event(
    ev: RetryAttemptStartedEvent, last_info: Optional[Dict[str, Any]]
) -> Dict[str, Any]:
    """把"重试请求已发出"事件转成 retry_info 字典。

    错误类型/消息沿用上一次 RetryEvent（请求在途期间保留失败原因），
    phase 置为 in_flight，让前端从倒计时切换到"已等待 Ns"。
    """
    merged = dict(last_info or {})
    merged.update(
        {
            "attempt": ev.attempt,
            "phase": "in_flight",
            "delay": 0.0,
            "elapsed_s": ev.elapsed_s,
            "attempt_timeout_s": ev.attempt_timeout_s,
            "budget_remaining_s": ev.budget_remaining_s,
        }
    )
    return merged


def _failover_retry_info(event: Any) -> Dict[str, Any]:
    """2026-11-26: FailoverEvent → 前端 retry_info 载荷。

    复用 ``state=retry`` 通道（kind=failover），前端 RetryBanner 据 kind
    渲染"已自动切换到端点 X"，不显示倒计时/尝试点。
    """
    return {
        "kind": "failover",
        "attempt": 0,
        "max_attempts": 0,
        "error_type": getattr(event, "reason", "unknown"),
        "error_message": "",
        "delay": 0,
        "from_endpoint": getattr(event, "from_endpoint", None),
        "to_endpoint": getattr(event, "to_endpoint", None),
        "from_endpoint_name": getattr(event, "from_endpoint_name", None),
        "to_endpoint_name": getattr(event, "to_endpoint_name", None),
        "hop_index": getattr(event, "hop_index", 0),
        "total_hops": getattr(event, "total_hops", 0),
    }


def _retry_events_to_agent_events(
    retry_events: List[RetryEvent], iteration: int, agent_id: str
) -> List[AgentEvent]:
    """把 LLMClient 的 RetryEvent 转成 AgentEvent(RETRY) 列表。"""
    return [
        AgentEvent(
            state=AgentState.RETRY,
            iteration=iteration,
            retry_info=_retry_info_from_event(ev),
            agent_id=agent_id,
        )
        for ev in retry_events
    ]


def _truncate_ocr_text(text: str, limit: int) -> str:
    """截断注入 LLM 的 OCR 文本，避免异常长文本挤爆上下文。"""
    if len(text) <= limit:
        return text
    return text[:limit] + _OCR_TEXT_TRUNCATION_MARKER


#: M4（sage-guide）：specialist 权限模式的秩 —— 数值越大越宽松。
#: 用于 ``_apply_specialist_cap`` 做"只降不升"的 min 比较。
_SPECIALIST_MODE_RANK = {
    "read_only": 0,
    "prompt": 1,
    "workspace_write": 2,
    "full_access": 3,
}


def _apply_specialist_cap(
    profile: Optional[Dict[str, Any]], base: PermissionEnforcer
) -> PermissionEnforcer:
    """specialist 角色的权限上限：profile 声明的 mode 只降不升。

    - profile 为 None / 非 specialist / permission_mode 不合法 → 原样返回
    - 全局 full_access + 专家 workspace_write → 实际 workspace_write
    - 全局 read_only + 专家 full_access → 维持 read_only（已经更严）

    作用于 base enforcer 实例，**不写回 settings**（``force_mode`` 只是实例覆盖）。
    """
    if not isinstance(profile, dict):
        return base
    if profile.get("role") != "specialist":
        return base
    profile_mode = profile.get("permission_mode")
    if profile_mode not in _SPECIALIST_MODE_RANK:
        return base
    current_mode = getattr(base, "mode", None)
    if current_mode is None:
        return base
    current_value = getattr(current_mode, "value", current_mode)
    current_rank = _SPECIALIST_MODE_RANK.get(str(current_value), 0)
    profile_rank = _SPECIALIST_MODE_RANK[str(profile_mode)]
    if profile_rank < current_rank:
        from backend.tools.permissions import PermissionMode

        base.force_mode(PermissionMode(profile_mode))
        logger.info(
            "specialist 权限上限生效 agent=%s global=%s cap=%s",
            profile.get("id"),
            current_value,
            profile_mode,
        )
    return base


class SageAgent:
    """
    Sage 对话引擎

    负责:
    - 管理对话循环
    - 调用 LLM
    - 调用工具
    - 维护上下文
    """

    #: 能力查询 seam：``(model_id) -> Optional[ModelCapabilities]``。
    #: 委托给 provider 层实现（见
    #: ``backend/adapters/out/llm/provider_registry.get_model_capabilities``）
    #: ——core 不直接 import adapters，保持依赖方向向内。
    #: 默认 None = **能力未知**，此时按「可能支持 vision」乐观处理，
    #: 保持既有用户直接注入图片的行为不变。接线由请求路径负责。
    capability_resolver: Optional[Callable[[str], Optional[ModelCapabilities]]] = None

    def __init__(
        self,
        llm_config: Optional[Dict[str, Any]] = None,
        agent_id: Optional[str] = None,
        bare: bool = False,
        policy: Optional[ToolPolicy] = None,
        scheduler_service_getter: Optional[Callable[[], Optional[SchedulerServicePort]]] = None,
        pause_state: Optional[Any] = None,
    ):
        """初始化 SageAgent。

        Args:
            llm_config: 可选的 LLM 配置；缺省时 llm_client 为 None。
            agent_id: 可选的 agent profile id。
            bare: 轻量构造模式（AgentTool 子代理专用）。跳过记忆栈与
                ``register_all_tools``（后者会冷启动 MCP list_tools）——
                这些对只跑 ``run_loop`` 的子代理毫无用处，默认注册表还会
                被 AgentTool 立刻丢弃。bare 实例仅支持 ``run_loop``；
                ``chat()`` 需要完整构造（memory_manager/consolidation 在
                bare 模式下为 None）。现有调用方默认 bare=False，行为不变。
            policy: M2 工具策略；非 bare 构造时透传给
                ``register_all_tools``（P0-3 scratch 隔离注入点）。
                ``None`` 时 register_all_tools 使用默认策略，行为不变。
            pause_state: M2.5 暂停控制器（``backend.orchestration.pause_state
                .PauseState``）。非 None 时 run_loop 在每轮迭代边界调用
                ``wait_if_paused()``；暂停期间不发起 LLM 调用、不执行工具。
                类型用 Any 避免 core → orchestration 的静态耦合（与既有
                complexity_classifier 惰性导入同因）。
        """
        self.session_repo = SessionRepository()
        self.message_repo = MessageRepository()
        self._interrupted = False
        self._pause_state = pause_state
        # L12-lite (批次 C-3): 中断事件 —— run_loop 起点创建, interrupt()
        # 置位; 工具执行以 task 竞争该事件, 中断先到即取消当前工具。
        self._interrupt_event: Optional[asyncio.Event] = None
        self._current_session_id: Optional[str] = None
        # RT5 (round7): 单 agent steering —— 运行中注入的用户补充消息。
        # run_loop 每轮迭代顶部排空（迭代边界语义，与中断检查同位）。
        # 2026-11-07: 元素改为 {"id", "text"} 以支持撤回与消费回执；
        # _accepts_steer 覆盖"流已注册但 run_loop 尚未启动"的分类窗口，
        # 窗口内注入缓存进队列而不是拒绝（原 _run_loop_active 判据会在此
        # 窗口返回 409，导致前端静默降级为排队）。
        self._pending_user_messages: deque = deque()
        # M2: 后台子代理完成通知 —— 与 steering 同一边界机制，不推
        # STEER_CONSUMED（不是用户插话）。P1-1（2026-12-09）：元素为
        # (text, delivery_id|None) —— drain 时把 delivery_id 交给 ack 回调，
        # 由交付账本标记 delivered（真正进入上下文才算送达）。
        self._pending_system_notes: deque = deque()
        self._delivery_ack: Optional[Callable[[List[str]], None]] = None
        self._accepts_steer = False
        self._run_loop_active = False
        # L7: 每-run 工具调用数守卫的配置来源（register_all_tools 透传同一
        # policy;此处自留一份供 run_loop 读 max_tool_calls_per_run）。
        self.tool_policy = policy or ToolPolicy()
        # M3: 压缩守卫（rapid refill 防护）—— 记录本轮 run 内压缩节奏，
        # 用于识别"压缩→生成→再压缩"的快速回填循环。
        from backend.chat.compaction_guard import CompactionGuard

        self._compact_guard = CompactionGuard()
        #: P2-B: 证据化缓存时钟（proven/cold/assumed），驱动 cache_warm 门控。
        self._cache_clock = CacheClock()

        # 加载 agent profile (阶段 1: Profile → 运行时)
        # 从 SQLite 读最新版本, 用户刚 PATCH 的 enabled/system_prompt 立即生效
        # agent_id 不存在 / 已禁用 → self.profile = None → 保持默认行为(向后兼容)
        self.profile: Optional[Dict[str, Any]] = None
        self.agent_id: Optional[str] = None
        if agent_id:
            from backend.agents.profiles import get_enabled_agent

            loaded = get_enabled_agent(agent_id)
            if loaded is not None:
                self.profile = loaded
                self.agent_id = agent_id
                logger.info(f"Agent profile loaded: id={agent_id}, role={loaded.get('role')}")
            else:
                logger.warning(
                    f"Agent profile not available for id={agent_id} "
                    "(disabled or missing), falling back to default"
                )

        # 初始化查询缓存 (TTL=5分钟)
        # 2026-09: 聊天回复缓存默认关闭。相同 (session, message) 重发通常意味着
        # 用户想要一个新答案(或刚切换模型/配置)，返回陈旧缓存反直觉；且缓存
        # 命中路径会跳过用户消息落库。设 SAGE_CHAT_CACHE=1 显式开启。
        self._cache_enabled = os.getenv("SAGE_CHAT_CACHE", "").strip().lower() in (
            "1",
            "true",
            "yes",
            "on",
        )
        self._cache = QueryCache(ttl=300, max_size=100)
        if self._cache_enabled:
            logger.info("查询缓存已启用 (SAGE_CHAT_CACHE=1)，TTL=300秒，最大条目=100")
        else:
            logger.info("查询缓存默认关闭 (设 SAGE_CHAT_CACHE=1 开启)")

        if bare:
            # 轻量构造：run_loop 不触碰记忆栈，默认工具注册表也会被
            # AgentTool 整体替换为只读白名单 —— 两者都跳过。
            self.memory_manager = None
            self.tool_registry = ToolRegistry()
        else:
            # G4：复用全局 MemoryManager 单例（与 hex 路径共享），使 WorkingMemory
            # 跨请求持久化、跨路径可见。set_allowed_tiers() 改为 contextvar 化，
            # 专家读权限收窄仅作用于当前 agent 的请求上下文，不泄漏到其他请求。
            from backend.memory.registry import get_memory_manager

            self.memory_manager = get_memory_manager()
            # M0 (2026-11-03): 专家记忆读权限 —— 把 profile.memory_access
            # 下发到记忆层闸门（read-layer filtering）。
            # 空列表 = "未声明"（历史 agent 与 API 创建的 agent 默认都是
            # []），此时**不设限**，保持既有行为；非空列表才按层过滤。
            # profile is None（默认助手）→ 无闸门，"切回主助手无残留"。
            _memory_access = (self.profile or {}).get("memory_access")
            if isinstance(_memory_access, list) and _memory_access:
                self.memory_manager.set_allowed_tiers(_memory_access)
                logger.info(
                    "记忆读权限已收窄: agent=%s tiers=%s",
                    self.agent_id,
                    ",".join(str(t) for t in _memory_access),
                )

            # 初始化工具注册表
            self.tool_registry = ToolRegistry()
            register_all_tools(
                self.tool_registry,
                policy=policy,
                scheduler_service_getter=scheduler_service_getter,
                todo_service_getter=get_todo_service,
                worklog_service_getter=get_worklog_service,
            )
            # 2026-12-25 M10: 延迟工具组 —— 非主助手专家（writer/ppt-maker 等）的
            # profile 白名单引用了被延迟的重型工具（office_* / design_* 等）时
            # 立即激活对应组，专家会话工具面完整。主助手（primary）的白名单是全量
            # 厨房清单、不代表「本轮需要」—— primary 的延迟组走 chat 装配层的
            # 信号（技能/@office/关键词/会话持久化）与 load_tool_group 显式加载。
            _profile_tools = (
                (self.profile or {}).get("tools")
                if isinstance(self.profile, dict)
                else None
            )
            if _profile_tools and self.agent_id != "primary":
                try:
                    from backend.tools.tool_groups import (
                        activate_groups_for_tool_names,
                    )

                    activate_groups_for_tool_names(self.tool_registry, _profile_tools)
                except Exception as group_err:  # noqa: BLE001 — 激活动作 fail-open
                    logger.debug("延迟工具组激活失败（按未激活处理）: %s", group_err)
            # 注入记忆管理器：register_all_tools 创建的 MemorySearchTool /
            # MemorySaveTool 默认 self.memory=None，runtime 调用会返回
            # "未初始化"。G4 后 self.memory_manager 是全局单例，但工具仍需
            # 显式注入以保证 agent 内记忆栈是工具可见的唯一来源。注入逻辑
            # 统一在 ``inject_memory_manager``，仅使用 ``ToolRegistry`` 公开
            # API（list_names + get），不触碰私有字典。
            from backend.tools.memory_tool import inject_memory_manager

            inject_memory_manager(self.tool_registry, self.memory_manager)
            # 注入专家技能作用域（M1，spec §5.1/§5.2）：profile 声明 skills
            # 非空时按模式 fail-closed；同时注入 agent_id，使专家自己的
            # 私有技能（specialist__<id>__*）在会话内可见可执行。
            _skill_patterns = (
                (self.profile or {}).get("skills")
                if isinstance(self.profile, dict)
                else None
            )
            if _skill_patterns or self.agent_id:
                from backend.tools.skill_tool import inject_skill_scope

                _injected = inject_skill_scope(
                    self.tool_registry,
                    _skill_patterns or [],
                    agent_id=self.agent_id,
                )
                if _injected:
                    logger.info(
                        "专家技能作用域已注入: agent_id=%s patterns=%s tools=%s",
                        self.agent_id,
                        _skill_patterns,
                        _injected,
                    )
            # TEC M3.1: 续跑派发禁用工具 —— 从注册表摘除，LLM 不可见也调不到。
            # denylist 空集时直接返回 []（无副作用，向后兼容）。
            _denied = self.tool_registry.apply_denylist(
                self.tool_policy.denied_tools
            )
            if _denied:
                logger.info(
                    "TEC M3.1 禁用工具已生效: 移除 %d 个 (%s)",
                    len(_denied),
                    ", ".join(_denied),
                )
            logger.info(f"工具注册表初始化完成，已注册 {len(self.tool_registry.list())} 个工具")

        # M1 工具安全加固: 权限执行器注入点。
        # - permission_enforcer: None 时 run_loop 从 settings 现读现建;
        #   测试 / 特殊场景可直接赋值覆盖。
        # - approval_timeout: 审批等待秒数; None → gate 默认 300s。
        self.permission_enforcer: Optional[PermissionEnforcer] = None
        self.approval_timeout: Optional[float] = None
        # P2-U（2026-12-16）：权限快照 / 审批租约。
        # - injected_permission_snapshot：子代理注入的生效快照（仅收紧交集）；
        # - _permission_snapshot：本 run 钉死的权限快照（run 起点捕获，整轮复用）；
        # - approval_lease：子代理审批通知租约（ApprovalNotifyLease | None）。
        self.injected_permission_snapshot: Optional[Any] = None
        self._permission_snapshot: Optional[Any] = None
        self.approval_lease: Optional[Any] = None
        # M2 part B: 提问等待秒数; None → gate 默认 300s（测试可缩短）。
        self.question_timeout: Optional[float] = None

        # 初始化 LLM 客户端
        if llm_config:
            self.llm_config = LLMConfig(**llm_config)
            self.llm_client: Optional[LLMClient] = LLMClient(self.llm_config)
            logger.info(
                "LLM 客户端已初始化: provider={}, model={}".format(
                    llm_config.get("provider"), llm_config.get("model")
                )
            )
        else:
            self.llm_config = None
            self.llm_client = None
            logger.warning("LLM 未配置，将使用本地模拟响应")

        # 初始化记忆压缩管道（chat-only；bare 模式跳过）
        if bare:
            self.consolidation = None
        else:
            # 批次三 step 4 接线修复:summary_store 必须注入压缩管道,
            # 否则 consolidation 走 save_compressed() 把"对话摘要"
            # 伪装成普通事实写入 episodic,违反 spec §4.3 step 4
            # "不伪装为普通事实"的硬约束。
            self.consolidation = ConsolidationPipeline(
                llm_client=self.llm_client,
                summary_store=self.memory_manager.summary_store,
            )

        # 能力查询 seam：从 provider_registry 接线（per-instance，避免类属性共享）
        try:
            from backend.adapters.out.llm.provider_registry import get_model_capabilities

            # 用闭包捕获 provider；此处使用 llm_config 的 provider（如有）
            if self.llm_config and hasattr(self.llm_config, "provider"):
                provider = self.llm_config.provider
                self.capability_resolver = lambda mid, p=provider: get_model_capabilities(p, mid)
        except Exception:
            logger.debug(
                "capability_resolver 接线失败，保持 None（能力未知）", exc_info=True
            )

    async def _restore_llm_after_dynamic(
        self,
        llm_config: Optional[Dict[str, Any]],
        original_llm_client: Optional[LLMClient],
        original_llm_config: Optional[LLMConfig],
    ) -> None:
        """恢复原始 LLM client/config, 并关闭动态配置新建的 client。

        动态配置路径每次 new 一个 LLMClient(内部持独立 httpx.AsyncClient),
        只恢复引用不 close 会让半开连接随调用次数累积 —— 长会话高频切换
        模型时泄漏放大。动态 client 与原 client 是同一实例时(例如上层直接
        复用)不关闭。
        """
        if not llm_config:
            return
        dynamic_client = self.llm_client
        self.llm_client = original_llm_client
        self.llm_config = original_llm_config
        if dynamic_client is not None and dynamic_client is not original_llm_client:
            with contextlib.suppress(Exception):  # 关闭失败不影响恢复语义
                await dynamic_client.close()

    async def chat(
        self, session_id: str, message: str, llm_config: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        """
        处理用户消息

        Args:
            session_id: 会话 ID
            message: 用户消息
            llm_config: 可选的动态 LLM 配置（覆盖初始化时的配置）

        Returns:
            包含 message 和 session 的字典
        """
        try:
            # 检查缓存 (默认关闭, SAGE_CHAT_CACHE=1 开启)
            if self._cache_enabled:
                cached_result = self._cache.get(session_id, message)
                if cached_result:
                    logger.info(f"返回缓存结果，会话: {session_id}")
                    return cached_result

            self._current_session_id = session_id
            self._interrupted = False

            # 如果传入了动态 LLM 配置，临时覆盖
            original_llm_client = self.llm_client
            original_llm_config = self.llm_config
            if llm_config:
                self.llm_config = LLMConfig(**llm_config)
                self.llm_client = LLMClient(self.llm_config)
                logger.info(
                    "使用动态 LLM 配置: provider={}, model={}".format(
                        llm_config.get("provider"), llm_config.get("model")
                    )
                )

            # 创建用户消息
            now = int(time.time() * 1000)
            user_message = {
                "id": str(uuid.uuid4()),
                "session_id": session_id,
                "role": "user",
                "content": message,
                "created_at": now,
            }

            # 持久化用户消息
            try:
                self.message_repo.save(
                    DbMessage(
                        id=user_message["id"],
                        session_id=session_id,
                        role="user",
                        content=message,
                        created_at=now,
                    )
                )
            except Exception as db_err:
                logger.warning(f"用户消息持久化失败: {db_err}")

            # 对话前：获取记忆上下文
            memory_context = self.memory_manager.get_context(
                limit=10, session_id=session_id
            )

            # 将用户消息添加到工作记忆
            self.memory_manager.add_to_working("user", message, session_id=session_id)

            # 调用 LLM
            if self.llm_client:
                llm_response: LLMResponse = await self._call_llm(message, memory_context)
                assistant_content = llm_response.content
            else:
                assistant_content = f"收到消息: {message}\n\n(LLM 未配置，使用模拟响应)"

            assistant_message = {
                "id": str(uuid.uuid4()),
                "session_id": session_id,
                "role": "assistant",
                "content": assistant_content,
                "created_at": int(time.time() * 1000),
                "model": self.llm_config.model if self.llm_config else "local",
            }

            # 2026-09 修复: LLM 未配置时的模拟响应只用于本轮 UI 反馈,
            # 不落库、不进工作记忆/长期记忆 —— 避免 mock 文案进入真实会话
            # 历史, 污染续聊上下文、全文检索与记忆提取。
            if self.llm_client:
                # 持久化助手消息
                try:
                    self.message_repo.save(
                        DbMessage(
                            id=assistant_message["id"],
                            session_id=session_id,
                            role="assistant",
                            content=assistant_content,
                            created_at=assistant_message["created_at"],
                            model=assistant_message["model"],
                        )
                    )
                except Exception as db_err:
                    logger.warning(f"助手消息持久化失败: {db_err}")

                # 将助手消息添加到工作记忆
                self.memory_manager.add_to_working(
                    "assistant", assistant_message["content"], session_id=session_id
                )

                # 对话后：提取关键信息存入情景记忆
                self._extract_and_save_memories(session_id, user_message, assistant_message)
            else:
                logger.info("LLM 未配置, 模拟响应不落库 (session=%s)", session_id)

            # 对话后：检查是否需要压缩工作记忆
            if self.memory_manager.working.total_tokens_for(session_id) > 3000:
                self.consolidation.consolidate(
                    self.memory_manager, session_id=session_id
                )

            # 更新会话
            session = self.session_repo.get(session_id)
            if session:
                self.session_repo.update(
                    session_id,
                    last_message_at=assistant_message["created_at"],
                    message_count=session.message_count + 2,
                )

            result = {
                "message": assistant_message,
                "session": session.to_dict() if session else None,
            }

            # 存入缓存 (仅 SAGE_CHAT_CACHE=1 时生效)
            if self._cache_enabled:
                self._cache.set(session_id, message, result)

            # 恢复原始 LLM 配置 (并关闭动态新建的 client)
            await self._restore_llm_after_dynamic(
                llm_config, original_llm_client, original_llm_config
            )

            return result

        except LLMError as e:
            logger.error(f"chat LLM 错误: type={e.type.value}, message={e.message}")
            # 恢复原始 LLM 配置 (并关闭动态新建的 client)
            await self._restore_llm_after_dynamic(
                llm_config, original_llm_client, original_llm_config
            )
            return {
                "error": e.to_dict(),
                "message": None,
                "session": None,
            }
        except Exception as e:
            logger.exception(f"chat 处理异常: {str(e)}")
            # 恢复原始 LLM 配置 (并关闭动态新建的 client)
            await self._restore_llm_after_dynamic(
                llm_config, original_llm_client, original_llm_config
            )
            wrapped = LLMError(LLMErrorType.UNKNOWN, str(e))
            return {
                "error": wrapped.to_dict(),
                "message": None,
                "session": None,
            }

    def _extract_and_save_memories(
        self, session_id: str, user_message: Dict[str, Any], assistant_message: Dict[str, Any]
    ) -> None:
        """
        从对话中提取关键信息并存入情景记忆

        Args:
            session_id: 会话 ID
            user_message: 用户消息
            assistant_message: 助手消息
        """
        try:
            user_content = user_message.get("content", "")
            assistant_content = assistant_message.get("content", "")

            # 对于较长的对话，保存到情景记忆
            if len(user_content) > 100 or len(assistant_content) > 100:
                combined_content = f"[用户]: {user_content}\n[助手]: {assistant_content}"
                importance = 5

                # 检测是否包含偏好或设置信息
                preference_keywords = ["喜欢", "偏好", "不要", "记得", "设置", "以后"]
                for keyword in preference_keywords:
                    if keyword in user_content:
                        importance = 7
                        break

                self.memory_manager.remember(
                    combined_content,
                    {
                        "session_id": session_id,
                        "importance": importance,
                        "memory_type": "conversation",
                    },
                )
        except Exception as e:
            logger.warning(f"提取记忆失败: {str(e)}")

    async def _call_llm(self, user_message: str, memory_context: str) -> LLMResponse:
        """
        调用 LLM 生成回复。

        让 LLMError 透传给调用方，由 chat() 统一处理为结构化 error 响应。
        返回 LLMResponse 而非 str，以保留 tool_calls 等元数据供 Task 9 使用。

        Args:
            user_message: 用户消息
            memory_context: 记忆上下文

        Returns:
            LLMResponse：包含 content 和 tool_calls（透传不被吞没）
        """
        # 阶段 1: 优先从 profile 读 system_prompt, 否则用默认
        if self.profile and self.profile.get("system_prompt"):
            system_prompt = self.profile["system_prompt"]
        else:
            from backend.agents.profiles import build_system_base

            system_prompt = build_system_base()
        if memory_context:
            system_prompt += "\n\n以下是相关的记忆上下文：\n" + memory_context

        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_message},
        ]

        # 让 LLMError 透传给调用方，由 chat() 统一处理
        return await self.llm_client.chat(messages)

    def _resolve_chat_model_id(self) -> str:
        """解析当前 chatModel 的模型 id。

        ``chatModel`` 是前端设置概念，``SageAgent`` 不直接持有该字段；
        后端等价物是 ``LLMConfig.model``。``llm_config`` 在 ``__init__`` 里
        一定被赋值（未配置时显式置 None），故这里直接取属性——用
        ``getattr`` 兜底会把「属性不存在」和「属性为 None」混为一谈，
        让重构掉属性时只报出难以定位的 NotImplementedError。
        """
        if self.llm_config is None:
            return ""
        return self.llm_config.model or ""

    def _resolve_model_capabilities(self, model_id: str) -> Optional[ModelCapabilities]:
        """查询 chatModel 能力。

        Returns:
            ModelCapabilities: provider seam 给出的能力判定；
            **None 表示「能力未知」**（未接 resolver，或 resolver 判定失败）。
            「未知」不等于「不支持」——调用方必须区分二者。
        """
        resolver = self.capability_resolver
        if resolver is None:
            return None
        try:
            return resolver(model_id)
        except Exception:  # 能力探测失败不应让图片流程崩掉，退回「未知」
            logger.warning("查询模型 %r 能力失败，按未知处理", model_id, exc_info=True)
            return None

    async def _get_model_capabilities(self, model_id: str) -> List[str]:
        """chatModel 能力列表，供图片路由使用。

        「未知」与「确认不支持」区别对待：仅在 provider **明确**判定不支持
        vision 时才不返回 ``"vision"``；能力未知时保守按支持处理，避免功能
        开关一开就让现有用户的图片请求中途失败（设计文档 §1.2「优先使用
        对话模型的原生多模态能力」）。

        ``ModelCapabilities.vision_known=False`` 表示 provider 只是没认出模型名，
        既不能确认支持也不能确认不支持——同样按未知处理（fail-open）。

        Args:
            model_id: chatModel 的模型 id。

        Returns:
            能力名列表，恒含 ``"chat"``。
        """
        caps = ["chat"]
        resolved = self._resolve_model_capabilities(model_id)
        if (
            resolved is None
            or resolved.vision
            or not getattr(resolved, "vision_known", True)
        ):
            caps.append("vision")
        return caps

    async def _prepare_messages_with_images(
        self,
        messages: List[Dict[str, Any]],
        images: List[str],
        image_ocr_texts: Optional[List[str]] = None,
    ) -> List[Dict[str, Any]]:
        """根据 chatModel 能力智能处理图片。

        默认路由顺序：

        1. chatModel 支持（或能力未知）vision → 原生 ``image_url`` 注入；
        2. 确认不支持 vision 且配置了 visionModel → 视觉模型生成描述；
        3. 本地 OCR 可用 → 识别为文本后替换图片；
        4. 都不满足 → ``VisionNotAvailableError``。

        设置 ``ocr_config.prefer_local_for_images`` 时，若本地 OCR 可用，
        即使 chatModel 支持 vision 也优先 OCR（纯文字截图更快、更省）。

        Args:
            messages: 原始消息列表。
            images: 图片 data URL 列表。
            image_ocr_texts: 前端预览/编辑后的 OCR 文本（与 images 对齐）。
                长度匹配时直接采用，省略重复识别。

        Returns:
            处理后的消息列表。

        Raises:
            VisionNotAvailableError: chatModel 不支持 vision、未配置
                visionModel，且本地 OCR 不可用。
        """
        if not images:
            return messages

        chat_model_caps = await self._get_model_capabilities(self._resolve_chat_model_id())
        supports_vision = "vision" in chat_model_caps
        ocr_available = self._local_ocr_available()

        if supports_vision:
            prefer_local = self._prefer_local_ocr()
            # 仅当「显式偏好本地 OCR」且「OCR 确实可用」时才改变默认路由；
            # 用 is True 判定，避免测试桩/第三方包装的 truthy 值误触发。
            if prefer_local is not True or ocr_available is not True:
                return self._inject_images_as_content(messages, images)
        elif self._is_vision_model_configured():
            descriptions = await self._generate_image_descriptions(images)
            return self._replace_images_with_descriptions(messages, descriptions)

        if ocr_available:
            if image_ocr_texts and len(image_ocr_texts) == len(images):
                texts = [
                    self._format_provided_ocr_text(index, text)
                    for index, text in enumerate(image_ocr_texts, 1)
                ]
            else:
                texts = await self._generate_image_ocr_texts(images)
            return self._replace_images_with_text(messages, texts)

        from backend.core.exceptions import VisionNotAvailableError

        raise VisionNotAvailableError(
            "对话模型不支持视觉识别，未配置视觉理解模型，且本地 OCR 不可用"
        )

    def _prefer_local_ocr(self) -> bool:
        """用户是否显式要求「有视觉模型时也优先本地 OCR」。"""
        try:
            from backend.services.ocr import get_ocr_service

            return bool(get_ocr_service().config.prefer_local_for_images)
        except Exception:  # noqa: BLE001 — 配置读取失败按默认（否）处理
            return False

    def _local_ocr_available(self) -> bool:
        """本地 OCR 是否可用（引擎 + 开关 + 模型）。探测失败一律按不可用。"""
        try:
            from backend.services.ocr import get_ocr_service

            return bool(get_ocr_service().is_available())
        except Exception:  # noqa: BLE001 — OCR 是增强能力，探测失败不阻断聊天
            logger.warning("本地 OCR 能力探测失败", exc_info=True)
            return False

    def _inject_images_as_content(
        self,
        messages: List[Dict[str, Any]],
        images: List[str],
    ) -> List[Dict[str, Any]]:
        """将图片注入到最后一条 user 消息的 content 中。

        ``content`` 已是 content-segment 列表时直接追加图片段；为字符串时
        先包成 ``{"type": "text"}`` 段。两种形态都避免产出
        ``{"type": "text", "text": [<list>]}`` 这种畸形消息。

        末条不是 user 消息时原样返回——不跨消息搬运，避免把图片塞进
        tool/assistant 消息破坏协议。

        Args:
            messages: 原始消息列表（不被修改）。
            images: 图片 data URL 列表。

        Returns:
            新的消息列表；原列表与其中的 dict 均保持不变。
        """
        if not messages:
            return messages

        result = list(messages)
        last_msg = result[-1]
        if last_msg.get("role") != "user":
            return result

        content = last_msg.get("content", "")
        segments: List[Dict[str, Any]] = (
            list(content) if isinstance(content, list) else [{"type": "text", "text": content}]
        )
        selected, dropped = _select_images_within_budget(
            images, _MAX_REQUEST_IMAGE_BYTES
        )
        if dropped:
            segments.append(
                {
                    "type": "text",
                    "text": f"[已省略 {dropped} 张较早图片：请求体积预算]",
                }
            )
        segments.extend(
            {"type": "image_url", "image_url": {"url": img}} for img in selected
        )
        # 保留末条消息上的其他字段（如 name），只替换 content
        result[-1] = {**last_msg, "content": segments}

        return result

    # ------------------------------------------------------------------
    # Task 4: visionModel 降级路径
    # ------------------------------------------------------------------

    def _is_vision_model_configured(self) -> bool:
        """检查是否配置了 visionModel。

        从 SettingsRepository 读取 ``modelSelections.visionModel.modelId``；
        非空字符串视为已配置。读取失败（repository 异常 / 字段缺失）保守
        返回 False。
        """
        try:
            from backend.data.settings_canonicalizer import to_camel
            from backend.data.settings_repo import SettingsRepository

            raw = SettingsRepository().get_json("app_settings")
            if not isinstance(raw, dict):
                return False
            camel = to_camel(raw)
            selections = camel.get("modelSelections") or {}
            vision = selections.get("visionModel") or {}
            model_id = vision.get("modelId")
            return bool(model_id)
        except Exception:
            logger.warning("读取 visionModel 配置失败", exc_info=True)
            return False

    @staticmethod
    def _find_endpoint_by_id(camel: Dict[str, Any], endpoint_id: str) -> Optional[Dict[str, Any]]:
        """按 ``endpointId`` 从 ``endpoints[]`` 反查端点配置（与 llm_factory 同款模式）。"""
        return next(
            (
                ep
                for ep in (camel.get("endpoints") or [])
                if isinstance(ep, dict) and ep.get("id") == endpoint_id
            ),
            None,
        )

    def _build_vision_config(self):
        """从设置中构建 visionModel 的 ``VisionConfig``。

        ``modelSelections.visionModel`` 只是指针（``endpointId`` + ``modelId``），
        凭据必须从 ``endpoints[]`` 里按 ``endpointId`` 反查；未配置、端点缺失
        或 provider 不支持时返回 ``None``。
        """
        try:
            from backend.data.settings_canonicalizer import to_camel
            from backend.data.settings_repo import SettingsRepository
            from backend.wiki.vision import VisionConfig, VisionProvider

            raw = SettingsRepository().get_json("app_settings")
            if not isinstance(raw, dict):
                return None
            camel = to_camel(raw)
            selections = camel.get("modelSelections") or {}
            vision = selections.get("visionModel") or {}

            model_id = vision.get("modelId")
            endpoint_id = vision.get("endpointId")
            if not model_id or not endpoint_id:
                return None

            # 凭据（baseUrl / apiKey / protocol）只存在于 endpoints[]
            endpoint = self._find_endpoint_by_id(camel, endpoint_id)
            base_url = (endpoint or {}).get("baseUrl") or ""
            if not isinstance(endpoint, dict) or not base_url:
                logger.warning(
                    "visionModel 端点不可用: endpointId=%s, 匹配到端点=%s, 有 baseUrl=%s",
                    endpoint_id,
                    isinstance(endpoint, dict),
                    bool(base_url),
                )
                return None
            api_key = endpoint.get("apiKey") or ""

            # 端点用 protocol 表达供应商，openai-compatible 归一化为 openai
            protocol = (endpoint.get("protocol") or "openai-compatible").lower()
            provider_str = "openai" if protocol == "openai-compatible" else protocol
            try:
                provider = VisionProvider(provider_str)
            except ValueError:
                logger.warning("不支持的 visionModel 提供者: %s", protocol)
                return None

            return VisionConfig(
                provider=provider,
                base_url=base_url,
                api_key=api_key,
                model=model_id,
            )
        except Exception:
            logger.warning("构建 visionModel 配置失败", exc_info=True)
            return None

    async def _generate_image_descriptions(self, images: List[str]) -> List[str]:
        """调用 visionModel 生成图片描述。

        逐张调用 ``caption_image``；单张失败不中断整体，对应位置填入
        ``"[图片识别失败]"`` 占位符。

        Args:
            images: base64 data URL 列表（形如 ``data:image/png;base64,...``）。

        Returns:
            与 ``images`` 等长的描述文本列表。
        """
        try:
            import base64

            from backend.wiki.vision import caption_image

            vision_config = self._build_vision_config()
            if vision_config is None:
                return ["[图片识别失败：视觉模型未配置]"] * len(images)

            descriptions: List[str] = []
            for image_data in images:
                try:
                    # 解析 data URL：去掉 ``data:image/...;base64,`` 前缀
                    if "," in image_data:
                        image_bytes = base64.b64decode(image_data.split(",", 1)[1])
                    else:
                        image_bytes = base64.b64decode(image_data)

                    result = await caption_image(
                        config=vision_config,
                        image_data=image_bytes,
                        context="请详细描述这张图片的内容",
                    )
                    descriptions.append(result.caption)
                except Exception as e:
                    logger.error("visionModel 调用失败: %s", e, exc_info=True)
                    descriptions.append("[图片识别失败]")

            return descriptions
        except Exception:
            logger.warning("图片描述生成流程异常", exc_info=True)
            return ["[图片识别失败]"] * len(images)

    def _replace_images_with_descriptions(
        self,
        messages: List[Dict[str, Any]],
        descriptions: List[str],
    ) -> List[Dict[str, Any]]:
        """将图片替换为文本描述。

        在最后一条 user 消息的 content 前拼接描述段。不可变：返回新列表，
        原 ``messages`` 与其中的 dict 保持不变。

        Args:
            messages: 原始消息列表。
            descriptions: 与图片等长的描述列表。

        Returns:
            替换后的消息列表。
        """
        if not messages:
            return messages

        result = list(messages)
        last_msg = result[-1]
        if last_msg.get("role") != "user":
            return result

        # 构建图片描述文本
        desc_parts: List[str] = []
        for i, desc in enumerate(descriptions, 1):
            if len(descriptions) == 1:
                desc_parts.append(f"[图片内容：{desc}]")
            else:
                desc_parts.append(f"[图片 {i} 内容：{desc}]")

        desc_text = "\n".join(desc_parts)
        original_content = last_msg.get("content", "")
        # content 可能是字符串或 content-segment 列表
        if isinstance(original_content, list):
            original_text = "\n".join(
                seg.get("text", "")
                for seg in original_content
                if seg.get("type") == "text"
            )
        else:
            original_text = str(original_content)

        combined_text = f"{desc_text}\n\n{original_text}" if original_text else desc_text

        result[-1] = {
            **last_msg,
            "content": [{"type": "text", "text": combined_text}],
        }
        return result

    async def _generate_image_ocr_texts(self, images: List[str]) -> List[str]:
        """逐张调用本地 OCR，返回用于注入的文本块。

        单张失败不中断整体，对应位置填入可读占位符；OCR 故障永远不会
        升级为聊天失败。线程池执行避免阻塞事件循环（py38 无
        ``asyncio.to_thread``）。
        """
        try:
            from backend.services.ocr import get_ocr_service

            service = get_ocr_service()
            loop = asyncio.get_running_loop()
            texts: List[str] = []
            for index, image_data in enumerate(images, 1):
                try:
                    result = await loop.run_in_executor(
                        None, functools.partial(service.recognize_data_url, image_data)
                    )
                except Exception as exc:  # noqa: BLE001 — 单张失败不扩散
                    logger.error("本地 OCR 调用失败: %s", exc, exc_info=True)
                    result = None
                texts.append(self._format_ocr_text(index, result))
            return texts
        except Exception:
            logger.warning("本地 OCR 流程异常", exc_info=True)
            return ["[图片文字识别失败]" for _ in images]

    # ------------------------------------------------------------------
    # Task 8 (M5): 浏览器截图 → 临时视觉 / OCR 兜底
    #
    # 工具层（browser_screenshot return_image=true）会在工具结果里附带
    # 压缩后的 data URL。这里把它转成一条**临时** user 消息供下一次 LLM
    # 调用使用，绝不写入持久化历史，也不参与压缩：消息文本带固定标记
    # 前缀，每轮迭代开头按标记整体移除（与索引无关），再按最新工具结果
    # 重新决定注入与否。
    # ------------------------------------------------------------------

    @staticmethod
    def _is_tool_image_feedback_message(message: Any) -> bool:
        if not isinstance(message, dict) or message.get("role") != "user":
            return False
        content = message.get("content")
        if isinstance(content, str):
            return content.startswith(TOOL_IMAGE_FEEDBACK_MARKER)
        if isinstance(content, list) and content:
            first = content[0]
            return (
                isinstance(first, dict)
                and first.get("type") == "text"
                and str(first.get("text") or "").startswith(TOOL_IMAGE_FEEDBACK_MARKER)
            )
        return False

    def _clear_tool_image_feedback(self, messages: List[Dict[str, Any]]) -> int:
        """移除上一轮注入的临时视觉反馈；返回移除条数。"""
        kept = [m for m in messages if not self._is_tool_image_feedback_message(m)]
        removed = len(messages) - len(kept)
        if removed:
            messages[:] = kept
        return removed

    @staticmethod
    def _latest_tool_image_payload(messages: List[Dict[str, Any]]) -> Optional[Dict[str, str]]:
        """读取最近一条 role=tool 消息中的截图附件（无则 None）。"""
        for message in reversed(messages):
            if not isinstance(message, dict):
                continue
            if message.get("role") == "tool":
                return _tool_image_payload_from_content(message.get("content"))
            if message.get("role") in ("user", "assistant"):
                # 只看最后一条工具结果：其后已有 user/assistant 消息说明
                # 模型已回复过，不再回放旧截图。
                return None
        return None

    async def _maybe_attach_tool_image_feedback(
        self, messages: List[Dict[str, Any]]
    ) -> bool:
        """按最新工具结果追加一条临时视觉 / OCR 反馈消息。

        - 视觉模型 → 临时 user 消息（文本 + image_url）
        - 无视觉能力但本地 OCR 可用 → OCR 文本
        - 都不满足 / OCR 失败 → 可操作的提示文本（绝不抛错）

        进入前先清掉上一轮注入；``_pending_tool_image_feedback``（由
        ``run_loop`` 的工具结果截断钩子写入，规避 data URL 被 100KB 上限
        截断）优先于消息扫描。返回是否注入。
        """
        self._clear_tool_image_feedback(messages)
        payload = getattr(self, "_pending_tool_image_feedback", None)
        if isinstance(payload, dict):
            self._pending_tool_image_feedback = None
        else:
            payload = self._latest_tool_image_payload(messages)
        if not payload:
            return False
        data_url = str(payload.get("image_data_url") or "")
        if not data_url:
            return False

        try:
            capabilities = await self._get_model_capabilities(self._resolve_chat_model_id())
        except Exception:  # noqa: BLE001 — 能力探测失败按不支持处理，不影响主流程
            logger.warning("视觉能力探测失败，按不支持处理", exc_info=True)
            capabilities = []
        if "vision" in capabilities:
            messages.append(
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "text",
                            "text": TOOL_IMAGE_FEEDBACK_MARKER
                            + _TOOL_IMAGE_FEEDBACK_VISION_TEXT,
                        },
                        {"type": "image_url", "image_url": {"url": data_url}},
                    ],
                }
            )
            return True

        text = ""
        if self._local_ocr_available():
            text = await self._ocr_screenshot_for_feedback(str(payload.get("path") or ""))
        if not text:
            text = _TOOL_IMAGE_FEEDBACK_UNAVAILABLE
        messages.append({"role": "user", "content": TOOL_IMAGE_FEEDBACK_MARKER + text})
        return True

    async def _ocr_screenshot_for_feedback(self, path: str) -> str:
        """对截图文件跑本地 OCR；失败 / 无文字返回空串（调用方回落提示文本）。"""
        if not path:
            return ""
        try:
            from backend.services.ocr import get_ocr_service

            service = get_ocr_service()
            loop = asyncio.get_running_loop()
            result = await loop.run_in_executor(
                None, functools.partial(service.recognize_path, path, lang="auto")
            )
        except Exception:  # noqa: BLE001 — OCR 故障不升级为聊天失败
            logger.warning("截图 OCR 失败", exc_info=True)
            return ""
        if result is None or not getattr(result, "ok", False):
            return ""
        text = (getattr(result, "text", "") or "").strip()
        if not text:
            return ""
        if len(text) > _TOOL_IMAGE_FEEDBACK_OCR_MAX_CHARS:
            text = text[:_TOOL_IMAGE_FEEDBACK_OCR_MAX_CHARS] + _OCR_TEXT_TRUNCATION_MARKER
        return _TOOL_IMAGE_FEEDBACK_OCR_HEADER + "\n" + text

    @staticmethod
    def _format_provided_ocr_text(index: int, text: str) -> str:
        """格式化用户确认/编辑后的 OCR 文本块。"""
        value = _truncate_ocr_text(
            (text or "").strip(), _OCR_TEXT_MAX_CHARS_PER_IMAGE
        )
        if not value:
            return "[图片 %d 未识别到文字（使用发送前预览结果）]" % index
        return "[图片 %d 文字内容 · 本地 OCR · 用户确认]\n%s" % (index, value)

    @staticmethod
    def _format_ocr_text(index: int, result: Any) -> str:
        """把 OcrResult 格式化为注入 LLM 的文本块（含来源与质量提示）。"""
        if result is None or not getattr(result, "ok", False):
            reason = getattr(result, "error", "") if result is not None else ""
            return "[图片 %d 文字识别失败：%s]" % (index, reason or "ocr_failed")
        text = _truncate_ocr_text(
            (getattr(result, "text", "") or "").strip(),
            _OCR_TEXT_MAX_CHARS_PER_IMAGE,
        )
        engine = getattr(result, "engine", "") or "ocr"
        quality = getattr(result, "quality", "ok")
        if not text:
            return "[图片 %d 未识别到文字（可能图片质量低或无文字）]" % index
        header = "[图片 %d 文字内容 · 本地 OCR · 引擎 %s]" % (index, engine)
        if quality == "low_confidence":
            header = (
                "[图片 %d 文字内容 · 本地 OCR · 引擎 %s · 置信度较低，请核对]"
                % (index, engine)
            )
        return header + "\n" + text

    def _replace_images_with_text(
        self,
        messages: List[Dict[str, Any]],
        blocks: List[str],
    ) -> List[Dict[str, Any]]:
        """将图片替换为文本块（与描述替换同构，不额外包裹标签）。

        不可变：返回新列表，原 ``messages`` 与其中的 dict 保持不变。
        """
        if not messages:
            return messages

        result = list(messages)
        last_msg = result[-1]
        if last_msg.get("role") != "user":
            return result

        block_text = _truncate_ocr_text(
            "\n\n".join(block for block in blocks if block),
            _OCR_TEXT_MAX_TOTAL_CHARS,
        )
        original_content = last_msg.get("content", "")
        if isinstance(original_content, list):
            original_text = "\n".join(
                seg.get("text", "")
                for seg in original_content
                if seg.get("type") == "text"
            )
        else:
            original_text = str(original_content)

        combined_text = f"{block_text}\n\n{original_text}" if original_text else block_text
        result[-1] = {
            **last_msg,
            "content": [{"type": "text", "text": combined_text}],
        }
        return result

    def _is_pool_eligible_call(  # noqa: PLR0911 — 守卫链逐条 return 可读性更好
        self, tc: Any, enforcer: Any
    ) -> bool:
        """B2: 单条 tool_call 能否进并发池（逐条判定，供分组规划复用）。

        判定链（任一不满足即 False）:
        - 非特殊工具（ask_user / agent / dispatch_subagents）;
        - 工具存在;
        - 并发安全: 显式 ``concurrency_safe`` 声明优先，缺省回落
          ``risk == READ``（与 L6 批级判定同口径）;
        - 非阻塞;
        - arguments 可解析为 dict;
        - 权限预检免审放行（避免并行弹审批框）。
        """
        from backend.domain.risk import RiskClass

        if tc.name in (
            ASK_USER_QUESTION_TOOL_NAME,
            "agent",
            "dispatch_subagents",
        ):
            return False
        tool = self.tool_registry.get(tc.name)
        if tool is None:
            return False
        # M1 (2026-12-26): 异步执行工具不进并行池 —— 池内走线程内同步
        # ``tool.execute(**args)``，对 execute_async / 协程 execute 工具会
        # 得到未 await 的 coroutine（report 实测）。回落串行路径后由
        # ``_await_tool_execution_inner`` 统一 await。
        if callable(getattr(tool, "execute_async", None)) or inspect.iscoroutinefunction(
            getattr(tool, "execute", None)
        ):
            return False
        declared = getattr(tool, "concurrency_safe", None)
        if declared is None:
            declared = getattr(tool, "risk", RiskClass.READ) == RiskClass.READ
        if not declared:
            return False
        if getattr(tool, "is_blocking", False):
            return False
        try:
            args = (
                json.loads(tc.arguments)
                if isinstance(tc.arguments, str)
                else tc.arguments
            )
        except json.JSONDecodeError:
            return False
        if not isinstance(args, dict):
            return False
        decision = self._check_permission(enforcer, tc.name, args)
        return not (decision.needs_approval or not decision.allowed)

    def _is_agent_group_eligible(
        self, tc: Any, enforcer: Any, hooks: List[Any]
    ) -> bool:
        """M2: 单个 ``agent`` 调用能否进入同轮并发组。

        与并发池同口径：无钩子、未中断、参数可解析、权限预检免审放行。
        任一不满足即回落串行路径（保留审批/钩子/复读限等全部串行语义）。
        """
        if hooks or self.is_interrupted():
            return False
        if self.tool_registry.get(tc.name) is None:
            return False
        try:
            args = (
                json.loads(tc.arguments)
                if isinstance(tc.arguments, str)
                else tc.arguments
            )
        except json.JSONDecodeError:
            return False
        if not isinstance(args, dict):
            return False
        decision = self._check_permission(enforcer, tc.name, args)
        return bool(decision.allowed) and not decision.needs_approval

    def _is_parallel_eligible(  # noqa: PLR0911 — 守卫链逐条 return 可读性更好
        self,
        batch: List[Any],
        enforcer: Any,
        hooks: List[Any],
        tool_calls_used: int,
    ) -> bool:
        """L6 (批次 C-3): 判断本批 tool_calls 能否整批并行执行。

        B2 起此方法仅作"整批单池"快路径判定（组规划
        :meth:`_plan_execution_groups` 的全串行回退条件与之同源），语义
        与旧版完全一致:
        - 批大小 >= 2, 且未处于中断;
        - 无 pre_tool_use 钩子（钩子的 deny/modify 是顺序语义）;
        - 预算余量足够整批;
        - 每个工具: 存在、并发安全声明（concurrency_safe / READ 回落）、
          非阻塞、非特殊工具（ask_user / agent / dispatch_subagents）;
        - 权限预检全部免审放行（避免并行弹多个审批框）。
        """
        if len(batch) < 2 or self.is_interrupted() or hooks:
            return False
        if tool_calls_used + len(batch) > self._effective_max_tool_calls_per_run():
            return False

        # Phase 1: profile whitelist pre-pass (batch-level, no side effects).
        # Reject the whole batch BEFORE any enforcer.check call so a tool
        # outside the profile's whitelist cannot slip through on the strength
        # of an earlier in-whitelist tool passing the enforcer. Membership
        # uses the shared domain matcher so R92/R98 plugin wildcards
        # (identity-checked against the bridge's published records)
        # behave identically here, in registry schema filtering, and
        # at dispatch.
        allowed_profile_tools = (
            list(self.profile.get("tools") or [])
            if self.profile and self.profile.get("tools") is not None
            else None
        )
        if allowed_profile_tools is not None and any(
            not tool_name_in_allowlist(
                tc.name,
                allowed_profile_tools,
                plugin_name=self._authoritative_plugin_name(tc.name),
            )
            for tc in batch
        ):
            return False
        # Phase 2: per-tool invariants + enforcer pre-check.
        return all(self._is_pool_eligible_call(tc, enforcer) for tc in batch)

    def _plan_execution_groups(  # noqa: PLR0912 — 分组守卫逐条分支可读性优先
        self,
        batch: List[Any],
        enforcer: Any,
        hooks: List[Any],
        tool_calls_used: int,
    ) -> List[Tuple[str, List[Any]]]:
        """B2: 把批次按模型顺序切成执行组 —— 声明式并行调度核心。

        返回有序 ``[("pool", [tc, ...]), ("serial", [tc]), ...]``：
        - 连续的并发安全调用合并为一个并发池组（上限
          ``_PARALLEL_POOL_SIZE``，超出开新组）;
        - 不满足池条件的调用成为**串行屏障**（单元素 serial 组）——相邻
          调用的因果顺序严格保持（write → read 不会被重排）;
        - 有 pre_tool_use 钩子 / 中断 / 单调用批次 → 全串行（与 L6 回退
          语义一致）;
        - 池组预算不足时整组降级为逐个 serial 组（让 per-call 预算守卫
          在串行路径保持既有 tool_budget_exceeded 事件语义）。

        事件与消息仍按模型顺序产出（pool 组先发全部 ACTING、并发执行、
        按原序提交结果），对 LLM 与前端透明。
        """
        if len(batch) < 2 or self.is_interrupted() or hooks:
            return [("serial", [tc]) for tc in batch]

        # profile 白名单批级预检（与 L6 同款：任何越界工具即整批串行，
        # 避免靠前面的白名单工具"带飞"越界工具通过 enforcer）。
        allowed_profile_tools = (
            list(self.profile.get("tools") or [])
            if self.profile and self.profile.get("tools") is not None
            else None
        )
        if allowed_profile_tools is not None and any(
            not tool_name_in_allowlist(
                tc.name,
                allowed_profile_tools,
                plugin_name=self._authoritative_plugin_name(tc.name),
            )
            for tc in batch
        ):
            return [("serial", [tc]) for tc in batch]

        budget_left = self._effective_max_tool_calls_per_run() - tool_calls_used
        groups: List[Tuple[str, List[Any]]] = []
        current_pool: List[Any] = []
        current_agents: List[Any] = []

        def _flush_pool() -> None:
            nonlocal current_pool
            if not current_pool:
                return
            # 预算在入池时已逐条预扣（入池守卫 budget_left > 0），组必然
            # 可执行；预算耗尽由循环的 budget_left <= 0 分支落 serial。
            groups.append(("pool", current_pool))
            current_pool = []

        def _flush_agents() -> None:
            nonlocal current_agents
            if not current_agents:
                return
            # M2: 单元素组没有并发收益 —— 回落串行路径，保留全部串行语义
            # （复读限/审批/钩子等）。
            if len(current_agents) > 1:
                groups.append(("agents", current_agents))
            else:
                groups.append(("serial", current_agents))
            current_agents = []

        for tc in batch:
            # M2: 连续 agent 调用组成并发组（同轮多子代理并行）。
            if tc.name == "agent":
                if (
                    budget_left > 0
                    and len(current_agents) < _AGENT_CONCURRENT_LIMIT
                    and self._is_agent_group_eligible(tc, enforcer, hooks)
                ):
                    _flush_pool()
                    current_agents.append(tc)
                    budget_left -= 1
                    continue
                _flush_pool()
                _flush_agents()
                groups.append(("serial", [tc]))
                budget_left -= 1
                continue

            _flush_agents()
            if len(current_pool) >= _PARALLEL_POOL_SIZE:
                # 池满：先收编当前池，新调用开新池（而非降级 serial）
                _flush_pool()
            if budget_left <= 0:
                _flush_pool()
                groups.append(("serial", [tc]))
                budget_left -= 1
                continue
            if self._is_pool_eligible_call(tc, enforcer):
                current_pool.append(tc)
                budget_left -= 1
            else:
                _flush_pool()
                groups.append(("serial", [tc]))
                budget_left -= 1
        _flush_pool()
        _flush_agents()
        return groups

    async def _await_tool_execution(
        self,
        tool: Any,
        name: str,
        args: Dict[str, Any],
        tool_call_id: Optional[str] = None,
    ) -> Tuple[bool, Any]:
        """执行工具并与中断事件竞争，附带 harness effectiveness 埋点。

        埋点在 ``finally`` 中 await —— 写事务在返回前完成，
        杜绝后台线程与测试 teardown 的 use-after-free 竞争；
        未安装 recorder 时是零开销 no-op。
        """
        probe = HarnessProbe("tool", name)
        try:
            with probe:
                cancelled, result = await self._await_tool_execution_inner(
                    tool, name, args, tool_call_id
                )
                probe.result = result
                return cancelled, result
        finally:
            await probe.aemit()

    async def _await_tool_execution_inner(
        self,
        tool: Any,
        name: str,
        args: Dict[str, Any],
        tool_call_id: Optional[str] = None,
    ) -> Tuple[bool, Any]:
        """L12-lite: 执行工具并与中断事件竞争。

        返回 ``(cancelled, result)``。同步内联工具瞬时完成不参与竞争;
        agent / dispatch_subagents / 阻塞型工具包成 task —— 中断先到时
        取消执行任务（executor 线程内的子进程尽力等其自然超时, 事件循环
        立即恢复）, cancelled=True。

        live-events P0: ``tool_call_id`` 仅用于 dispatch_subagents —— 注入
        ``_tool_call_id``（dict 重建覆盖 LLM 可能注入的同名 key）, dispatcher
        给子任务标 parent_tool_call_id, 前端把子代理实时步骤挂到 Delegate 卡片。
        """
        # 分发前校验 required 参数 — 避免 LLM 漏传时直接抛 TypeError
        # (2026-09-15 office_read bug 修复)。校验失败返回 ToolResult 风格的错误对象,
        # 让上层统一走 OBSERVING 事件流。
        missing_error = self._validate_required_params(tool, args)
        if missing_error is not None:
            class _FailedResult:
                success = False
                content = None
                error = missing_error
                output = None

                def to_dict(self) -> Dict[str, Any]:
                    return {"success": False, "error": self.error}

            return False, _FailedResult()

        # M1 (2026-12-26): async 工具统一探测 —— 所有实现 execute_async 的工具
        # （agent / dispatch_subagents / run_workflow_script / collect_subagents /
        # observe_subagents / …）与 execute 本身为协程函数的工具（report /
        # read_spill）一律走协程路径并参与中断竞争。此前只有三个白名单名字
        # 走 coroutine，其余 async 工具落进同步分支，把未 await 的 coroutine
        # 对象当结果返回给模型（f62999e2 会话 t8 实测
        # "<coroutine object ReportTool.execute …>"）。
        async_fn = getattr(tool, "execute_async", None)
        needs_tool_call_id = name in (
            "agent",
            "dispatch_subagents",
            "run_workflow_script",
        )
        if callable(async_fn):
            async_kwargs = dict(args)
            if tool_call_id and needs_tool_call_id:
                async_kwargs["_tool_call_id"] = tool_call_id
            coro = async_fn(**async_kwargs)
        elif name == "agent":
            # 旧式 agent 工具（无 execute_async，测试桩/扩展）回落同步通路。
            # 走 py_compat.to_thread 而非裸 run_in_executor：后者在线程池里
            # 新建空 context，会丢掉 ToolExecutionContext。
            coro = py_compat.to_thread(tool.execute, **args)
        elif getattr(tool, "is_blocking", False):
            # 与上方 agent 分支同理：裸 run_in_executor 丢 ContextVar，
            # 走 py_compat.to_thread 保持 current_tool_context() 可见。
            coro = py_compat.to_thread(tool.execute, **args)
        elif inspect.iscoroutinefunction(getattr(tool, "execute", None)):
            coro = tool.execute(**args)
        else:
            result = tool.execute(**args)
            if inspect.isawaitable(result):
                # 鸭子类型协程兜底：绝不要把 coroutine 对象当结果透传给模型。
                coro = result
            else:
                return False, result

        event = self._interrupt_event
        if event is None:
            return False, await coro
        if event.is_set():
            # P2-U（评审 HIGH）：中断已置位（取消/跳过/run 取消）→ 不执行工具，
            # 关闭未消费协程并报告取消（此前分支会照常 await coro 执行工具）。
            close = getattr(coro, "close", None)
            if callable(close):
                with contextlib.suppress(Exception):
                    close()
            return True, None

        exec_task = asyncio.ensure_future(coro)
        stop_waiter = asyncio.ensure_future(event.wait())
        try:
            done, _pending = await asyncio.wait(
                {exec_task, stop_waiter}, return_when=asyncio.FIRST_COMPLETED
            )
        finally:
            stop_waiter.cancel()
        if exec_task in done:
            return False, exec_task.result()
        # 中断先到 → 取消执行。注意不 await: run_in_executor 的底层线程
        # 不可强杀(进程内命令会跑到自然超时), 等它等于没取消。挂一个
        # 回调消费 future 异常, 防止 "exception never retrieved" 告警。
        exec_task.cancel()

        def _consume_exception(fut: asyncio.Future) -> None:
            if not fut.cancelled():
                fut.exception()

        exec_task.add_done_callback(_consume_exception)
        return True, None

    def _effective_max_tool_calls_per_run(self) -> int:
        """L7: 每-run 工具调用数上限。

        优先级（高→低）：
        1. env ``SAGE_MAX_TOOL_CALLS_PER_RUN``（CI/测试覆盖用）
        2. ``OrchSettings.max_tool_calls_per_run``（UI 可调，持久化到 app_settings）
        3. ``self.tool_policy.max_tool_calls_per_run``（ToolPolicy 默认 100）

        env/UI 均非法或为 0 时回退 policy 默认；本方法永不抛错。

        优先级链委托 ``orch_settings.resolve_tool_call_budget``，避免此处再抄
        一份 env/UI 解析逻辑 —— 两份实现漂移过一次（默认值 25→100 时哨兵
        失配），统一到单一事实源。
        """
        policy_value = int(
            getattr(self.tool_policy, "max_tool_calls_per_run", DEFAULT_MAX_TOOL_CALLS_PER_RUN)
            or DEFAULT_MAX_TOOL_CALLS_PER_RUN
        )
        from backend.orchestration.orch_settings import resolve_tool_call_budget

        return resolve_tool_call_budget(policy_value)

    def _overflow_recover(
        self,
        messages: List[Dict[str, Any]],
    ) -> Dict[str, Any]:
        """v2 第三级溢出恢复：就地改写 ``messages``，返回恢复报告。

        first_aid 两轮都压不下时调用 —— 工具结果激进剪枝（head 256 +
        tail 128 chars）+ shadow 掉最旧的一批消息。对标 deepseek-harness
        compaction-basic 的 overflow recovery。
        """
        from backend.chat.overflow_recovery import compact_for_overflow

        context_window = int(getattr(self.llm_config, "context_window", None) or 0)
        result, report = compact_for_overflow(messages, context_window)
        messages[:] = result
        return report

    def _cache_likely_warm(self) -> bool:
        """P2-B: 由证据化缓存时钟判定温热（proven/assumed 且 TTL 内）。"""
        return self._cache_clock.cache_window().warm

    def _cache_route_key(self) -> Optional[str]:
        """P2-G: 缓存路由键（provider|base_url|model）。

        路由（端点/模型）切换意味着缓存域切换，旧域的证据不能沿用。
        """
        provider = getattr(self.llm_config, "provider", None) or ""
        base_url = getattr(self.llm_config, "base_url", None) or ""
        model = getattr(self.llm_config, "model", None) or ""
        if not model:
            return None
        return f"{provider}|{base_url}|{model}"

    def _anchor_model_key(self) -> Optional[str]:
        """provider usage 锚点的模型键（模型切换后旧锚点自动失效）。"""
        model = getattr(self.llm_config, "model", None)
        if not model:
            return None
        return "{}:{}".format(
            getattr(self.llm_config, "provider", None) or "", model
        )

    def _compact_if_over_budget(
        self,
        messages: List[Dict[str, Any]],
        iteration: int,
        failures: int,
        *,
        provider_prompt_tokens: int = 0,
        usage_anchor: Optional[UsageAnchor] = None,
    ) -> int:
        """迭代边界预防性压缩：ContextPipeline 编排 + 熔断计数。就地改写 ``messages``。

        委托给 ``ContextPipeline.prepare()``（5 层渐进式压缩），比原 2 级级联
        多出 inject_budget 和 sliding_window 两层。每步完成后检查压力，低于阈值
        即停止，避免不必要的压缩。

        迭代边界用 ``preserve_structure=True`` —— 只做保结构的原地压缩
        （microcompact / first_aid），不删消息：删消息会破坏
        assistant(tool_calls) ↔ tool 配对与系统提示词。

        v7 P0-3：工具 schema 随每个请求发送，必须从预算里扣除，否则模型
        工具越多（尤其 MCP），压缩触发越晚。
        v7 P0-4a：``provider_prompt_tokens`` 是上一轮 provider 实报的
        prompt_tokens。某些上游在接近/超过窗口时静默成功，本地估算会漏判；
        实报值超预算时同样视为需要压缩，并把实报值传给 pipeline 做压力校准。
        P0: 传入 ``usage_anchor`` 时以 provider 实报 usage 为锚点（完整请求
        口径，含 system/tools），只对锚点之后的新增消息做估算；此时预算
        把为 system/tools/估算误差预留的 ``BUFFER_TOKENS`` 与工具 schema
        开销加回来（锚点口径已包含这些固定开销）。

        返回更新后的连续失败计数（供调用方决定是否继续尝试）。
        """
        from backend.chat.token_estimator import estimate_tools_tokens

        tools_tokens = estimate_tools_tokens(self.get_available_tools())
        budget = run_ctx_budget_tokens(
            context_window=getattr(self.llm_config, "context_window", None),
            max_output_tokens=getattr(self.llm_config, "max_tokens", None),
            overhead_tokens=tools_tokens,
        )
        if budget <= 0:
            return 0

        estimated_now = estimate_messages_tokens(messages)
        anchored = (
            usage_anchor.total_request_tokens(
                messages, model_key=self._anchor_model_key()
            )
            if usage_anchor is not None
            else None
        )
        # 静默溢出：provider 实报输入超过预算时，即使本地估算偏小也要压。
        if anchored is not None:
            before = max(anchored, int(provider_prompt_tokens or 0))
            # 锚点是完整请求口径；把预算中扣除的固定开销加回来再比较。
            gate_budget = budget + BUFFER_TOKENS + max(0, tools_tokens)
        else:
            before = max(estimated_now, int(provider_prompt_tokens or 0))
            gate_budget = budget
        if before <= gate_budget:
            return 0  # 本迭代没压过，历史是干净的

        if failures >= _MAX_CONSECUTIVE_COMPACT_FAILURES:
            logger.warning(
                "run_loop 迭代 %s 预防性压缩已熔断（连续 %d 次压不下），跳过",
                iteration,
                failures,
            )
            return failures

        # P1-9: 没有任何 provider 证据（锚点/实报）且仅软超限时，先让一轮
        # 真实请求去证明上下文是否真的放不下 —— 估算误差不应触发无谓压缩。
        # 软阈值同时受物理窗口封顶：预算不含输出预留时，1.25× 预算可能
        # 已经超过 window - max_tokens，发出即撞 400。
        has_provider_evidence = (
            anchored is not None or int(provider_prompt_tokens or 0) > 0
        )
        defer_ceiling = gate_budget * _DEFER_SOFT_OVERAGE_RATIO
        _physical_window = int(
            getattr(self.llm_config, "context_window", None) or 0
        )
        if _physical_window > 0:
            _output_reserve = int(
                getattr(self.llm_config, "max_tokens", None) or 0
            )
            # max_tokens 未配置时回退到共享缓冲（与预算派生同口径），
            # 避免封顶退化成 window-1。
            if _output_reserve <= 0:
                _output_reserve = BUFFER_TOKENS
            defer_ceiling = min(
                defer_ceiling,
                max(0, _physical_window - _output_reserve),
            )
        if not has_provider_evidence and before <= defer_ceiling:
            logger.info(
                "run_loop 迭代 %s 仅本地估算超预算（%d / %d，%.2fx），"
                "先发一轮真实请求再决定压缩",
                iteration,
                before,
                gate_budget,
                before / max(1, gate_budget),
            )
            return failures

        # M1: 使用 ContextPipeline 统一编排（5 层渐进式压缩）
        from backend.chat.context_pipeline import ContextPipeline
        from backend.model_catalog.context import compact_policy_for

        context_window = getattr(self.llm_config, "context_window", None) or 0
        _model_id = getattr(self.llm_config, "model", None)
        # H1: EMA 校准按 "provider:model" 隔离，避免小窗口模型污染大窗口模型。
        _calibration_key = (
            "{}:{}".format(
                getattr(self.llm_config, "provider", None) or "", _model_id
            )
            if _model_id
            else None
        )
        # threshold_ratio=1.0：压到预算以内即停，与上面的 `before <= budget`
        # 门控同口径（pipeline 用 budget 而非完整窗口做分母）。
        # v2: per-model 策略覆盖阈值 —— 小窗口模型留更大余量（更早停），
        # 大窗口模型可以压得更贴近预算。
        pipeline = ContextPipeline(
            context_window=int(context_window),
            budget_tokens=gate_budget,
            threshold_ratio=1.0,
            policy=compact_policy_for(_model_id),
            session_id=getattr(self, "_current_session_id", None),
            calibration_key=_calibration_key,
        )
        if anchored is not None:
            provider_usage = {"prompt_tokens": before}
        elif provider_prompt_tokens and provider_prompt_tokens > 0:
            provider_usage = {"prompt_tokens": int(provider_prompt_tokens)}
        else:
            provider_usage = None
        messages[:], report = pipeline.prepare(
            messages,
            preserve_structure=True,
            provider_usage=provider_usage,
            record_event=False,
            cache_warm=self._cache_likely_warm(),
        )
        after = report.final_tokens

        if report.layers_applied:
            logger.info(
                "run_loop 迭代 %s ContextPipeline 压缩: %d → %d tok (layers: %s)",
                iteration,
                before,
                after,
                ", ".join(report.layers_applied),
            )

        # P1-8-lite: 机械层仍压不下 → 最终准入（激进工具剪枝 + shadow 最旧
        # 消息），避免带着超预算请求撞 provider 400 再走事后恢复。仅当超过
        # 预算 5% 以上才触发（估算误差内不删历史）；仍压不下才计入熔断计数。
        # 注意：最终准入会删消息，打破迭代边界"保结构"契约，故可用
        # SAGE_COMPACT_FINAL_ADMISSION=0 关闭。
        if (
            after > gate_budget * _FINAL_ADMISSION_TRIGGER_RATIO
            and _final_admission_enabled()
        ):
            from backend.chat.overflow_recovery import compact_for_overflow

            ladder_before = after
            ladder_messages, ladder_report = compact_for_overflow(
                messages, max(1, int(gate_budget))
            )
            ladder_after = int(ladder_report.get("final_tokens", ladder_before))
            if ladder_after < ladder_before:
                messages[:] = ladder_messages
                after = ladder_after
                report.final_tokens = after
                report.layers_applied.append("final_admission")
                report.layer_savings["final_admission"] = ladder_before - after
                logger.info(
                    "run_loop 迭代 %s final admission: %d → %d tok"
                    "（shadowed %d 条）",
                    iteration,
                    ladder_before,
                    ladder_after,
                    int(ladder_report.get("shadowed_messages", 0)),
                )

        # 单条合并遥测事件：包含机械层 + final admission 的最终结果。
        pipeline.record_report(report)

        if report.layers_applied:
            # P1-12: 压缩可能已丢弃原文，read_file 去重状态必须重新累积。
            self._reset_read_dedup()

        if after > gate_budget:
            return failures + 1
        # M3: 记录本轮压缩节奏，识别 rapid refill（压完又被快速填满）。
        self._compact_guard.record()
        if self._compact_guard.is_looping():
            logger.warning(
                "run_loop 迭代 %s 近期连续压缩多次（疑似 rapid refill 死循环），"
                "建议开启新会话",
                iteration,
            )
        if before > 0 and after > before * _RAPID_REFILL_RATIO:
            # 压到预算内了，但回收不足 10%——单次压缩几乎白做，后续迭代
            # 大概率再次触发。只告警不熔断：预算内就是安全的。
            logger.warning(
                "run_loop 迭代 %s 压缩收益极低：%d → %d（保留率 %.0f%%），"
                "单条超长内容或估算口径失真",
                iteration,
                before,
                after,
                100.0 * after / before,
            )
        return 0

    def _reset_read_dedup(self) -> None:
        """P1-12: 重置 read_file 的去重状态（新 run / 上下文压缩后调用）。"""
        try:
            registry = getattr(self, "tool_registry", None)
            tool = registry.get("read_file") if registry is not None else None
            reset = getattr(tool, "reset_read_dedup", None)
            if callable(reset):
                reset()
        except Exception as exc:  # noqa: BLE001 — 去重重置失败不得影响 run
            logger.debug("read_file 去重重置失败(忽略): %s", exc)

    @staticmethod
    def _should_stream(llm_client: Optional[LLMClient]) -> bool:
        """是否尝试流式 LLM 调用（L2 真流式开关）。

        - env ``SAGE_LLM_STREAMING`` 设为 0/false/off/no 时全局关闭；
        - 设置页「流式输出」``app_settings.streaming`` 为 false 时关闭
          （2026-10-28 修复: 此前该开关无任何消费者, 用户关掉后上游仍收 stream:true）；
        - 该 client 实例流式已失败过一次（``stream_unsupported``）则跳过,
          避免每次迭代都白打一个失败请求；
        - 其余情况默认开启（失败自动回退非流式,不影响可用性）。
        """
        raw = os.environ.get("SAGE_LLM_STREAMING", "").strip().lower()
        if raw in {"0", "false", "off", "no"}:
            return False
        if not _streaming_enabled_from_settings():
            return False
        return not getattr(llm_client, "stream_unsupported", False)

    async def run_loop(  # noqa: PLR0911 — 状态机多出口
        self,
        messages: List[Dict[str, Any]],
        max_iterations: Optional[int] = None,
        llm_config: Optional[Dict[str, Any]] = None,
        session_id: Optional[str] = None,
        dynamic_budget: Optional[bool] = None,
        initial_iteration_budget: Optional[int] = None,
    ):
        """ReAct 主循环。

        状态机:IDLE → THINKING → (ACTING → OBSERVING)* → DONE/FAILED

        Args:
            messages: 完整消息历史（含 system/user/assistant/tool），会被就地修改
            max_iterations: 最大循环次数，防止死循环。None 时取 profile.max_iterations
                (若 profile 也不存在, 兜底 DEFAULT_MAX_ITERATIONS=10)。
                显式传入的 int 覆盖 profile 值。
            llm_config: 可选的动态 LLM 配置(覆盖初始化时的配置),允许调用方
                在 agent 实例没有默认 LLM 时通过 per-request 配置运行。
                如果同时存在 self.llm_client,会临时覆盖并在循环结束后恢复。
            session_id: 可选的会话归因 (L8, 批次 C) —— 注入 llm_client 供
                usage_tracker 落库 usage_events;None 时用量记为 unattributed。
            dynamic_budget: 显式覆盖动态预算开关。True = 强制启用（即使全局
                max_iterations 被用户自定义）；False = 强制关闭。
                None = 按设置页/env 默认。
            initial_iteration_budget: 动态预算的初始步数覆盖（如委派子代理
                使用 ``max_subagent_iterations`` 作为起点）。仅 dynamic 生效时使用。

        Yields:
            AgentEvent:状态机事件,前端通过流式响应(NDJSON)接收。每个事件携带
                ``agent_id`` 字段(来自构造时传入的 agent_id, 供前端显示"当前处理 agent")。

        Raises:
            AgentError: 既没有 self.llm_client 也没传 llm_config 时
        """
        if self.llm_client is None and not llm_config:
            raise AgentError("LLM 未配置,无法运行 Agent 循环")

        # 2026-12-25 M10: 延迟工具组 —— 用最近一条用户消息做关键词激活兜底
        # （chat producer 已做过全信号激活；直接 run_loop 的调用方/测试经此兜底）。
        try:
            if getattr(self.tool_registry, "deferred_tool_groups", None) is not None:
                _last_text = ""
                for _m in reversed(messages or []):
                    if isinstance(_m, dict) and _m.get("role") == "user":
                        _c = _m.get("content")
                        if isinstance(_c, str) and _c.strip():
                            _last_text = _c
                            break
                if _last_text:
                    from backend.tools.tool_groups import (
                        activate_chat_deferred_groups,
                    )

                    activate_chat_deferred_groups(
                        self.tool_registry, session_id, text=_last_text
                    )
        except Exception as _grp_err:  # noqa: BLE001 — fail-open
            logger.debug("run_loop 延迟工具组激活跳过: %s", _grp_err)

        # 每次 run_loop 重置未应答计数(跨会话不累积)
        self._consecutive_unanswered = 0
        # M3: 每-run 重置压缩守卫（跨 run 不累积）
        self._compact_guard.reset()
        # P1-12: 每个 run 起点清空 read_file 去重状态 —— 跨 run 的历史可能
        # 已被会话级压缩改写，旧 stub 会指向不存在于上下文中的原文。
        self._reset_read_dedup()
        # L12-lite: 本轮 run 的中断事件 (fresh, 绑定当前事件循环)
        self._interrupt_event = asyncio.Event()
        # RT5: run 活跃窗口 —— steering 注入仅在窗口内被接受。
        # 2026-11-07: 这里不再清空队列 —— 编排分类窗口内已缓存的插话必须
        # 带入本轮首个迭代边界；残留清理由 begin_accept_steer() 与 finally 负责。
        self._run_loop_active = True
        # L7: 每-run 工具调用计数（跨迭代累计,超 ToolPolicy.max_tool_calls_per_run 终止）
        tool_calls_used = 0
        # M1 技能页草稿链路修复: Background Review 自动入队的辅助维度 ——
        # 统计本次 run 用到的工具名集合，若整轮都只围绕技能/学习工具（skill /
        # skill_save / learn）则跳过入队（类比 hex 路径的 activation_block 排除:
        # 整轮被单一技能吸收,不值得再抽一个新技能草稿）。非技能工具只要出现
        # 一个就视为复杂回合候选,最终是否成稿由 ReviewService LLM 初筛决定。
        _tools_used_names: set = set()
        _REVIEW_SKIP_TOOL_NAMES = frozenset({"skill", "skill_save", "learn"})
        # P2-K: 收尾闸门（每次 run 至多一次）—— 本 run 用过 todo_write 且
        # 清单仍有未完成项时，最终答案后注入提醒并继续一轮（不硬阻断）。
        _todo_gate_nudged = False
        # P2-V: 收尾验证闸门（每次 run 至多一次）—— 最后一次代码编辑之后
        # 缺少新鲜验证证据时注入一次 system 提醒并继续（不硬阻断）。
        _verify_gate_nudged = False
        # P2（2026-12-18）: 可选 tool-less 完成 verifier 闸门（每次 run 至多
        # 一次；默认关 SAGE_COMPLETION_VERIFIER=1，异常放行）。
        _completion_verifier_nudged = False
        # B1 空响应守卫配置（对标 hermes turn_empty_response）
        # 切片 B: env 解析收敛到共享件 backend.chat.empty_response_guard
        empty_response_max = empty_response_max_retries()
        empty_response_retries = 0
        # 预防性压缩的连续失败计数（每 run fresh，达阈值熔断）
        _compact_failures = 0
        # v7 P0-4a: 上一轮 provider 实报 prompt_tokens（静默溢出检测用）
        from backend.chat.overflow_recovery import usage_prompt_tokens

        _last_prompt_tokens = 0
        # P0: provider usage 锚点（每次成功响应后捕获，下次迭代压缩门控用）
        _usage_anchor = UsageAnchor()
        # B2 工具复读守卫配置与状态（对标 hermes repetition_guard）:
        # 相同 (工具名, 规范化参数) 签名重复出现 → 软限注入提醒, 硬限拦截执行。
        try:
            repeat_soft = int(os.getenv("SAGE_TOOL_REPEAT_SOFT_LIMIT", "3"))
        except ValueError:
            repeat_soft = 3
        try:
            repeat_hard = int(os.getenv("SAGE_TOOL_REPEAT_HARD_LIMIT", "5"))
        except ValueError:
            repeat_hard = 5
        tool_sig_counts: Dict[str, int] = {}
        repeat_nudged: set = set()

        # 2026-10-31/11-01: 动态迭代预算。开关 = env 开关 AND 设置页开关；
        # 参数优先级 env > 设置页 > 代码默认（env 保留 CI/运维覆盖能力）。
        _dynamic_budget_env_enabled = (
            os.getenv("SAGE_DYNAMIC_ITERATION_BUDGET", "1").strip().lower()
            not in ("0", "false", "off", "no")
        )
        _orch_settings = None
        try:
            from backend.orchestration.orch_settings import load_orch_settings

            _orch_settings = load_orch_settings()
        except Exception:  # noqa: BLE001 — settings 读取失败回落 env/默认
            _orch_settings = None
        _budget_config = BudgetConfig.from_settings(_orch_settings)
        # 2026-11-04: 预算模式（auto | fixed）取代旧哨兵
        # ``_orch_settings_max == DEFAULT_ORCH_MAX_ITERATIONS`` —— 用户把编排页
        # maxIterations 改成任何其它值都会静默关闭动态预算。老版 OrchSettings
        # / 测试替身没有 budget_mode 字段 → 回退到 dynamic_budget_enabled 语义；
        # 设置读取失败（None）→ 回落固定的 profile/default 路径。
        _budget_mode = getattr(_orch_settings, "budget_mode", None)
        if _orch_settings is None:
            _budget_mode = "fixed"
        elif _budget_mode not in ("auto", "fixed"):
            _budget_mode = (
                "auto"
                if bool(getattr(_orch_settings, "dynamic_budget_enabled", True))
                else "fixed"
            )
        _dynamic_budget_enabled = (
            dynamic_budget is not False
            and _dynamic_budget_env_enabled
            and _budget_mode == "auto"
        )
        _budget_level: BudgetLevel = "medium"
        _dynamic_budget_active = False
        _profile_max_iterations: Optional[int] = None
        if isinstance(self.profile, dict):
            try:
                _profile_max_iterations = int(self.profile.get("max_iterations"))
            except (TypeError, ValueError):
                _profile_max_iterations = None

        # 阶段 1: max_iterations 优先级：
        # 1. 显式传入的 max_iterations 参数（最高优先级，硬上限，不自动延长）
        # 2. budget_mode == "auto" → 按任务分级给初始预算（profile 值作为下限
        #    profile_floor），到检查点再按进度自动延长；orch.global
        #    maxIterations 在此模式下不参与（由用户显式选择 auto 表达）。
        # 3. budget_mode == "fixed" → OrchSettings.max_iterations：
        #    - 0   → 按 profile 分别设置（沿用旧语义，不自动延长）
        #    - > 0 → 用户显式设置的硬上限，不自动延长
        # 4. AgentProfile.max_iterations
        # 5. DEFAULT_MAX_ITERATIONS（兜底值 10）
        #
        # ``_limit_source`` 记录本次上限来自哪一层，随 FAILED 事件下发给前端，
        # 让用户知道该改哪个配置而不是只看到一个数字。
        _profile_id = ""
        if isinstance(self.profile, dict):
            _profile_id = str(self.profile.get("id") or "")
        if max_iterations is not None and dynamic_budget is not True:
            effective_max_iterations = max_iterations
            _limit_source = "explicit"
        else:
            _orch_settings_max: Optional[int] = (
                getattr(_orch_settings, "max_iterations", None)
                if _orch_settings is not None
                else None
            )

            _force_dynamic = dynamic_budget is True
            if _force_dynamic or _dynamic_budget_enabled:
                if (
                    isinstance(initial_iteration_budget, int)
                    and not isinstance(initial_iteration_budget, bool)
                    and initial_iteration_budget > 0
                ):
                    effective_max_iterations = min(
                        int(initial_iteration_budget), _budget_config.hard_cap
                    )
                    _budget_level = "medium"
                else:
                    # budget_mode == "auto" → 按任务分级给初始预算，
                    # 到检查点再按进度自动延长。
                    _user_message = ""
                    for _m in reversed(messages):
                        if (
                            isinstance(_m, dict)
                            and _m.get("role") == "user"
                            and isinstance(_m.get("content"), str)
                        ):
                            _user_message = _m["content"]
                            break
                    _has_attachments = any(
                        isinstance(_m.get("content"), (list, dict))  # noqa: UP038 — py3.8 兼容
                        for _m in messages
                        if isinstance(_m, dict)
                    )
                    # M4 · W4: 先尝试 LLM 预算分级，失败回落启发式
                    _context_signals_parts = []
                    if session_id:
                        _context_signals_parts.append("- 已绑定到项目工作区")
                        _project_bound = True
                    else:
                        _project_bound = False
                    if _has_attachments:
                        _context_signals_parts.append("- 用户提供了附件（文件/图片）")
                    if len(_user_message) > 500:
                        _context_signals_parts.append(
                            f"- 用户消息较长（{len(_user_message)} 字符），可能包含详细需求"
                        )
                    _context_signals_str = (
                        "\n".join(_context_signals_parts) if _context_signals_parts else None
                    )
                    _llm_budget = await estimate_budget_level(
                        _user_message, context_signals=_context_signals_str
                    )
                    if _llm_budget is not None:
                        _budget_level = _llm_budget[0]
                        _level_budget_map = {
                            "simple": _budget_config.simple_budget,
                            "medium": _budget_config.medium_budget,
                            "complex": _budget_config.complex_budget,
                            "long": _budget_config.long_budget,
                        }
                        effective_max_iterations = max(
                            _profile_max_iterations or 0,
                            _level_budget_map.get(_budget_level, _budget_config.medium_budget),
                        )
                        effective_max_iterations = min(
                            int(effective_max_iterations), _budget_config.hard_cap
                        )
                        logger.info(
                            "LLM 预算分级: level=%s reasoning=%s → budget=%s",
                            _budget_level, _llm_budget[1], effective_max_iterations,
                        )
                    else:
                        effective_max_iterations, _budget_level = estimate_initial_budget(
                            _user_message,
                            has_attachments=_has_attachments,
                            project_bound=_project_bound,
                            profile_floor=_profile_max_iterations,
                            config=_budget_config,
                        )
                _dynamic_budget_active = True
                _limit_source = "dynamic"
            elif _orch_settings_max is not None and _orch_settings_max > 0:
                effective_max_iterations = _orch_settings_max
                _limit_source = "orch.global"
            elif self.profile:
                effective_max_iterations = (
                    _profile_max_iterations
                    if _profile_max_iterations is not None
                    else DEFAULT_MAX_ITERATIONS
                )
                _limit_source = "profile"
            else:
                effective_max_iterations = DEFAULT_MAX_ITERATIONS
                _limit_source = "default"
        # 无 profile 时退到 agent_id，保证错误文本里始终能指出是哪个 agent。
        _limit_agent_id = _profile_id or str(self.agent_id or "")

        # 如果传入了动态 LLM 配置,临时覆盖
        original_llm_client = self.llm_client
        original_llm_config = self.llm_config
        if llm_config:
            self.llm_config = LLMConfig(**llm_config)
            self.llm_client = LLMClient(self.llm_config)
            logger.info(
                "run_loop: 使用动态 LLM 配置: provider={}, model={}".format(
                    llm_config.get("provider"), llm_config.get("model")
                )
            )

        # L8: 会话归因注入 (批次 C) —— usage_tracker 落库 usage_events 用。
        # client 可能是动态新建的,也可能是构造时注入的;统一设置属性。
        if session_id and self.llm_client is not None:
            with contextlib.suppress(Exception):  # 测试替身可能拒绝设属性
                self.llm_client.session_id = session_id

        # M1: 权限执行器在 run 起点构造一次（读 settings: permission_mode /
        # permission_rules），整轮循环复用——避免每次工具调用都打 DB。
        # P2-U：每轮 run 重置非注入快照（复用实例不继承陈旧快照；子代理
        # 注入的快照保持）。
        self._reset_permission_snapshot_for_run()
        enforcer = self._build_permission_enforcer()
        # P2-U（2026-12-16）：run 起点钉死权限快照（含 force_mode 生效后的
        # 最终模式）；整轮复用并供编排派发继承（仅收紧交集）。失败不阻塞。
        if self._permission_snapshot is None:
            try:
                self._permission_snapshot = snapshot_from_enforcer(
                    enforcer, source="run_start"
                )
            except Exception:  # noqa: BLE001 — 快照是增强，失败回落旧行为
                self._permission_snapshot = None

        # B1: run 内工具结果上下文预算。工具结果此前无截断直入 messages,并在
        # 后续每轮迭代重复发送 —— read_file 上限 5MiB,一次大读取会把后续每轮
        # 请求拖成巨型 payload（bash 的 30KiB 输出 cap 是唯一既有例外）。
        # UI 事件 (AgentEvent.tool_result) 保留全文,只有进 LLM 的消息被截断。
        # 单条 100 KB / run 级 512 KB。2026-09-28 从 32 KB/256 KB 上调：
        # read_file / web_fetch 的常见输出正好落在这个量级，32 KB 会在
        # 工具侧就截掉模型真正需要的部分。run 级预算上调后仍远小于
        # 派生出来的上下文预算（100k token ≈ 400 KB 纯 ASCII 起步），
        # 由 microcompact / first_aid 在迭代边界兜底。
        tool_cap_chars = int(
            os.getenv(
                ENV_TOOL_RESULT_CAP_CHARS, str(DEFAULT_TOOL_RESULT_CAP_CHARS)
            )
        )
        # P1-B: run 级预算按窗口派生（env 显式覆盖优先；窗口未知回退 512k）。
        remaining_budget = resolve_tool_result_run_budget_chars(
            getattr(self.llm_config, "context_window", None)
        )

        spill_store = SpillStore()

        def cap_result_for_context(content: str, tool_name: str = "") -> str:
            """按单结果上限 + run 级累计预算截断，截断前先写 Spill。"""
            nonlocal remaining_budget
            # Task 8 (M5): 截图 data URL 走旁路保存原值（截断后仍可注入）。
            self._pending_tool_image_feedback = _tool_image_payload_from_content(content)
            text, consumed = cap_tool_result_for_context(
                content,
                tool_cap_chars,
                remaining_budget=remaining_budget,
                session_id=session_id or "unassigned",
                tool_name=tool_name,
                spill_store=spill_store,
            )
            remaining_budget = max(0, remaining_budget - consumed)
            return text

        # 2026-11-05 M3: auto / fixed 共用一条「到达上限」路径 —— 审计 →
        # plan_ceiling → 延长 / 判定轮 / 询问 / 停止。判定轮需要额外一步，
        # 固定模式还允许用户续跑，故循环上界始终预留 +1 并用硬顶兜底。
        _loop_hard_cap = max(int(effective_max_iterations), _budget_config.hard_cap) + 1
        _step_history: List[Any] = []
        _seen_result_hashes: set = set()
        # 多信号 runaway 守卫（2026-12-18）：result/ABAB/same-error/no-progress
        # 软提醒；是既有 B2 复读守卫（单签名计数）的补充，不新增硬阻断。
        _runaway_guard = RunawayGuard.from_env()
        # 待注入的软提醒（评审 L3：确定进入本轮 LLM 调用前再落盘 —— 预算
        # break / 中断路径不会把从未发送的 system 消息残留在 messages 里）。
        _pending_runaway_nudges: List[str] = []
        _auto_extensions = 0
        _manual_extensions = 0
        _auto_continue = False
        _final_step_granted = False
        _budget_stop_reason: Optional[str] = None
        _iter_message_start: Optional[int] = None
        # Task 8 (M5): 最近一条工具结果携带的截图附件。data URL 可能超过
        # 单结果 100KB 上限，不能靠截断后的消息内容回读，故用旁路字段。
        self._pending_tool_image_feedback: Optional[Dict[str, str]] = None

        try:
            for i in range(_loop_hard_cap):
                # 2026-10-31 动态迭代预算: 先结算上一步，再判断是否到达检查点。
                # 从 messages 增量推导 StepRecord，避免改动所有工具分支。
                if _iter_message_start is not None:
                    _step_record = build_step_record(
                        i - 1,
                        messages[_iter_message_start :],
                        _seen_result_hashes,
                    )
                    _step_history.append(_step_record)
                    # 多信号 runaway 守卫：首次命中每类信号注入一次 system
                    # 软提醒（不硬阻断；硬拦截仍归 B2 repeat_hard）。
                    for _verdict in _runaway_guard.record_step(_step_record):
                        logger.warning(
                            "runaway guard: %s — %s",
                            _verdict.signal,
                            _verdict.detail,
                        )
                        _pending_runaway_nudges.append(_verdict.nudge)
                if i >= effective_max_iterations:
                    _audit = audit_window(
                        _step_history[-_budget_config.window :], _budget_config
                    )
                    _plan = plan_ceiling(
                        current_budget=int(effective_max_iterations),
                        dynamic_active=_dynamic_budget_active,
                        config=_budget_config,
                        audit=_audit,
                        auto_extensions=_auto_extensions,
                        final_step_granted=_final_step_granted,
                        force_extend=_auto_continue,
                        ask_available=get_question_gate() is not None,
                    )
                    if _plan.action == "extend":
                        _previous_budget = int(effective_max_iterations)
                        effective_max_iterations = _plan.next_budget
                        _auto_extensions += 1
                        _final_step_granted = False
                        _info = build_budget_info(
                            level=_budget_level,
                            previous_budget=_previous_budget,
                            next_budget=effective_max_iterations,
                            extensions=_auto_extensions + _manual_extensions,
                            audit=_audit,
                        )
                        _info["action"] = (
                            "auto_extend" if _plan.automatic else "extend"
                        )
                        yield AgentEvent(
                            state=AgentState.ITERATION_CHECKPOINT,
                            iteration=i,
                            agent_id=self.agent_id,
                            budget_info=_info,
                        )
                    elif _plan.action == "final_step":
                        # 判定轮：本步照常执行，但先提醒模型收尾；若直接给出
                        # 最终答案则走既有 DONE 路径，不再误报「达到上限」。
                        _final_step_granted = True
                        logger.info(
                            "迭代预算用尽，发放判定轮 (iteration=%s, reason=%s)",
                            i,
                            _plan.reason,
                        )
                        messages.append(
                            {"role": "system", "content": FINAL_STEP_NOTICE}
                        )
                    elif _plan.action == "ask_user":
                        # 2026-11-01 P1 / 2026-11-05 M3: 交互式「继续 / 自动
                        # 继续 / 停止」。闸口不可用时 plan_ceiling 已落回
                        # STOP，不会挂起子代理 / 无人值守运行。
                        _payload = build_ceiling_question(
                            int(effective_max_iterations),
                            _plan.next_budget,
                            _plan.reason,
                        )
                        _question = QuestionRequest.create(
                            question=_payload["question"],
                            options=_payload["options"],
                            header=_payload["header"],
                        )
                        yield AgentEvent(
                            state=AgentState.ASK_USER_QUESTION,
                            iteration=i,
                            agent_id=self.agent_id,
                            user_question=_question.to_dict(),
                        )
                        _answer = await self._await_question_answer(_question)
                        _choice = parse_ceiling_answer(_answer.answers)
                        if _choice == "stop":
                            _budget_stop_reason = "user_stopped"
                            break
                        _previous_budget = int(effective_max_iterations)
                        effective_max_iterations = _plan.next_budget
                        _manual_extensions += 1
                        _final_step_granted = False
                        if _choice == "auto":
                            _auto_continue = True
                        _info = build_budget_info(
                            level=_budget_level,
                            previous_budget=_previous_budget,
                            next_budget=effective_max_iterations,
                            extensions=_auto_extensions + _manual_extensions,
                            audit=_audit,
                        )
                        _info["action"] = (
                            "auto_extend" if _choice == "auto" else "user_extend"
                        )
                        yield AgentEvent(
                            state=AgentState.ITERATION_CHECKPOINT,
                            iteration=i,
                            agent_id=self.agent_id,
                            budget_info=_info,
                        )
                    else:
                        _budget_stop_reason = _plan.reason
                        break
                # M2.5: 暂停闸门 —— 迭代边界等待恢复信号；暂停期间不发起
                # LLM 调用、不执行工具。与中断竞争：暂停中被中断则立即
                # 落到下方统一中断处理（FAILED）。
                if self._pause_state is not None and getattr(
                    self._pause_state, "paused", False
                ):
                    logger.info("run_loop 迭代 %s 暂停，等待恢复/中断", i)
                    _resume_waiter = asyncio.ensure_future(
                        self._pause_state.wait_if_paused()
                    )
                    _stop_waiter = (
                        asyncio.ensure_future(self._interrupt_event.wait())
                        if self._interrupt_event is not None
                        else None
                    )
                    try:
                        _pause_waiters = [_resume_waiter]
                        if _stop_waiter is not None:
                            _pause_waiters.append(_stop_waiter)
                        await asyncio.wait(
                            _pause_waiters, return_when=asyncio.FIRST_COMPLETED
                        )
                    finally:
                        _resume_waiter.cancel()
                        if _stop_waiter is not None:
                            _stop_waiter.cancel()
                    if not (
                        self._interrupt_event is not None
                        and self._interrupt_event.is_set()
                    ):
                        logger.info("run_loop 迭代 %s 恢复执行", i)

                # P0-1 (2026-08-20): 中断检查 —— 每轮迭代顶部消费一次中断信号（one-shot）。
                # 此前 interrupt() 只置标志位、is_interrupted() 零调用者，run_loop 从不读，
                # 中断请求完全无效。现在最迟在下一轮迭代开头终止：发 FAILED 事件，
                # 前端 chatStream 收到 failed 走 onError + onDone 正常收尾。
                if self.is_interrupted():
                    self.reset_interrupt()
                    logger.info("run_loop 被用户中断 (iteration %s)", i)
                    yield AgentEvent(
                        state=AgentState.FAILED,
                        iteration=i,
                        error="interrupted by user",
                        agent_id=self.agent_id,
                    )
                    return

                # RT5: 迭代边界排空 steering —— 用户运行中补充的指示以
                # user 消息进入本轮 LLM 调用（与编排链 O1 边界投递同语义）。
                # 2026-11-07: 排空后落库并推送 STEER_CONSUMED，前端据此把
                # 输入框上方的暂存 chip 移除（按 id 与撤回竞态去重）。
                _steer_items = self._drain_pending_user_messages()
                if _steer_items:
                    messages.extend(
                        {"role": "user", "content": f"【用户补充】{item['text']}"}
                        for item in _steer_items
                    )
                    self._persist_consumed_steers(_steer_items, session_id)
                    yield AgentEvent(
                        state=AgentState.STEER_CONSUMED,
                        iteration=i,
                        agent_id=self.agent_id,
                        steer_info={"ids": [item["id"] for item in _steer_items]},
                    )
                    logger.info(
                        "run_loop 迭代 %s 注入 %d 条用户补充消息", i, len(_steer_items)
                    )

                # M2: 迭代边界排空后台子代理通知 —— 以 user 消息进入本轮
                # LLM 上下文；不落库、不发 STEER_CONSUMED。
                _system_notes = self._drain_pending_system_notes()
                if _system_notes:
                    messages.extend(
                        {"role": "user", "content": note} for note in _system_notes
                    )
                    logger.info(
                        "run_loop 迭代 %s 注入 %d 条后台子代理通知",
                        i,
                        len(_system_notes),
                    )

                # Task 8 (M5): 临时视觉反馈不得进入压缩输入 —— 压缩前先移除。
                self._clear_tool_image_feedback(messages)
                # RT2 (round7) + 2026-09-28 双层压缩: 迭代边界高水位预防 ——
                # ContextPipeline 编排（micro → first_aid 保结构级联，
                # 见 _compact_if_over_budget）。
                # 阈值按模型实际窗口派生；env SAGE_RUN_CTX_BUDGET_TOKENS=0 关闭。
                _compact_failures = self._compact_if_over_budget(
                    messages,
                    i,
                    _compact_failures,
                    provider_prompt_tokens=_last_prompt_tokens,
                    usage_anchor=_usage_anchor,
                )

                # Task 8 (M5): 压缩后、记录本轮消息起点前注入临时视觉/OCR
                # 反馈（下一轮迭代开头按标记移除，不落持久化历史）。
                await self._maybe_attach_tool_image_feedback(messages)

                # 多信号 runaway 守卫软提醒（评审 L3）：确定进入本轮 LLM
                # 调用前注入（预算 break / 中断 / 暂停路径不会残留未发消息）。
                if _pending_runaway_nudges:
                    messages.extend(
                        {"role": "system", "content": _nudge}
                        for _nudge in _pending_runaway_nudges
                    )
                    _pending_runaway_nudges.clear()

                # 动态预算: 记录本轮消息起点（steering/压缩之后），下一轮顶部
                # 用 messages[_iter_message_start:] 生成本 step 的进度快照。
                _iter_message_start = len(messages)
                yield AgentEvent(state=AgentState.THINKING, iteration=i, agent_id=self.agent_id)

                # Pass available tools to LLM so it can call them
                available_tools = self.get_available_tools()

                # L2 真流式 (对标增强第二轮, docs/plans/2026-09-06-parity-round2):
                # THINKING 段优先走流式 tool-calling —— 内容增量以 CONTENT_DELTA
                # 事件实时下发（前端 appendContent 既有契约），工具调用增量在
                # 流内聚合。流式不可用（上游不支持 stream+tools / stream_options,
                # 或首个增量前请求失败）时自动回退非流式 chat(),行为与旧版完全
                # 一致;首个增量之后失败无法安全重放,按原错误面终止。
                response: Optional[LLMResponse] = None
                # RT2 (round7): 溢出急救环 —— CONTEXT_OVERFLOW 时就地机械压缩
                # messages 后重试（最多 _MAX_FIRST_AID_ATTEMPTS 次：常规 → 激进），
                # 仍溢出按原错误面终止。重试对生成端透明：压缩标记直接嵌在被截断
                # 的消息里，模型可自察上下文被治理过。
                _first_aid_attempts = 0
                # P2-A: 媒体剥离档（第 0 档）尝试计数
                _media_strip_attempts = 0
                # v2: 溢出恢复（第三级）尝试计数
                _overflow_recovery_attempts = 0
                # 2026-11-03: 提到 while 外层 —— 流式→非流式回退时也要能看到
                # 已经下发过哪些 reasoning 增量，避免整段 reasoning 被重复发送。
                stream_reasoning_parts: List[str] = []
                # 2026-11-03: 最近一次 retry_info —— "请求在途"事件沿用其错误
                # 类型/消息，前端据 phase 区分退避倒计时与在途等待。
                last_retry_info: Optional[Dict[str, Any]] = None
                while True:
                    # P1-B: 记录本次尝试的请求摘要；急救/恢复若没有改变 payload，
                    # 重试必然复现同一溢出错误（opencode/openclaw 的字节相同拒绝）。
                    _attempt_digest = request_digest(messages, available_tools)
                    try:
                        if self._should_stream(self.llm_client):
                            saw_content_delta = False
                            # P2-O: 已下发过工具参数增量 —— 同 content_delta 语义，
                            # 之后的流失败不可回退非流式重放（草稿会重复/失败残留）。
                            saw_tool_delta = False
                            try:
                                async for evt_kind, payload in self.llm_client.chat_stream_events(
                                    messages, tools=available_tools or None
                                ):
                                    if evt_kind == "content_delta":
                                        saw_content_delta = True
                                        yield AgentEvent(
                                            state=AgentState.CONTENT_DELTA,
                                            iteration=i,
                                            content=payload,
                                            agent_id=self.agent_id,
                                        )
                                    elif evt_kind == "reasoning_delta":
                                        # 2026-11-02: 即时下发思考增量。此前只
                                        # 累积到流收尾统一发一条 REASONING,前端
                                        # 要等正文出完才看到思考过程。producer
                                        # 对该状态直通,不再二次切块。
                                        stream_reasoning_parts.append(payload)
                                        yield AgentEvent(
                                            state=AgentState.REASONING_DELTA,
                                            iteration=i,
                                            reasoning=payload,
                                            agent_id=self.agent_id,
                                        )
                                    elif evt_kind == "tool_call_delta":
                                        # 2026-12-15 (P2-O): 工具参数增量。ACTING
                                        # 之前实时下发，前端渲染草稿工具卡
                                        #（参数逐字追加）；payload 为
                                        # {index, id, name, arguments_delta}。
                                        saw_tool_delta = True
                                        yield AgentEvent(
                                            state=AgentState.TOOL_CALL_DELTA,
                                            iteration=i,
                                            tool_call_delta=payload,
                                            agent_id=self.agent_id,
                                        )
                                    elif evt_kind == "retry":
                                        # 2026-10-13: LLM 请求重试事件。转成
                                        # AgentEvent(RETRY) 让前端实时显示重试
                                        # 状态 —— 此前退避等待完全不可见。
                                        last_retry_info = _retry_info_from_event(payload)
                                        yield AgentEvent(
                                            state=AgentState.RETRY,
                                            iteration=i,
                                            retry_info=last_retry_info,
                                            agent_id=self.agent_id,
                                        )
                                    elif evt_kind == "retry_attempt_started":
                                        # 2026-11-03: 退避结束、请求已发出。前端
                                        # 从"Ns 后重试"切换到"重试请求进行中 ·
                                        # 已等待 Ns"，覆盖上游静默期。
                                        yield AgentEvent(
                                            state=AgentState.RETRY,
                                            iteration=i,
                                            retry_info=_retry_started_info_from_event(
                                                payload, last_retry_info
                                            ),
                                            agent_id=self.agent_id,
                                        )
                                    elif evt_kind == "failover":
                                        # 2026-11-26: 端点故障转移。复用 RETRY
                                        # 状态通道下发 retry_info.kind=failover。
                                        yield AgentEvent(
                                            state=AgentState.RETRY,
                                            iteration=i,
                                            retry_info=_failover_retry_info(payload),
                                            agent_id=self.agent_id,
                                        )
                                    elif evt_kind == "heartbeat":
                                        # 2026-10-26: 重试退避等待期间 llm_client
                                        # 每 5s 发一次心跳。转发给前端喂 watchdog,
                                        # 防止长退避(30s)期间 watchdog 误杀流。
                                        yield AgentEvent(
                                            state=AgentState.HEARTBEAT,
                                            iteration=i,
                                            agent_id=self.agent_id,
                                        )
                                    elif evt_kind == "response":
                                        response = payload
                            except LLMError as stream_err:
                                if saw_content_delta or saw_tool_delta:
                                    # RT2: 首个增量之后失败无法安全重放（重试会重复
                                    # 下发内容/草稿参数）——打标记让外层急救环跳过
                                    # 本次溢出重试。P2-O：工具增量同 content 增量。
                                    stream_err._saw_content_delta = True  # type: ignore[attr-defined]
                                    raise
                                logger.warning(
                                    "流式 LLM 调用失败(首个增量前),回退非流式: %s", stream_err
                                )
                                # 标记该 client 实例,本次 run_loop 后续迭代直接走非流式
                                with contextlib.suppress(AttributeError):  # 测试替身可能没有该属性
                                    self.llm_client.stream_unsupported = True
                                response = None
                            if response is not None:
                                # 已即时下发过 reasoning_delta 就不再整段重发
                                #（否则前端会把同一段思考再追加一遍）。仅在上游
                                # 只把 reasoning 放在 response 里、不发 delta 时兜底。
                                _fallback_reasoning = (
                                    getattr(response, "reasoning_content", None) or ""
                                )
                                if not stream_reasoning_parts and _fallback_reasoning:
                                    yield AgentEvent(
                                        state=AgentState.REASONING,
                                        iteration=i,
                                        reasoning=_fallback_reasoning,
                                        agent_id=self.agent_id,
                                    )
                        if response is None:
                            # 非流式回退路径：chat() 是单次 await，回调里无法
                            # yield（会打断协程），因此先把重试事件暂存；无论
                            # 成功还是最终失败，都要在返回/抛出前补发——否则
                            # "重试耗尽后失败"的会话完全看不到重试发生过。
                            pending_retries: List[RetryEvent] = []
                            # 2026-11-26: 端点切换事件同样先暂存，成功/失败前补发。
                            pending_failovers: List[FailoverEvent] = []
                            chat_kwargs: Dict[str, Any] = {
                                "retry_callback": pending_retries.append,
                                "failover_callback": pending_failovers.append,
                            }
                            try:
                                try:
                                    response = await self.llm_client.chat(
                                        messages,
                                        tools=available_tools or None,
                                        **chat_kwargs,
                                    )
                                except TypeError as type_exc:
                                    # 兼容仅实现旧签名的测试替身/注入客户端：
                                    # 参数绑定阶段即抛错，去掉新 kwarg 重试一次。
                                    if (
                                        "failover_callback" not in str(type_exc)
                                        or "failover_callback" not in chat_kwargs
                                    ):
                                        raise
                                    chat_kwargs.pop("failover_callback")
                                    response = await self.llm_client.chat(
                                        messages,
                                        tools=available_tools or None,
                                        **chat_kwargs,
                                    )
                            except LLMError:
                                for retry_evt in _retry_events_to_agent_events(
                                    pending_retries, i, self.agent_id
                                ):
                                    yield retry_evt
                                for fov in pending_failovers:
                                    yield AgentEvent(
                                        state=AgentState.RETRY,
                                        iteration=i,
                                        retry_info=_failover_retry_info(fov),
                                        agent_id=self.agent_id,
                                    )
                                raise
                            for retry_evt in _retry_events_to_agent_events(
                                pending_retries, i, self.agent_id
                            ):
                                yield retry_evt
                            for fov in pending_failovers:
                                yield AgentEvent(
                                    state=AgentState.RETRY,
                                    iteration=i,
                                    retry_info=_failover_retry_info(fov),
                                    agent_id=self.agent_id,
                                )
                            # 如果 LLM 返回了 reasoning_content，yield REASONING 事件
                            # 这允许前端展示 LLM 的思考/推理过程。
                            # 2026-11-03: 若流式阶段已下发过增量（首个 content
                            # 增量前失败 → 回退 chat()），此处整段重发会让前端
                            # 追加两遍、落库的 reasoning_content 也翻倍。
                            if response.reasoning_content and not stream_reasoning_parts:
                                yield AgentEvent(
                                    state=AgentState.REASONING,
                                    iteration=i,
                                    reasoning=response.reasoning_content,
                                    agent_id=self.agent_id,
                                )
                        break
                    except LLMError as overflow_err:
                        if (
                            overflow_err.type is LLMErrorType.CONTEXT_OVERFLOW
                            and not getattr(overflow_err, "_saw_content_delta", False)
                        ):
                            # P2-A: 急救第 0 档 —— 先剥离媒体块（保留全部文本）。
                            # 媒体是请求体量的重量级消耗，剥离通常一次即可恢复；
                            # 每轮最多一次，digest 守卫保证不空重试。
                            if (
                                _media_strip_attempts < _MAX_MEDIA_STRIP_ATTEMPTS
                                and contains_media(messages)
                            ):
                                _media_strip_attempts += 1
                                messages[:] = strip_media_for_retry(messages)
                                if (
                                    request_digest(messages, available_tools)
                                    != _attempt_digest
                                ):
                                    logger.warning(
                                        "run_loop 上下文溢出，先剥离媒体块后重试"
                                        " (iteration %s)",
                                        i,
                                    )
                                    continue
                            if _first_aid_attempts < _MAX_FIRST_AID_ATTEMPTS:
                                _first_aid_attempts += 1
                                _keep_recent = first_aid_keep_recent(_first_aid_attempts)
                                _before, _after = first_aid_compact(
                                    messages, keep_recent=_keep_recent
                                )
                                # P1-12: 急救截断丢弃了工具结果原文，read_file
                                # 去重状态必须重置，避免后续 stub 指向已截断内容。
                                self._reset_read_dedup()
                                logger.warning(
                                    "run_loop 上下文溢出，第 %d 次急救压缩后重试："
                                    "估算 token %d → %d (iteration %s)",
                                    _first_aid_attempts,
                                    _before,
                                    _after,
                                    i,
                                )
                                if request_digest(messages, available_tools) == _attempt_digest:
                                    logger.warning(
                                        "run_loop 急救压缩未改变请求 payload，停止重试"
                                    )
                                    raise
                                continue
                            # v2 第三级：溢出恢复（激进剪枝 + shadow 最旧消息）
                            if (
                                _overflow_recovery_attempts
                                < _MAX_OVERFLOW_RECOVERY_ATTEMPTS
                            ):
                                _overflow_recovery_attempts += 1
                                _ov_report = self._overflow_recover(messages)
                                # P1-12: shadow/激进剪枝丢弃了原文，重置去重状态。
                                self._reset_read_dedup()
                                logger.warning(
                                    "run_loop 上下文溢出，溢出恢复后重试："
                                    "shadow %d 条消息，估算 token → %d，"
                                    "压力 %.2f (iteration %s)",
                                    _ov_report["shadowed_messages"],
                                    _ov_report["final_tokens"],
                                    _ov_report["pressure_after"],
                                    i,
                                )
                                if request_digest(messages, available_tools) == _attempt_digest:
                                    logger.warning(
                                        "run_loop 溢出恢复未改变请求 payload，停止重试"
                                    )
                                    raise
                                continue
                        raise

                # v7 P0-4a: provider 实报 usage —— 下一轮压缩判定用它识别静默
                # 溢出（本地估算偏小但 provider 输入已接近/超过窗口）。
                _last_prompt_tokens = usage_prompt_tokens(
                    getattr(response, "usage", None)
                )
                # P0: 捕获本次成功响应的 provider usage，作为下次迭代压缩门控
                # 的锚点（完整请求口径，含 system/tools）。
                if response is not None:
                    _usage_anchor.capture(
                        messages,
                        response.usage,
                        model_key=self._anchor_model_key(),
                    )
                    # P2-B: 记录本次响应的缓存证据（proven/cold/assumed）。
                    # P2-G: 携带路由键 —— 端点/模型切换时重置证据。
                    self._cache_clock.observe(
                        response.usage,
                        now_monotonic=time.monotonic(),
                        route_key=self._cache_route_key(),
                    )

                # B1 空响应守卫: 模型既无工具调用又返回空白内容时, 注入 system
                # 提示后重试（最多 empty_response_max 次, <=0 = 关闭保持旧行为）;
                # 耗尽后 DONE + 兜底文案（不 FAILED, 前端有可见反馈而非报错）。
                # 流式路径安全: 空响应本就无 CONTENT_DELTA 下发, 重试不会重复输出。
                # 2026-10-23 修复: 有效响应（有 tool_calls 或 content）时重置计数器,
                # 只统计连续空响应次数, 避免间歇性空响应误触发兜底。
                if response.tool_calls or (response.content or "").strip():
                    # 有效响应 — 重置空响应计数器
                    empty_response_retries = 0
                elif empty_response_max > 0:
                    # 空响应 — 递增计数器并重试
                    if empty_response_retries < empty_response_max:
                        empty_response_retries += 1
                        logger.warning(
                            "run_loop 检测到空响应 (iteration %s)，注入提示后重试 (%d/%d)",
                            i,
                            empty_response_retries,
                            empty_response_max,
                        )
                        messages.append(
                            {
                                "role": "system",
                                "content": EMPTY_RESPONSE_SYSTEM_PROMPT,
                            }
                        )
                        continue
                    logger.warning(
                        "run_loop 空响应重试耗尽 (%d 次)，以兜底文案结束", empty_response_max
                    )
                    fallback = EMPTY_RESPONSE_FALLBACK_TEXT
                    messages.append({"role": "assistant", "content": fallback})
                    yield AgentEvent(
                        state=AgentState.DONE,
                        iteration=i,
                        content=fallback,
                        agent_id=self.agent_id,
                    )
                    return

                if not response.tool_calls:
                    messages.append(
                        {
                            "role": "assistant",
                            "content": response.content,
                        }
                    )
                    # P2-K: 收尾闸门 —— 本 run 用过 todo_write 且清单仍有
                    # 未完成项时，注入一次 system 提醒并继续（每 run 至多
                    # 一次，不硬阻断；SAGE_TODO_GATE=0 关闭；异常放行）。
                    if "todo_write" in _tools_used_names and not _todo_gate_nudged:
                        try:
                            from backend.chat.todo_context import (
                                build_todo_gate_reminder,
                            )

                            _todo_reminder = build_todo_gate_reminder(session_id)
                        except Exception:  # noqa: BLE001 — 闸门是增强
                            _todo_reminder = None
                        if _todo_reminder:
                            _todo_gate_nudged = True
                            logger.info(
                                "run_loop 完成闸门：todo 仍有未完成项，"
                                "注入提醒继续 (iteration %s)",
                                i,
                            )
                            messages.append(
                                {"role": "system", "content": _todo_reminder}
                            )
                            continue
                    # P2-V: 收尾验证闸门 —— 最后一次代码编辑之后缺少新鲜验证
                    # 证据时注入一次 system 提醒并继续（每 run 至多一次，
                    # 不硬阻断；SAGE_VERIFY_ON_STOP=0 关闭；prose 编辑不触发；
                    # 异常放行）。
                    if not _verify_gate_nudged:
                        try:
                            from backend.chat.verification_evidence import (
                                analyze_messages,
                                build_verify_gate_reminder,
                            )

                            _verify_reminder = build_verify_gate_reminder(
                                analyze_messages(messages)
                            )
                        except Exception:  # noqa: BLE001 — 闸门是增强
                            _verify_reminder = None
                        if _verify_reminder:
                            _verify_gate_nudged = True
                            logger.info(
                                "run_loop 验证闸门：代码编辑后缺少新鲜验证证据，"
                                "注入提醒继续 (iteration %s)",
                                i,
                            )
                            messages.append(
                                {"role": "system", "content": _verify_reminder}
                            )
                            continue
                    # P2（2026-12-18）: 可选 tool-less 完成 verifier 闸门 ——
                    # 独立审计判定高置信未完成时注入一次 system 提醒并继续
                    # （每 run 至多一次，不硬阻断；默认关；异常放行）。
                    if not _completion_verifier_nudged:
                        try:
                            from backend.chat.completion_verifier import (
                                build_completion_verifier_reminder,
                            )

                            _completion_reminder = (
                                await build_completion_verifier_reminder(messages)
                            )
                        except Exception:  # noqa: BLE001 — 闸门是增强
                            _completion_reminder = None
                        if _completion_reminder:
                            _completion_verifier_nudged = True
                            logger.info(
                                "run_loop 完成度 verifier：判定未完成，"
                                "注入提醒继续 (iteration %s)",
                                i,
                            )
                            messages.append(
                                {
                                    "role": "system",
                                    "content": _completion_reminder,
                                }
                            )
                            continue
                    # M1: Background Review 复杂回合入队（对齐 hex ChatService 行为）。
                    # 阈值与 hex 一致:工具调用数 >= REVIEW_ENQUEUE_TOOL_CALL_THRESHOLD(2)
                    # 且本轮未只围绕技能/学习工具;失败保持 best-effort 静默降级,
                    # 绝不阻塞主对话 DONE 路径。ReviewQueue 自身 worker 调用
                    # ReviewService 做 LLM 初筛,决定是否真正生成 SkillDraft。
                    if (
                        session_id
                        and tool_calls_used >= 2
                        and (_tools_used_names - _REVIEW_SKIP_TOOL_NAMES)
                    ):
                        try:
                            from backend.skills.review_queue import get_review_queue

                            _tool_calls_serialized = [
                                {"name": tc.name, "args": tc.args}
                                for tc in (response.tool_calls or [])
                            ]
                            get_review_queue().enqueue(
                                trigger_type="complex_turn",
                                session_id=session_id,
                                context={
                                    "tool_calls": _tool_calls_serialized,
                                    "tool_call_count": tool_calls_used,
                                    "threshold": 4,  # SKILL_NUDGE_TOOL_CALL_THRESHOLD 对齐
                                    "needs_screening": tool_calls_used < 4,
                                    "api_mode": "legacy",
                                },
                            )
                        except Exception as exc:  # noqa: BLE001 — best-effort
                            logger.debug(
                                "Background Review 入队失败 (legacy 路径): %s", exc
                            )
                    yield AgentEvent(
                        state=AgentState.DONE,
                        iteration=i,
                        content=response.content,
                        agent_id=self.agent_id,
                        finish_reason=getattr(response, "finish_reason", None),
                        generation_stats=AgentEvent.generation_stats_from(response),
                    )
                    return

                # B2 复读计数: 统计本次响应中各工具调用签名的累计出现次数。
                # 达软限（且未提醒过）注入 system 提醒 —— 提醒在 assistant
                # 工具调用消息**之前**落盘, 工具结果仍直接跟随其 assistant
                # 消息, 不违反 OpenAI 兼容端点的消息次序约束。
                nudge_needed = False
                for tc_sig_target in response.tool_calls:
                    sig = _tool_signature(tc_sig_target)
                    tool_sig_counts[sig] = tool_sig_counts.get(sig, 0) + 1
                    if (
                        repeat_soft > 0
                        and tool_sig_counts[sig] >= repeat_soft
                        and sig not in repeat_nudged
                    ):
                        repeat_nudged.add(sig)
                        nudge_needed = True
                if nudge_needed:
                    messages.append(
                        {
                            "role": "system",
                            "content": "检测到对相同工具以相同参数的重复调用。若结果"
                            "不符合预期，请调整参数、换用其他工具，或基于已有信息"
                            "直接作答；重复调用将被拦截。",
                        }
                    )

                messages.append(
                    {
                        "role": "assistant",
                        "content": response.content or "",
                        "tool_calls": [
                            {
                                "id": tc.id,
                                "type": "function",
                                "function": {
                                    "name": tc.name,
                                    "arguments": tc.arguments,
                                },
                            }
                            for tc in response.tool_calls
                        ],
                    }
                )

                # 审查加固: 钩子配置每轮 LLM 响应只加载一次 (原实现每个
                # tool call 都读一次 settings + 校验, 并行工具批次下 N 倍浪费)
                m6_hooks = self._load_m6_hooks()

                # ===== B2 分组调度 BEGIN（并发池 + 串行屏障，L6 全批并行为其特例）=====
                execution_groups = self._plan_execution_groups(
                    response.tool_calls, enforcer, m6_hooks, tool_calls_used
                )
                for group_kind, group_tcs in execution_groups:
                    if group_kind == "pool":
                        # ===== B2 并发池分支（源自 L6 全批并行，组内零副作用） =====
                        # 全只读/免审/无钩子的批次并发执行 —— 多文件读/多搜索场景
                        # 耗时从串行叠加降为最慢单工具。事件与消息仍按原顺序产出,
                        # 对 LLM 与前端完全透明。不满足池条件即被规划器切成串行屏障。
                        tool_calls_used += len(group_tcs)
                        with contextlib.suppress(Exception):
                            _tools_used_names.update(tc.name for tc in group_tcs)

                        def _run_one(tc: Any) -> Tuple[str, bool]:
                            try:
                                args_p = json.loads(tc.arguments) if isinstance(tc.arguments, str) else tc.arguments
                                tool_p = self.tool_registry.get(tc.name)
                                if tool_p is None:
                                    return f"[错误] 工具不存在: {tc.name}", True
                                result_p = tool_p.execute(**args_p)
                                if hasattr(result_p, "success") and hasattr(result_p, "content"):
                                    if result_p.success:
                                        value = (
                                            result_p.output
                                            if isinstance(result_p, ToolResult)
                                            and result_p.output is not None
                                            else result_p.content
                                        )
                                        return json.dumps(value, ensure_ascii=False), False
                                    # error 规范化: str 直通, None 退化为默认文案, 其他类型 JSON 序列化
                                    err_value = result_p.error
                                    normalized = (
                                        err_value
                                        if isinstance(err_value, str)
                                        else (
                                            "工具执行失败"
                                            if err_value is None
                                            else json.dumps(
                                                err_value, ensure_ascii=False, default=_json_default
                                            )
                                        )
                                    )
                                    return (normalized or "工具执行失败"), True
                                return json.dumps(result_p, ensure_ascii=False, default=_json_default), False
                            except Exception as exc:  # noqa: BLE001
                                logger.error(f"并行工具执行失败: {tc.name}, error: {exc}")
                                return f"[工具错误] {exc}", True

                        for tc_p in group_tcs:
                            yield AgentEvent(
                                state=AgentState.ACTING,
                                iteration=i,
                                tool_call=ToolCallRequest(
                                    id=tc_p.id,
                                    name=tc_p.name,
                                    arguments=json.loads(tc_p.arguments)
                                    if isinstance(tc_p.arguments, str)
                                    else tc_p.arguments,
                                ),
                                agent_id=self.agent_id,
                            )

                        # 切片 A': 并行批次接入中心超时（与 hex InprocToolAdapter 同
                        # policy.timeout_seconds / 同文案）—— 只读工具挂死不再拖死整轮。
                        # wait_for 取消的只是 executor future 包装，残留线程无法强杀，
                        # 但循环立即恢复；超时结果按错误观察事件落盘。
                        parallel_timeout = getattr(
                            self.tool_policy, "timeout_seconds", None
                        )

                        async def _run_one_with_timeout(tc_p, _timeout=parallel_timeout):
                            fut = py_compat.to_thread(_run_one, tc_p)
                            if _timeout and _timeout > 0:
                                try:
                                    return await asyncio.wait_for(fut, timeout=_timeout)
                                except TIMEOUT_EXCEPTIONS:
                                    logger.warning(
                                        "并行只读批次工具超时: %s（%ss）",
                                        tc_p.name,
                                        _timeout,
                                    )
                                    return (tool_timeout_message(_timeout), True)
                            return await fut

                        results_p = await asyncio.gather(

                            *(
                                _run_one_with_timeout(tc_p)
                                for tc_p in group_tcs
                            )
                        )

                        for tc_p, (content_p, err_p) in zip(group_tcs, results_p):  # noqa: B905 — py3.8 兼容(两侧等长)
                            args_p = json.loads(tc_p.arguments) if isinstance(tc_p.arguments, str) else tc_p.arguments
                            yield AgentEvent(
                                state=AgentState.OBSERVING,
                                iteration=i,
                                tool_call=ToolCallRequest(id=tc_p.id, name=tc_p.name, arguments=args_p),
                                tool_result=ToolCallResult(
                                    tool_call_id=tc_p.id, content=content_p, is_error=err_p
                                ),
                                agent_id=self.agent_id,
                            )
                            messages.append(
                                {
                                    "role": "tool",
                                    "tool_call_id": tc_p.id,
                                    "content": cap_result_for_context(content_p, tc_p.name),
                                }
                            )
                            # Phase 3: 钩子反馈注入 (并行路径)
                            parallel_outcome = await run_event_hooks(
                                m6_hooks,
                                "post_tool_use",
                                tc_p.name,
                                build_payload(
                                    "post_tool_use",
                                    tc_p.name,
                                    args_p,
                                    tool_output=content_p,
                                    is_error=err_p,
                                ),
                            )
                            if parallel_outcome.has_feedback:
                                severity_label = {
                                    "info": "提示",
                                    "warning": "警告",
                                    "error": "错误",
                                }.get(parallel_outcome.severity, "提示")
                                messages.append(
                                    {
                                        "role": "system",
                                        "content": (
                                            f"[钩子反馈·{severity_label}] "
                                            f"{parallel_outcome.additional_context}"
                                        ),
                                    }
                                )
                            # Phase 2: 工具失败 → error_occurred 钩子 (observe-only)
                            await self._maybe_fire_error_hook(
                                m6_hooks, tc_p.name, content_p, err_p
                            )
                        # 2026-09 step-by-step: 并行迭代边界，legacy_routes 收到后
                        # 把当前累加的 reasoning/tool_calls/content 快照成一条 assistant
                        # 消息，并重置累加器准备下一步。
                        yield AgentEvent(
                            state=AgentState.STEP_DONE,
                            iteration=i,
                            step_index=i,
                            agent_id=self.agent_id,
                        )
                        continue
                    if group_kind == "agents":
                        # ===== M2: 同轮多个 agent 调用并发（planner 已保证：
                        # 无钩子、权限免审、预算充足）。事件与工具消息仍按模型
                        # 顺序产出，对 LLM 与前端透明。 =====
                        tool_calls_used += len(group_tcs)
                        with contextlib.suppress(Exception):
                            _tools_used_names.update(tc.name for tc in group_tcs)

                        prepared_a: List[Tuple[Any, Any, Dict[str, Any]]] = []
                        for tc_a in group_tcs:
                            args_a = (
                                json.loads(tc_a.arguments)
                                if isinstance(tc_a.arguments, str)
                                else tc_a.arguments
                            )
                            tool_a = self.tool_registry.get(tc_a.name)
                            if tool_a is None:
                                missing_content = f"[错误] 工具不存在: {tc_a.name}"
                                yield AgentEvent(
                                    state=AgentState.OBSERVING,
                                    iteration=i,
                                    tool_call=ToolCallRequest(
                                        id=tc_a.id, name=tc_a.name, arguments={}
                                    ),
                                    tool_result=ToolCallResult(
                                        tool_call_id=tc_a.id,
                                        content=missing_content,
                                        is_error=True,
                                    ),
                                    agent_id=self.agent_id,
                                )
                                messages.append(
                                    {
                                        "role": "tool",
                                        "tool_call_id": tc_a.id,
                                        "content": missing_content,
                                    }
                                )
                                continue
                            yield AgentEvent(
                                state=AgentState.ACTING,
                                iteration=i,
                                tool_call=ToolCallRequest(
                                    id=tc_a.id, name=tc_a.name, arguments=args_a
                                ),
                                agent_id=self.agent_id,
                            )
                            prepared_a.append((tc_a, tool_a, args_a))

                        results_a = await asyncio.gather(
                            *(
                                self._await_tool_execution(
                                    tool_a, tc_a.name, args_a, tool_call_id=tc_a.id
                                )
                                for tc_a, tool_a, args_a in prepared_a
                            )
                        )

                        for (
                            tc_a,
                            _tool_a,
                            args_a,
                        ), (cancelled_a, result_a) in zip(  # noqa: B905 — py3.8 兼容(两侧等长)
                            prepared_a, results_a
                        ):
                            if cancelled_a:
                                content_a = "[中断] 工具执行被用户取消"
                                err_a = True
                            elif hasattr(result_a, "success") and hasattr(
                                result_a, "content"
                            ):
                                err_a = not result_a.success
                                if result_a.success:
                                    output_a = (
                                        result_a.output
                                        if isinstance(result_a, ToolResult)
                                        and result_a.output is not None
                                        else result_a.content
                                    )
                                    content_a = json.dumps(
                                        output_a,
                                        ensure_ascii=False,
                                        default=_json_default,
                                    )
                                else:
                                    raw_err_a = result_a.error
                                    if isinstance(raw_err_a, str):
                                        content_a = raw_err_a
                                    elif raw_err_a is None:
                                        content_a = "工具执行失败"
                                    else:
                                        content_a = json.dumps(
                                            raw_err_a,
                                            ensure_ascii=False,
                                            default=_json_default,
                                        )
                            else:
                                err_a = False
                                content_a = json.dumps(
                                    result_a,
                                    ensure_ascii=False,
                                    default=_json_default,
                                )
                            yield AgentEvent(
                                state=AgentState.OBSERVING,
                                iteration=i,
                                tool_call=ToolCallRequest(
                                    id=tc_a.id, name=tc_a.name, arguments=args_a
                                ),
                                tool_result=ToolCallResult(
                                    tool_call_id=tc_a.id,
                                    content=content_a,
                                    is_error=err_a,
                                ),
                                agent_id=self.agent_id,
                            )
                            messages.append(
                                {
                                    "role": "tool",
                                    "tool_call_id": tc_a.id,
                                    "content": cap_result_for_context(content_a, tc_a.name),
                                }
                            )
                            await self._maybe_fire_error_hook(
                                m6_hooks, tc_a.name, content_a, err_a
                            )
                        yield AgentEvent(
                            state=AgentState.STEP_DONE,
                            iteration=i,
                            step_index=i,
                            agent_id=self.agent_id,
                        )
                        continue
                    # 串行屏障：单元素组走既有全守卫串行管线（预算/复读/
                    # 参数校验/M6 钩子/审批流全部仅在串行路径生效）
                    for tc in group_tcs:
                        # L7 每-run 工具调用数守卫 (对标增强第二轮批次 B):
                        # ToolPolicy.max_tool_calls_per_run 此前只在 hex 路径生效,
                        # legacy run_loop 无刹车。超限时终止本次 run（与前端
                        # mapAgentErrorToText 的 "tool_budget_exceeded" 文案对齐）。
                        tool_calls_used += 1
                        with contextlib.suppress(Exception):
                            _tools_used_names.add(tc.name)
                        max_tool_calls = self._effective_max_tool_calls_per_run()
                        if tool_calls_used > max_tool_calls:
                            yield AgentEvent(
                                state=AgentState.FAILED,
                                iteration=i,
                                # 上限值随错误码一并下发，前端据此提示用户
                                # "该调到多少"，而不是只说"超预算了"。
                                error=f"tool_budget_exceeded (limit={max_tool_calls})",
                                agent_id=self.agent_id,
                            )
                            return

                        # B2 复读硬限拦截: 相同签名已达硬限时不执行, 返回合成错误
                        # tool result 引导模型换路（与参数解析失败同一事件面:
                        # 无 ACTING, 仅 OBSERVING is_error）。并行只读批次不拦截
                        # （零副作用且受 run 级工具预算约束）。
                        if repeat_hard > 0:
                            sig = _tool_signature(tc)
                            if tool_sig_counts.get(sig, 0) >= repeat_hard:
                                repeat_content = (
                                    f"[拦截] 工具 {tc.name} 以相同参数重复调用已达 "
                                    f"{repeat_hard} 次，已停止执行。请调整参数、换用"
                                    "其他工具，或基于已有信息直接回答。"
                                )
                                yield AgentEvent(
                                    state=AgentState.OBSERVING,
                                    iteration=i,
                                    tool_call=ToolCallRequest(
                                        id=tc.id, name=tc.name, arguments={}
                                    ),
                                    tool_result=ToolCallResult(
                                        tool_call_id=tc.id,
                                        content=repeat_content,
                                        is_error=True,
                                    ),
                                    agent_id=self.agent_id,
                                )
                                messages.append(
                                    {
                                        "role": "tool",
                                        "tool_call_id": tc.id,
                                        "content": repeat_content,
                                    }
                                )
                                continue

                        # L7: 参数解析失败回传 LLM——此前静默变 {}，LLM 无从得知
                        # 参数错了会原样重犯。现在作为 is_error 工具结果回传，LLM
                        # 可修正参数重试。不发 ACTING 事件（工具并未执行）。
                        try:
                            args = (
                                json.loads(tc.arguments)
                                if isinstance(tc.arguments, str)
                                else tc.arguments
                            )
                        except json.JSONDecodeError as parse_err:
                            parse_content = (
                                f"[参数错误] 工具 {tc.name} 的 arguments 不是合法 JSON: {parse_err}。"
                                "请修正参数后重新调用。"
                            )
                            yield AgentEvent(
                                state=AgentState.OBSERVING,
                                iteration=i,
                                tool_call=ToolCallRequest(id=tc.id, name=tc.name, arguments={}),
                                tool_result=ToolCallResult(
                                    tool_call_id=tc.id,
                                    content=parse_content,
                                    is_error=True,
                                ),
                                agent_id=self.agent_id,
                            )
                            messages.append(
                                {
                                    "role": "tool",
                                    "tool_call_id": tc.id,
                                    "content": parse_content,
                                }
                            )
                            continue

                        # L7+: args 非 dict 防御——json.loads 成功但结果是 list/scalar
                        # 时，后续 tool.execute(**args) 会 TypeError。与 JSON 解析失败
                        # 同构处理：回传 is_error 工具结果，LLM 可修正重试。
                        if not isinstance(args, dict):
                            _type_content = (
                                f"[参数错误] 工具 {tc.name} 的 arguments 必须是对象(object)，"
                                f"实际为 {type(args).__name__}。请修正参数后重新调用。"
                            )
                            yield AgentEvent(
                                state=AgentState.OBSERVING,
                                iteration=i,
                                tool_call=ToolCallRequest(id=tc.id, name=tc.name, arguments={}),
                                tool_result=ToolCallResult(
                                    tool_call_id=tc.id,
                                    content=_type_content,
                                    is_error=True,
                                ),
                                agent_id=self.agent_id,
                            )
                            messages.append(
                                {
                                    "role": "tool",
                                    "tool_call_id": tc.id,
                                    "content": _type_content,
                                }
                            )
                            continue

                        # L8: required 参数存在性校验——工具执行前拦截缺失参数,
                        # 避免 Python TypeError 被 except Exception 捕获后变成不友好的
                        # [工具错误] execute() missing ... 消息。
                        # 与 hooks/runner.py:validate_modified_args 同构的轻量检查。
                        _schema_tool = self.tool_registry.get(tc.name)
                        if _schema_tool is not None and hasattr(_schema_tool, "schema"):
                            _schema_required = _schema_tool.schema.parameters.get("required", [])
                            if isinstance(_schema_required, list):
                                _missing = [k for k in _schema_required if k not in args]
                                if _missing:
                                    _missing_content = (
                                        f"[参数错误] 工具 {tc.name} 缺少必需参数: {_missing}。"
                                        "请提供这些参数后重新调用。"
                                    )
                                    yield AgentEvent(
                                        state=AgentState.OBSERVING,
                                        iteration=i,
                                        tool_call=ToolCallRequest(
                                            id=tc.id, name=tc.name, arguments=args
                                        ),
                                        tool_result=ToolCallResult(
                                            tool_call_id=tc.id,
                                            content=_missing_content,
                                            is_error=True,
                                        ),
                                        agent_id=self.agent_id,
                                    )
                                    messages.append(
                                        {
                                            "role": "tool",
                                            "tool_call_id": tc.id,
                                            "content": _missing_content,
                                        }
                                    )
                                    continue

                        # ===== M6 HOOKS BEGIN: pre_tool_use (deny/modify) =====
                        # 用户自定义钩子 (backend/hooks/)。Fail-open: 钩子故障
                        # 永不阻断循环, 仅显式 "deny" 拦截执行; "modify" 经 schema
                        # 再校验后替换参数。与 M1 enforcer 相互独立 — rebase 时
                        # 两个标记块都保留。
                        m6_pre = await run_event_hooks(
                            m6_hooks,
                            "pre_tool_use",
                            tc.name,
                            build_payload("pre_tool_use", tc.name, args),
                        )
                        if m6_pre.denied:
                            m6_deny_content = "hook 拒绝: {}".format(
                                m6_pre.reason or "denied by hook"
                            )
                            m6_deny_req = ToolCallRequest(id=tc.id, name=tc.name, arguments=args)
                            yield AgentEvent(
                                state=AgentState.ACTING,
                                iteration=i,
                                tool_call=m6_deny_req,
                                agent_id=self.agent_id,
                            )
                            yield AgentEvent(
                                state=AgentState.OBSERVING,
                                iteration=i,
                                tool_call=m6_deny_req,
                                tool_result=ToolCallResult(
                                    tool_call_id=tc.id,
                                    content=m6_deny_content,
                                    is_error=True,
                                ),
                                agent_id=self.agent_id,
                            )
                            messages.append(
                                {
                                    "role": "tool",
                                    "tool_call_id": tc.id,
                                    "content": m6_deny_content,
                                }
                            )
                            continue
                        if m6_pre.modified and m6_pre.updated_input is not None:
                            m6_tool = self.tool_registry.get(tc.name)
                            m6_params = m6_tool.schema.parameters if m6_tool else None
                            m6_err = validate_modified_args(m6_pre.updated_input, m6_params)
                            if m6_err is None:
                                args = m6_pre.updated_input
                            else:
                                logger.warning(
                                    "M6 hook modify ignored (schema re-validation failed): %s",
                                    m6_err,
                                )
                        # ===== M6 HOOKS END =====

                        tool_req = ToolCallRequest(id=tc.id, name=tc.name, arguments=args)
                        yield AgentEvent(
                            state=AgentState.ACTING,
                            iteration=i,
                            tool_call=tool_req,
                            agent_id=self.agent_id,
                        )

                        is_error = False
                        result_content = ""

                        # M2 part B: ask_user_question —— 分发前特判（与 M1 审批同构）。
                        # 校验参数 → 发 ASK_USER_QUESTION 事件 → await 提问闸口 →
                        # 把应答注入工具执行。超时 / 闸口缺失 → 空应答软结果，循环
                        # 永不挂起。该工具有意跳过权限执行器（READ 且零副作用，
                        # 避免与提问闸口双重卡点）——因此用户 deny 规则对其不生效。
                        ask_handled = False
                        if tc.name == ASK_USER_QUESTION_TOOL_NAME:
                            ask_handled = True
                            validation_error = validate_ask_user_args(args)
                            # 动态加载连续未应答上限（每次检查都读，支持运行时调整）
                            max_unanswered = _load_max_consecutive_unanswered()
                            if (
                                self._consecutive_unanswered
                                >= max_unanswered
                            ):
                                # 审查加固: 防 LLM 循环提问骚扰用户
                                result_content = (
                                    f"[错误] 已连续 {max_unanswered} "
                                    "次提问未获应答，停止提问，请直接推进任务"
                                )
                                is_error = True
                            elif validation_error is not None:
                                result_content = (
                                    f"[参数错误] ask_user_question: {validation_error}"
                                )
                                is_error = True
                            else:
                                # P2-X（2026-12-17）：timed 定时提问 —— 到期未答
                                # 先返回 pending 软结果继续；迟到回答登记补答。
                                timed_timeout = resolve_timed_timeout(args)
                                question_req = QuestionRequest.create(
                                    question=args["question"],
                                    options=args["options"],
                                    header=args.get("header"),
                                    multi_select=bool(args.get("multi_select", False)),
                                    timed=timed_timeout is not None,
                                    timeout_secs=timed_timeout,
                                )
                                yield AgentEvent(
                                    state=AgentState.ASK_USER_QUESTION,
                                    iteration=i,
                                    user_question=question_req.to_dict(),
                                    agent_id=self.agent_id,
                                )
                                q_answer = await self._await_question_answer(
                                    question_req, session_id=session_id
                                )
                                # gui 应答(含 Escape 空提交)清零; 超时/缺 gate 累加。
                                # P2-X：timed_out 是「到期先继续」的正常路径 ——
                                # 既不累加也不清零（不占连续未应答配额）。
                                if q_answer.answered_by == "gui":
                                    self._consecutive_unanswered = 0
                                elif q_answer.answered_by != "timed_out":
                                    self._consecutive_unanswered += 1
                                tool = self.tool_registry.get(tc.name)
                                if tool is None:
                                    result_content = f"[错误] 工具不存在: {tc.name}"
                                    is_error = True
                                else:
                                    # 注入应答前剔除同名键，防 LLM 原始参数与注入冲突
                                    injected_args = {
                                        k: v
                                        for k, v in args.items()
                                        if k not in ("answers", "custom")
                                    }
                                    q_kwargs: Dict[str, Any] = {
                                        "answers": list(q_answer.answers),
                                        "custom": q_answer.custom,
                                    }
                                    # 仅定时到期路径传 timed_out —— 旧路径调用
                                    # 形状逐字不变（窄签名测试桩兼容）。
                                    if q_answer.answered_by == "timed_out":
                                        q_kwargs["timed_out"] = True
                                    q_result = tool.execute(
                                        **injected_args, **q_kwargs
                                    )
                                    is_error = not q_result.success
                                    if q_result.success:
                                        result_content = str(q_result.content)
                                    else:
                                        result_content = q_result.error or "工具执行失败"

                        if not ask_handled:
                            # B1 (GT1, DSH 对标 R5): 分发前门控链抽离 —— profile 白名单
                            # → M1 enforcer → S3 自动放行台账（见 _pre_dispatch_gate）；
                            # 审批闸口含事件/异步语义仍留本循环，GT2 收。
                            decision, denial_content = self._pre_dispatch_gate(
                                tc, args, enforcer, session_id
                            )
                            # 用户显式批准的路径作用域：审批通过后注入，工具层
                            # ``_enforce_workspace`` 据此放行工作区外的写入。
                            approved_token = None
                            if denial_content:
                                result_content = denial_content
                                is_error = True
                            if decision.needs_approval:
                                # B1 (GT2, DSH 对标 R6): 审批闸口抽离 —— ask 阶段
                                # （PERMISSION_REQUEST 流式转发 + await 应答 → 决议）；
                                # 事件先于 await 产出，决议经 result box 返回。
                                gate_result: Dict[str, Any] = {}
                                async for _gate_ev in self._approval_gate(
                                    tc, args, decision, i, gate_result
                                ):
                                    yield _gate_ev
                                decision = gate_result["decision"]
                                approved_token = enter_approved_paths(tc.name, args, decision.allowed)

                            if not decision.allowed:
                                logger.info(
                                    "工具调用被权限执行器拒绝: tool=%s reason=%s", tc.name, decision.reason
                                )
                                result_content = f"权限拒绝: {decision.reason}"
                                is_error = True
                            else:
                                try:
                                    tool = self.tool_registry.get(tc.name)
                                    if tool is None:
                                        result_content = f"[错误] 工具不存在: {tc.name}"
                                        is_error = True
                                    else:
                                        # L12-lite: 可等待执行统一走中断竞争, 中断先到即取消
                                        # 当前工具、事件循环立即恢复。live-events P0:
                                        # dispatch_subagents 透传工具调用 ID（helper 内注入）
                                        # —— 子任务标 parent_tool_call_id, 前端挂到 Delegate 卡片。
                                        cancelled, result = await self._await_tool_execution(
                                            tool, tc.name, args, tool_call_id=tc.id
                                        )
                                        if cancelled:
                                            result_content = "[中断] 工具执行被用户取消"
                                            is_error = True
                                        elif hasattr(result, "success") and hasattr(result, "content"):
                                            is_error = not result.success
                                            if result.success:
                                                # ToolResult.output is the machine-readable
                                                # value (e.g. memory ID); retain content
                                                # fallback for legacy result objects.
                                                if isinstance(result, ToolResult):
                                                    output_value = (
                                                        result.output
                                                        if result.output is not None
                                                        else result.content
                                                    )
                                                else:
                                                    output_value = result.content
                                                # P1-1（2026-12-19）：结构化展示信封 —— 规范化后并入
                                                # 结果 JSON（dict 保留原顶层字段 + display 键；
                                                # 非 dict → {"content": ..., "display": ...}）。
                                                display = (
                                                    normalize_tool_display(result.display)
                                                    if isinstance(result, ToolResult)
                                                    else None
                                                )
                                                if display is not None:
                                                    if isinstance(output_value, dict):
                                                        result_content = json.dumps(
                                                            {**output_value, "display": display},
                                                            ensure_ascii=False,
                                                            default=_json_default,
                                                        )
                                                    else:
                                                        result_content = json.dumps(
                                                            {
                                                                "content": output_value,
                                                                "display": display,
                                                            },
                                                            ensure_ascii=False,
                                                            default=_json_default,
                                                        )
                                                else:
                                                    result_content = json.dumps(
                                                        output_value,
                                                        ensure_ascii=False,
                                                        default=_json_default,
                                                    )
                                            else:
                                                # R19-W1：web_fetch 反爬/登录墙拦截时
                                                # result.content 是结构化 block 载荷
                                                # （block_reason/blocked_url/suggested_actions）。
                                                # 失败路径默认只取 error 纯字符串，前端
                                                # JSON.parse 会抛错、结构化通道断开。此处仅
                                                # 对该载荷改用 JSON 信封（顶层 metadata 键，
                                                # 见 useChat.ts 的 parsed.metadata 提取），
                                                # 前端据此渲染拦截卡片。其余工具保持原样。
                                                failure_content = getattr(
                                                    result, "content", None
                                                )
                                                block_payload = (
                                                    failure_content
                                                    if isinstance(failure_content, dict)
                                                    and failure_content.get("block_reason")
                                                    else None
                                                )
                                                # P1-1（2026-12-19）：类型化错误信封优先 ——
                                                # {"success": false, "error": str, "error_info": {...}}。
                                                error_info = normalize_tool_error(
                                                    getattr(result, "error_info", None)
                                                    if isinstance(result, ToolResult)
                                                    else None
                                                )
                                                if error_info is not None:
                                                    result_content = json.dumps(
                                                        {
                                                            "success": False,
                                                            "error": result.error
                                                            or "工具执行失败",
                                                            "error_info": error_info,
                                                        },
                                                        ensure_ascii=False,
                                                        default=_json_default,
                                                    )
                                                elif block_payload is not None:
                                                    result_content = json.dumps(
                                                        {
                                                            "content": result.error or "工具执行失败",
                                                            "metadata": {
                                                                "blockReason": block_payload.get(
                                                                    "block_reason"
                                                                ),
                                                                "blockedUrl": block_payload.get(
                                                                    "blocked_url"
                                                                ),
                                                                "suggestedActions": block_payload.get(
                                                                    "suggested_actions", []
                                                                ),
                                                            },
                                                        },
                                                        ensure_ascii=False,
                                                        default=_json_default,
                                                    )
                                                elif (
                                                    isinstance(failure_content, dict)
                                                    and "browser_meta" in failure_content
                                                ):
                                                    # C1：失败结果若带结构化 content
                                                    # （典型：浏览器工具的 browser_meta），
                                                    # 用 JSON 信封保留 content，模型与持久化
                                                    # 的 tool_calls[].result 都能读到
                                                    # content.browser_meta。
                                                    result_content = json.dumps(
                                                        {
                                                            "success": False,
                                                            "error": result.error
                                                            or "工具执行失败",
                                                            "content": failure_content,
                                                        },
                                                        ensure_ascii=False,
                                                        default=str,
                                                    )
                                                else:
                                                    err_value = result.error
                                                    if isinstance(err_value, str):
                                                        result_content = err_value or "工具执行失败"
                                                    elif err_value is None:
                                                        result_content = "工具执行失败"
                                                    else:
                                                        result_content = json.dumps(
                                                            err_value, ensure_ascii=False, default=_json_default
                                                        )
                                        else:
                                            is_error = False
                                            result_content = json.dumps(
                                                result, ensure_ascii=False, default=_json_default
                                            )
                                except Exception as e:
                                    logger.error(f"工具执行失败: {tc.name}, error: {str(e)}")
                                    result_content = f"[工具错误] {str(e)}"
                                    is_error = True
                                finally:
                                    exit_approved_paths(approved_token)

                        tool_result = ToolCallResult(
                            tool_call_id=tc.id,
                            content=result_content,
                            is_error=is_error,
                        )
                        yield AgentEvent(
                            state=AgentState.OBSERVING,
                            iteration=i,
                            tool_call=tool_req,
                            tool_result=tool_result,
                            agent_id=self.agent_id,
                        )

                        # B1 (GT3, DSH 对标 R7): post-execute 段抽离 ——
                        # tool 结果消息落历史 + post_tool_use 反馈注入 +
                        # error_occurred 钩子（见 _post_tool_observe）。
                        # OBSERVING 事件为 loop 专属（iteration 语义），仍在上方。
                        await self._post_tool_observe(
                            tc,
                            args,
                            m6_hooks,
                            messages,
                            result_content,
                            is_error,
                            cap_fn=cap_result_for_context,
                        )

                # ===== B2 分组调度 END =====
                # 2026-09 step-by-step: 串行迭代边界，legacy_routes 收到后
                # 把当前累加的 reasoning/tool_calls/content 快照成一条 assistant
                # 消息，并重置累加器准备下一步。
                yield AgentEvent(
                    state=AgentState.STEP_DONE,
                    iteration=i,
                    step_index=i,
                    agent_id=self.agent_id,
                )

            # 预算收尾: 循环自然结束（判定轮已用尽且无进一步动作可做）时
            # 只可能是走到了硬顶，补原因。
            if _budget_stop_reason is None:
                _budget_stop_reason = "hard_cap"
            # agent= 只在能识别出 agent 时下发；空值会渲染成 "agent=, source=…"
            # 这种畸形装饰，前端解析器虽能容忍，但日志里很难看。
            _limit_agent_part = f", agent={_limit_agent_id}" if _limit_agent_id else ""
            _budget_reason_part = (
                f", reason={_budget_stop_reason}" if _budget_stop_reason else ""
            )
            _extensions_total = _auto_extensions + _manual_extensions
            _budget_extension_part = (
                f", extensions={_extensions_total}" if _extensions_total else ""
            )
            yield AgentEvent(
                state=AgentState.FAILED,
                iteration=effective_max_iterations,
                # 上限值随错误码一并下发，前端据此提示用户
                # "该调到多少"，而不是只说"超上限了"。
                # agent= / source= 让前端能指出是哪个 Agent 打的哪个配置；
                # reason= / extensions= 说明动态预算为何停止（stuck / no_progress /
                # extension_limit / hard_cap）以及自动延长了几次。
                error=(
                    f"max_iterations_exceeded (limit={effective_max_iterations}"
                    f"{_limit_agent_part}, source={_limit_source}"
                    f"{_budget_reason_part}{_budget_extension_part})"
                ),
                agent_id=self.agent_id,
            )
        finally:
            # RT5: 收窄 steering 注入窗口；残留消息一并丢弃。
            # 2026-11-07: _accepts_steer 与 _run_loop_active 同步收口，
            # 防止流结束后仍接受注入。
            self._run_loop_active = False
            self._accepts_steer = False
            self._pending_user_messages.clear()
            # Task 8 (M5): 收尾时移除临时视觉反馈，确保不随 messages 落库。
            self._clear_tool_image_feedback(messages)
            self._pending_tool_image_feedback = None
            # 恢复 agent 实例的原始 LLM client / config(不污染跨请求状态);
            # 动态新建的 client 一并关闭, 防止 httpx 连接泄漏。
            await self._restore_llm_after_dynamic(
                llm_config, original_llm_client, original_llm_config
            )

    # ------------------------------------------------------------------
    # M1 工具安全加固: 权限执行辅助
    # ------------------------------------------------------------------

    def _office_boundary_resolver(self) -> Optional[str]:
        """从当前会话绑定解析 workspace_root；未绑定返回 None。

        DB / 上下文查询失败时向上抛异常，不在此吞掉——校验器侧
        （``make_office_path_boundary``）会把解析失败升级为 ask（fail-closed），
        避免 DB 故障时静默放行工作区外写入。
        """
        ctx = current_tool_context()
        if ctx is None or not ctx.session_id:
            return None
        from backend.office.session_workspace import get_workspace_binding

        binding = get_workspace_binding(
            get_database().get_connection(), ctx.session_id
        )
        return binding.workspace_path if binding is not None else None

    def _build_permission_enforcer(self) -> PermissionEnforcer:
        """构造本轮 run 的权限执行器。

        优先用注入的 ``self.permission_enforcer``；否则从 settings 现读。
        office_create 的 path boundary 校验器注入：边界来自当前会话绑定
        （``_office_boundary_resolver``），写工作区外升级为 ask。

        P2-5 渐进式授权：settings 现读的 enforcer 外面再包一层
        ``TrustEscalationEnforcer``（连续 N 次人工批准后自动放行常规工具）。
        未显式开启时 ``build_trust_enforcer`` 返回 ``None``，行为与此前完全
        一致 —— 未经用户同意的自动放行不允许存在。

        注入路径（``self.permission_enforcer``，子代理走这条）**不包**：
        子代理有自己的 autopilot 语义（``subagent_approval``），两套信任机制
        叠加会绕过「连续人工批准」这一前提。
        """
        if self.permission_enforcer is not None:
            return self.permission_enforcer
        validator = make_office_path_boundary(self._office_boundary_resolver)
        # P2-U：子代理注入的权限快照 → 按快照构造（含 enabled 允许集
        # deny-by-default；不包 trust escalation —— 与注入 enforcer 同语义）。
        if self.injected_permission_snapshot is not None:
            self._permission_snapshot = self.injected_permission_snapshot
            return build_enforcer_from_snapshot(
                self.injected_permission_snapshot,
                path_boundary_validator=validator,
            )
        try:
            base = load_enforcer_from_settings(path_boundary_validator=validator)
        except Exception as exc:  # noqa: BLE001 — DB 故障不应阻塞 agent 启动
            logger.warning("权限执行器从 settings 构造失败，回退默认: %s", exc)
            return PermissionEnforcer(
                mode=DEFAULT_PERMISSION_MODE,
                rules=(),
                bash_validator=validate_bash,
                path_boundary_validator=validator,
            )
        # M4（sage-guide）：specialist 权限上限 —— profile 声明的 permission_mode
        # 只降不升（min）。全局 full_access + 专家 workspace_write → 实际 workspace_write。
        # 作用于 base enforcer，保证下游 trust wrapper 基于被限制后的 mode 判定。
        base = _apply_specialist_cap(self.profile, base)
        try:
            from backend.services.trust_escalation import build_trust_enforcer

            return build_trust_enforcer(base) or base
        except Exception as exc:  # noqa: BLE001 — 包装失败保守回落逐次审批
            logger.warning("渐进式授权包装失败，回退逐次审批: %s", exc)
            return base

    def _authoritative_plugin_name(self, tool_name: str) -> Optional[str]:
        """从 bridge 当前发布记录取插件工具的权威插件名。

        R95/R96 共用同一口径：只有合法插件工具形状才查桥；查
        不到或桥异常都返回 ``None``，调用方不得按完整工具名
        切分猜测。权限检查据此 fail-closed，审批请求则不提供
        整插件记住选项。
        """
        if not is_plugin_tool_name(tool_name):
            return None
        try:
            from backend.plugins.tool_bridge import get_plugin_tool_bridge

            published = get_plugin_tool_bridge().published_tool(tool_name)
        except Exception as exc:  # noqa: BLE001 — 权威名缺失时按未知身份处理
            logger.debug("插件工具权威名查询失败 tool=%s: %s", tool_name, exc)
            return None
        return published.plugin_name if published is not None else None

    def _check_permission(
        self, enforcer: Any, tool_name: str, args: Dict[str, Any]
    ) -> PermissionDecision:
        """调用 enforcer，并为已发布插件工具附带权威插件身份。"""
        plugin_name = self._authoritative_plugin_name(tool_name)
        if plugin_name is None:
            return enforcer.check(tool_name, args)
        return enforcer.check(tool_name, args, plugin_name=plugin_name)

    def _pre_dispatch_gate(
        self,
        tc: Any,
        args: Dict[str, Any],
        enforcer: Any,
        session_id: str,
    ) -> Tuple[PermissionDecision, str]:
        """B1 (GT1, DSH 对标 R5): 分发前门控链 —— 白名单 → M1 → S3 台账。

        对标 deepseek-harness 的 ``tools/pre-execute`` waterfall（allow/deny
        阶段）：把工具分发前的策略判定从 run_loop 抽成可单测单元。

        执行顺序（与抽离前逐行为一致）:
        1. profile 工具白名单执行边界再校验（schema 暴露之外的二道闸）；
        2. M1 enforcer.check（deny/allow 规则 → 模式矩阵 → bash 风险升级）
           —— 白名单拒绝时仍调用（保留既有副作用顺序），随后覆盖判定；
        3. S3 自动放行台账：免审放行才记录（fail-safe，台账故障不影响门控）。

        Returns:
            ``(decision, denial_content)``。``denial_content`` 非空表示白名单
            拒绝（调用方注入 is_error 工具结果）；其余拒绝由调用方按
            ``decision.reason`` 组装既有文案。审批（needs_approval）不在
            本方法内——含 yield/await 语义，留在 run_loop（GT2 收）。
        """
        # 1) profile 白名单：不仅控制 schema 暴露，也必须在执行边界再校验，
        # 防止伪造/异常 tool call 直接从全局 registry 取到未授权工具。
        allowed_profile_tools = (
            list(self.profile.get("tools") or [])
            if self.profile and self.profile.get("tools") is not None
            else None
        )
        profile_denied = (
            allowed_profile_tools is not None
            and not tool_name_in_allowlist(
                tc.name,
                allowed_profile_tools,
                plugin_name=self._authoritative_plugin_name(tc.name),
            )
        )
        if profile_denied:
            logger.warning(
                "工具调用被 profile 白名单拒绝: agent=%s tool=%s",
                self.agent_id,
                tc.name,
            )

        # 2) M1 enforcement-before-dispatch。被拒 → 注入错误 ToolResult，
        # 循环正常继续（不抛异常）。
        decision = self._check_permission(enforcer, tc.name, args)
        if profile_denied:
            decision = PermissionDecision(
                allowed=False,
                needs_approval=False,
                reason="当前 Agent profile 未授权此工具",
            )

        # 3) S3 (2026-09-13): 未经用户确认即放行 → 记入会话自动放行台账
        # （顶栏"已自动批准 N 次" + 审计列表）。fail-safe。
        if decision.allowed and not decision.needs_approval:
            try:
                from backend.services.auto_approval_ledger import (
                    get_auto_approval_ledger,
                )
                from backend.tools.permissions import classify_tool

                get_auto_approval_ledger().record(
                    session_id=session_id,
                    tool_name=tc.name,
                    capability=classify_tool(tc.name).value,
                    mode=getattr(getattr(enforcer, "mode", None), "value", ""),
                    reason=decision.reason,
                    args=args,
                )
            except Exception:  # noqa: BLE001, S110
                pass

        denial_content = (
            f"工具未对当前 Agent 开放: {tc.name}" if profile_denied else ""
        )
        return decision, denial_content

    async def _approval_gate(
        self,
        tc: Any,
        args: Dict[str, Any],
        decision: PermissionDecision,
        iteration: int,
        result_box: Dict[str, Any],
    ) -> AsyncIterator[AgentEvent]:
        """B1 (GT2, DSH 对标 R6): 审批闸口 —— 五段管线的 ask 阶段。

        对标 deepseek-harness ``pre-execute`` 的 ``ask`` 分支：needs_approval
        时先流式产出 PERMISSION_REQUEST（前端先看到请求，再等应答），
        await 审批闸口后把最终决议写入 ``result_box["decision"]``（async
        generator 无法 return 值，box 由调用方读取）。

        决议语义与抽离前逐行一致：approved → allowed=True；否则
        allowed=False，reason 附 ``（未获批准: answered_by）``。
        """
        approval_req = self._build_approval_request(
            tc.name, args, decision, tool_call_id=getattr(tc, "id", None)
        )
        yield AgentEvent(
            state=AgentState.PERMISSION_REQUEST,
            iteration=iteration,
            permission_request=approval_req.to_dict(),
            agent_id=self.agent_id,
        )
        answer = await self._await_approval_answer(approval_req)
        if answer.approved:
            result_box["decision"] = PermissionDecision(
                allowed=True,
                needs_approval=False,
                reason=f"{decision.reason}（用户已批准）",
            )
        else:
            # 对标 ZCode freeText：用户拒绝时附带的文字反馈拼进 reason，
            # 模型据此调整方案重试，而不是不知道原因地盲目重放。
            user_feedback = f"，用户反馈: {answer.reason}" if answer.reason else ""
            result_box["decision"] = PermissionDecision(
                allowed=False,
                needs_approval=False,
                reason=f"{decision.reason}（未获批准: {answer.answered_by}{user_feedback}）",
            )

    async def _post_tool_observe(
        self,
        tc: Any,
        args: Dict[str, Any],
        m6_hooks: List[Any],
        messages: List[Dict[str, Any]],
        result_content: str,
        is_error: bool,
        cap_fn: Any,
    ) -> None:
        """B1 (GT3, DSH 对标 R7): post-execute 段 —— 观察与反馈注入。

        对标 deepseek-harness 管线的 ``post-execute``（observe-only，
        accept/block 语义后续轮次引入）与 ``result`` 快照事件。三件事：

        1. tool 结果消息（capped）落对话历史；
        2. ``post_tool_use`` 钩子（observe-only）：``additional_context``
           以 system 角色注入，供 LLM 下一轮感知（lint 反馈 / 格式提醒）；
        3. 工具失败 → ``error_occurred`` 钩子（observe-only）。

        并行池分支走自己的变体（tc_p 语义 + parallel_outcome），本方法
        仅服务串行屏障路径。``cap_fn`` 为 run_loop 内的
        ``cap_result_for_context`` 闭包（捕获 run 级截断预算状态），由
        调用方注入以保持预算语义。
        """
        messages.append(
            {
                "role": "tool",
                "tool_call_id": tc.id,
                "content": cap_fn(result_content, tc.name),
            }
        )

        # ===== M6 HOOKS: post_tool_use (observe-only) =====
        # 观察/审计专用 — 无法修改工具结果。
        hook_outcome = await run_event_hooks(
            m6_hooks,
            "post_tool_use",
            tc.name,
            build_payload(
                "post_tool_use",
                tc.name,
                args,
                tool_output=result_content,
                is_error=is_error,
            ),
        )
        if hook_outcome.has_feedback:
            severity_label = {
                "info": "提示",
                "warning": "警告",
                "error": "错误",
            }.get(hook_outcome.severity, "提示")
            messages.append(
                {
                    "role": "system",
                    "content": (
                        f"[钩子反馈·{severity_label}] "
                        f"{hook_outcome.additional_context}"
                    ),
                }
            )
        # ===== M6 HOOKS END =====

        # Phase 2: 工具失败 → error_occurred 钩子 (observe-only)
        await self._maybe_fire_error_hook(
            m6_hooks, tc.name, result_content, is_error
        )

    def _build_approval_request(
        self,
        tool_name: str,
        args: Dict[str, Any],
        decision: PermissionDecision,
        tool_call_id: Optional[str] = None,
    ) -> ApprovalRequest:
        """组装审批请求: 脱敏参数摘要 + bash 风险等级 + 写类工具 diff 预览（U15）。"""
        risk = "safe"
        if classify_tool(tool_name) is ToolCapability.EXECUTE:
            command = args.get("command")
            if isinstance(command, str) and command.strip():
                risk = validate_bash(command).risk.value
        # diff 预览需要相对路径锚点 — 复用 office 边界解析器取会话绑定工作区;
        # 解析失败不阻塞审批（预览退化为 args_summary）。
        try:
            workspace_root = self._office_boundary_resolver()
        except Exception:  # noqa: BLE001 — 预览是尽力而为
            workspace_root = None
        # R95/R96: 整插件记住范围与权限规则身份都只能用 bridge
        # 已发布记录里的权威插件名；查不到就保持 None，前端不会
        # 提供整插件选项，路由也不会按字符串切分猜测。
        plugin_name = self._authoritative_plugin_name(tool_name)
        timeout_secs = (
            self.approval_timeout
            if self.approval_timeout is not None
            else DEFAULT_APPROVAL_TIMEOUT_S
        )
        return ApprovalRequest.create(
            tool_name=tool_name,
            args=args,
            risk=risk,
            message=decision.reason,
            workspace_root=workspace_root,
            plugin_name=plugin_name,
            tool_call_id=tool_call_id,
            timeout_secs=timeout_secs,
        )

    async def _await_approval_answer(self, req: ApprovalRequest) -> ApprovalAnswer:
        """await 审批闸口应答；gate 未装配时 default-deny（fail-closed）。

        P2-U（2026-12-16）：与中断事件竞争 —— 任务取消/跳过/run 取消
        （``interrupt()`` 置位 ``_interrupt_event``）时立即以 ``interrupted``
        收口并在闸口撤销挂起请求，不再空挂到审批超时；子代理审批租约经
        签名探测透传（通道不可投递即 no_channel / 等待中租约释放即时撤销；
        窄签名 gate 桩保持旧调用形状）。
        """
        gate = get_permission_gate()
        if gate is None:
            logger.warning(
                "权限审批闸口未初始化，default-deny: request_id=%s tool=%s",
                req.request_id,
                req.tool_name,
            )
            return ApprovalAnswer(approved=False, remember=False, answered_by="default-deny")
        timeout = (
            self.approval_timeout
            if self.approval_timeout is not None
            else DEFAULT_APPROVAL_TIMEOUT_S
        )
        interrupt_event = getattr(self, "_interrupt_event", None)
        if interrupt_event is not None and interrupt_event.is_set():
            return ApprovalAnswer(
                approved=False, remember=False, answered_by="interrupted"
            )
        request_kwargs: Dict[str, Any] = {"timeout": timeout}
        lease = getattr(self, "approval_lease", None)
        if lease is not None and self._callable_accepts_kwarg(
            gate.request, "lease"
        ):
            request_kwargs["lease"] = lease
        coro = gate.request(req, **request_kwargs)
        if interrupt_event is None:
            return await coro
        wait_task = asyncio.ensure_future(coro)
        stop_waiter = asyncio.ensure_future(interrupt_event.wait())
        try:
            done, _pending = await asyncio.wait(
                {wait_task, stop_waiter},
                return_when=asyncio.FIRST_COMPLETED,
            )
        except asyncio.CancelledError:
            # 评审 HIGH：外层取消（run 任务被取消）必须一并收口内部监督任务 ——
            # 否则 gate.request 的 finally（清 _pending + 解绑租约）不会执行，
            # 闸口挂起项/租约残留到超时。
            wait_task.cancel()
            stop_waiter.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await wait_task
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await stop_waiter
            raise
        finally:
            if not stop_waiter.done():
                stop_waiter.cancel()
        # 评审 HIGH：中断优先于批准 —— 两者同轮完成或等待返回时中断已置位，
        # 一律按 interrupted 拒绝（丢弃可能已批准的 wait_task 结果）。
        if stop_waiter in done or interrupt_event.is_set():
            if not wait_task.done():
                wait_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await wait_task
            return ApprovalAnswer(
                approved=False, remember=False, answered_by="interrupted"
            )
        if wait_task in done:
            return wait_task.result()
        # 理论上不可达（wait 至少返回一个完成项）；保守取消收口。
        wait_task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await wait_task
        return ApprovalAnswer(
            approved=False, remember=False, answered_by="interrupted"
        )

    @staticmethod
    def _callable_accepts_kwarg(fn: Any, kwarg: str) -> bool:
        """探测可调用对象是否接受 ``kwarg``（MagicMock.side_effect 穿透）。

        ``inspect.signature(MagicMock(side_effect=narrow))`` 恒为
        ``(*args, **kwargs)`` —— 直接探测会误判接受任意 kwarg，调用落入窄签名
        side_effect 抛 TypeError。与 ``subagent_runner.run_lane_accepts_*``
        同款穿透逻辑。
        """
        probe = getattr(fn, "side_effect", None)
        target = probe if callable(probe) else fn
        try:
            params = inspect.signature(target).parameters
        except (TypeError, ValueError):  # noqa: BLE001 — 不可探测按旧签名
            return False
        return kwarg in params or any(
            p.kind == inspect.Parameter.VAR_KEYWORD
            for p in params.values()
        )

    def _reset_permission_snapshot_for_run(self) -> None:
        """P2-U：每轮 run 重置非注入权限快照（复用实例不继承陈旧快照）。"""
        if self.injected_permission_snapshot is None:
            self._permission_snapshot = None

    def permission_snapshot(self) -> Optional[Any]:
        """本轮 run 的权限快照（P2-U）。

        已钉死（run 起点/注入快照）直接返回；否则从当前生效 enforcer 捕获
        并钉死（编排 dispatcher 首次派发时经 getter 调用）。任何失败返回
        None（调用方回落旧行为）。
        """
        if self._permission_snapshot is not None:
            return self._permission_snapshot
        try:
            enforcer = self._build_permission_enforcer()
            snap = snapshot_from_enforcer(enforcer, source="enforcer")
        except Exception as exc:  # noqa: BLE001 — 快照是增强，失败降级
            logger.debug("权限快照捕获失败（忽略）: %s", exc)
            return None
        self._permission_snapshot = snap
        return snap

    def build_permission_enforcer_from_snapshot(
        self, snapshot: Any
    ) -> PermissionEnforcer:
        """P2-U：按注入的权限快照构造 enforcer（含 office 边界校验器，
        不包 trust escalation —— 子代理专用）。同时钉死本实例快照。"""
        validator = make_office_path_boundary(self._office_boundary_resolver)
        self._permission_snapshot = snapshot
        return build_enforcer_from_snapshot(
            snapshot, path_boundary_validator=validator
        )

    async def _await_question_answer(
        self, req: QuestionRequest, session_id: Optional[str] = None
    ) -> QuestionAnswer:
        """await 提问闸口应答；gate 未装配时按"无人应答"处理（不挂起）。

        与审批的 fail-closed 不同：提问超时/缺 gate 返回空应答，工具渲染
        "用户未回答"软结果，agent 带着它继续跑。

        P2-X：定时提问按 ``req.timeout_secs`` 等待；``late_handler`` 经签名探测
        透传给 ``gate.request``（2026-12-26 起对所有提问生效；超时判定原子登记
        消除竞态窗口）；窄签名 gate 桩回退到超时后补登记。
        """
        gate = get_question_gate()
        if gate is None:
            logger.warning(
                "提问闸口未初始化，按无人应答处理: request_id=%s", req.request_id
            )
            return QuestionAnswer(answers=(), custom=None, answered_by="timeout")
        timeout = (
            self.question_timeout
            if self.question_timeout is not None
            else DEFAULT_QUESTION_TIMEOUT_S
        )
        timed = bool(getattr(req, "timed", False))
        # P2-X：定时提问按题目自身 timeout_secs 等待（到期先继续、迟到可补答）。
        if timed:
            timed_secs = getattr(req, "timeout_secs", None)
            if isinstance(timed_secs, (int, float)) and not isinstance(  # noqa: UP038 - Py3.8 tuple form
                timed_secs, bool
            ):
                timeout = float(timed_secs)
        request_kwargs: Dict[str, Any] = {"timeout": timeout}
        passed_atomic = False
        if self._callable_accepts_kwarg(gate.request, "late_handler"):
            request_kwargs["late_handler"] = self._make_late_answer_handler(
                req, session_id
            )
            passed_atomic = True
        answer = await gate.request(req, **request_kwargs)
        if (
            not passed_atomic
            and answer.answered_by in ("timed_out", "timeout")
            and hasattr(gate, "register_late")
        ):
            # 窄签名 gate 桩兼容：请求返回后才可登记（真实 gate 走原子路径）。
            with contextlib.suppress(Exception):
                gate.register_late(
                    req, self._make_late_answer_handler(req, session_id)
                )
        return answer

    def _make_late_answer_handler(
        self, req: QuestionRequest, session_id: Optional[str]
    ) -> LateAnswerHandler:
        """迟到回答 handler（P2-X 定时提问 / 2026-12-26 泛化到所有提问；写前账本 + steering 投递）。

        送达语义（评审 H1）：
        1. 非空答案一律**先写** ``agent_deliveries`` 账本（幂等键
           ``late-answer-{request_id}``；已有记录复用其 delivery_id）；
        2. 原 run 仍在运行（注入窗口打开）→ ``inject_user_message(text,
           delivery_id=…)``：下一迭代边界以 user 消息进入上下文，drain 回执
           标记 delivered；若 run 在同一边界收尾清空了未 drain 的 steering，
           账本记录仍 pending → 下次轮次由 ``deliver_pending_agent_notes``
           补达（at-least-once，不丢答案）；
        3. 注入窗口关闭 → 账本记录成功即返回 True（下次轮次补达）；
        4. 空答 / 无 session 且注入失败 → False（路由返回 unknown_or_expired）。
        """

        def _handle(late_req: QuestionRequest, answer: QuestionAnswer) -> bool:
            text = format_late_answer_message(
                late_req.request_id,
                late_req.question,
                answer.answers,
                answer.custom,
            )
            if not text:
                return False  # 空答（跳过）：不生成迟到消息
            delivery_id: Optional[str] = None
            if session_id:
                try:
                    from backend.data.agent_delivery_repo import (
                        AgentDeliveryRepository,
                    )

                    repo = AgentDeliveryRepository()
                    handle_id = f"late-answer-{late_req.request_id}"
                    existing = repo.get_by_handle(
                        session_id, handle_id, "late_answer"
                    )
                    if existing is not None:
                        delivery_id = existing.delivery_id
                    else:
                        delivery_id = repo.record(
                            session_id=session_id,
                            handle_id=handle_id,
                            kind="late_answer",
                            description=late_req.question[:120],
                            content=text,
                        )
                except Exception:  # noqa: BLE001 — 账本失败降级为纯 steering
                    logger.debug(
                        "迟到回答账本落库失败 request=%s",
                        late_req.request_id,
                        exc_info=True,
                    )
                    delivery_id = None
            try:
                if self.inject_user_message(text, delivery_id=delivery_id):
                    return True
            except Exception:  # noqa: BLE001 — 注入失败降级为账本补达
                logger.debug(
                    "迟到回答注入失败 request=%s",
                    late_req.request_id,
                    exc_info=True,
                )
            # 注入窗口关闭：账本记录成功（pending 下次轮次补达）即视为已受理。
            return delivery_id is not None

        return _handle

    # ===== M6 HOOKS BEGIN: config loader (fail-open) =====
    def _load_m6_hooks(self) -> List[HookConfig]:
        """加载钩子 = 项目级 + 用户级 (fail-open, 任何故障 → 空列表)。

        Phase 4: 项目级来自 ``<workspace>/.sage/hooks.json``, 受信任门禁
        约束 (未信任的工作区不加载)。合并顺序 project 在前 —— 团队策略
        优先裁决且无法被用户级配置遮蔽。
        """
        try:
            from backend.data.settings_repo import SettingsRepository
            from backend.hooks.merger import merge_hooks
            from backend.hooks.project_config import load_project_hooks

            settings_repo = SettingsRepository()
            user_hooks = load_hooks(settings_repo)

            workspace: Optional[str] = None
            try:
                workspace = self._office_boundary_resolver()
            except Exception as exc:
                # workspace 解析失败 (DB 故障等) → 跳过项目级, 用户级照常生效
                logger.debug("M6 hooks: workspace resolution failed (project hooks skipped): %s", exc)

            project_hooks = load_project_hooks(workspace, settings_repo) if workspace else []
            return merge_hooks(project_hooks, user_hooks)
        except Exception as exc:
            logger.warning("M6 hooks load failed (fail-open): %s", exc)
            return []

    async def _maybe_fire_error_hook(
        self,
        hooks: List[HookConfig],
        tool_name: str,
        content: str,
        is_error: bool,
    ) -> None:
        """Phase 2: 工具执行失败时触发 ``error_occurred`` 钩子 (observe-only)。

        仅在 ``is_error=True`` 且确有钩子配置时触发; 任何故障都 fail-open。
        供外部系统 (告警 / 自动修复 / 合规审计) 订阅工具级失败。
        """
        if not is_error or not hooks:
            return
        try:
            from backend.hooks.runner import build_error_payload

            await run_event_hooks(
                hooks,
                "error_occurred",
                tool_name,
                build_error_payload(
                    error_type="tool_error",
                    error_message=(content or "")[:1024],
                    tool_name=tool_name,
                ),
            )
        except Exception as exc:  # pragma: no cover — 防御性, fail-open
            logger.debug("error_occurred hook dispatch failed (fail-open): %s", exc)

    # ===== M6 HOOKS END =====

    @staticmethod
    def _validate_required_params(tool: Any, parameters: Dict[str, Any]) -> Optional[str]:
        """校验 LLM 传入的参数是否满足工具 schema 的 required 约束。

        2026-09-15 修: office_read 漏传 doc_id 直接抛 TypeError,
        LLM 拿到的是 Python 异常堆栈而非友好错误。现在分发前校验
        required 字段,缺失则返回明确错误消息。

        Returns:
            None 表示通过;否则返回错误消息字符串(调用方应直接返回失败)。
        """
        schema = getattr(tool, "schema", None)
        if schema is None:
            return None
        params_schema = getattr(schema, "parameters", None)
        if not isinstance(params_schema, dict):
            return None
        required = params_schema.get("required")
        if not required:
            return None
        # required 应该是字符串列表
        if not isinstance(required, (list, tuple)):  # noqa: UP038 — py38 运行时 isinstance 不支持 PEP604 union
            return None
        missing = [name for name in required if name not in parameters]
        if not missing:
            return None
        names = ", ".join(missing)
        return f"工具 {tool.name} 缺少必需参数: {names}"

    def execute_tool(self, tool_name: str, parameters: Dict[str, Any]) -> Dict[str, Any]:
        """
        执行工具

        M1: 同步入口同样先过权限执行器。同步上下文没有流事件通道，
        needs_approval 按 default-deny 处理（不静默放行）。

        注意：本方法是同步实现，阻塞型工具（is_blocking=True，如 bash）
        会阻塞调用线程。当前无生产调用方（仅测试引用）；若未来接入
        async 路由，需与 run_loop 分发点一致走 run_in_executor 卸载。

        Args:
            tool_name: 工具名称
            parameters: 工具参数

        Returns:
            工具执行结果
        """
        try:
            decision = self._check_permission(
                self._build_permission_enforcer(), tool_name, parameters
            )
            if decision.needs_approval or not decision.allowed:
                return {
                    "success": False,
                    "error": f"权限拒绝: {decision.reason}",
                }

            tool = self.tool_registry.get(tool_name)
            if tool is None:
                raise ToolCallError(tool_name, f"工具不存在: {tool_name}")

            # 分发前校验 required 参数 — 避免 LLM 漏传时直接抛 TypeError
            missing_error = self._validate_required_params(tool, parameters)
            if missing_error is not None:
                return {"success": False, "error": missing_error}

            result = tool.execute(**parameters)
            return result.to_dict()

        except ToolCallError:
            raise
        except Exception as e:
            logger.error(f"工具执行失败: {tool_name}, error: {str(e)}")
            raise ToolCallError(tool_name, str(e))

    def get_available_tools(self) -> List[Dict[str, Any]]:
        """
        获取所有可用工具的 Schema（OpenAI function-calling 格式）

        Pulls the active ``ToolExecutionContext`` (if any) from the
        ContextVar so per-request Office scoping is honored. Office-only
        tools are hidden when there is no context, and revealed when one
        is active -- normal tools are always visible.

        When ``self.profile`` is loaded with a non-empty ``tools`` list,
        that list is passed through as the registry's ``allowed_tools``
        whitelist so the LLM only sees tools the profile declared.
        ``profile=None`` or empty ``tools`` keeps the legacy behavior of
        exposing every tool.

        Returns:
            工具 Schema 列表，每个为：
            {"type": "function", "function": {"name", "description", "parameters"}}
        """
        allowed_tools = (
            self.profile.get("tools")
            if self.profile and self.profile.get("tools") is not None
            else None
        )
        schemas = self.tool_registry.get_schemas_for_llm(
            context=current_tool_context(),
            allowed_tools=allowed_tools,
        )
        return [
            {
                "type": "function",
                "function": {
                    "name": s["name"],
                    "description": s["description"],
                    "parameters": s["parameters"],
                },
            }
            for s in schemas
        ]

    def interrupt(self):
        """中断当前 Agent 操作"""
        self._interrupted = True
        # L12-lite: 唤醒工具执行的竞争等待者 (同事件循环; 跨线程调用时
        # Event.set 理论上非线程安全, 但本标志的既有语义也是尽力而为)
        event = self._interrupt_event
        if event is not None:
            with contextlib.suppress(Exception):  # 跨循环/已关闭等场景尽力而为
                event.set()
        logger.info("Agent 被中断")

    def is_interrupted(self) -> bool:
        """检查是否被中断"""
        return self._interrupted

    def reset_interrupt(self):
        """重置中断状态"""
        self._interrupted = False

    def begin_accept_steer(self) -> None:
        """2026-11-07: 打开 steering 注入窗口。

        producer 在注册活跃流之后、编排模式分类之前调用 —— 覆盖分类（一次
        独立 LLM 调用，1-3 秒）造成的时间窗口：此间注入的插话缓存进队列，
        等 run_loop 首个迭代边界消费，而不是回 409 让前端静默降级为排队。
        队列在此处清空，避免上一 run 的残留跨 run 泄漏。

        TEC M5: **系统通知不清空** —— 上一 run 结束时未被消费的通知
        （如后台任务刚好在迭代边界之后完成）必须留到下一 run 送达，
        清掉即等于丢通知（唤醒触发的完成通知会静默消失）。
        """
        self._pending_user_messages.clear()
        self._accepts_steer = True

    def end_accept_steer(self) -> None:
        """关闭 steering 注入窗口（run 未启动即失败的路径调用）。

        TEC M5: 与 ``begin_accept_steer`` 对称 —— 系统通知保留待下一 run
        送达，用户插话仍然清空（过期插话无意义）。
        """
        self._accepts_steer = False
        self._pending_user_messages.clear()

    def set_delivery_ack(
        self, hook: Optional[Callable[[List[str]], None]]
    ) -> None:
        """P1-1：注册后台结果交付回执 —— drain 时批量标记 delivered。"""
        self._delivery_ack = hook

    def inject_system_note(
        self, content: str, delivery_id: Optional[str] = None
    ) -> bool:
        """M2: 向运行中的主 agent 注入系统通知（后台子代理完成/失败）。

        与用户 steering 同一边界（下一迭代顶部进入 LLM 上下文），但：
        - 不落库为聊天消息（不是用户输入，避免历史里出现伪 user 气泡）；
        - 不发 STEER_CONSUMED（前端暂存区不应把它当作可撤回插话）。

        P1-1：``delivery_id`` 随笔记排队，``_drain_pending_system_notes``
        真正消费时回调 ack，交付账本据此标记 delivered（崩溃在 drain 前
        → 保持 pending，下一轮补达，at-least-once）。
        """
        text = (content or "").strip()
        if not text or not self._accepts_steer:
            return False
        self._pending_system_notes.append((text, delivery_id))
        logger.info("system note: 已接收后台通知（%d 字符），下一迭代边界生效", len(text))
        return True

    def inject_user_message(
        self,
        content: str,
        message_id: Optional[str] = None,
        delivery_id: Optional[str] = None,
    ) -> Optional[str]:
        """RT5 (round7): 运行中向当前 run 注入用户补充消息（steering）。

        消息在**下一迭代边界**以 ``【用户补充】`` 前缀的 user 消息进入
        LLM 上下文——与编排链 O1 的边界投递同语义。注入窗口未打开时返回
        None（调用方回退排队语义）；成功返回消息 id，供撤回与消费回执使用。
        ``delivery_id``（P2-X）：随条目排队，drain 真正进入上下文时经
        ``_delivery_ack`` 标记交付账本 delivered（写前账本 at-least-once）。
        """
        text = (content or "").strip()
        if not text or not self._accepts_steer:
            return None
        item_id = message_id or str(uuid.uuid4())
        item: Dict[str, Any] = {"id": item_id, "text": text}
        if delivery_id:
            item["delivery_id"] = delivery_id
        self._pending_user_messages.append(item)
        logger.info("steering: 已接收用户补充消息 (%d 字符)，下一迭代边界生效", len(text))
        return item_id

    def cancel_user_message(self, message_id: str) -> bool:
        """2026-11-07: 撤回尚未被消费的插话；已消费/不存在返回 False。"""
        if not message_id:
            return False
        kept = [
            item
            for item in self._pending_user_messages
            if not (isinstance(item, dict) and item.get("id") == message_id)
        ]
        if len(kept) == len(self._pending_user_messages):
            return False
        # 原地替换内容而非换掉 deque 对象 —— 与 run_loop 的 drain 并发时
        # 不会让 drain 在旧对象上继续 popleft 而丢失其余条目。
        self._pending_user_messages.clear()
        self._pending_user_messages.extend(kept)
        logger.info("steering: 已撤回未消费的用户补充消息")
        return True

    def _persist_consumed_steers(
        self, items: List[Dict[str, Any]], session_id: Optional[str]
    ) -> None:
        """2026-11-07: 插话被消费时落库（撤回则不落，语义等同未送达）。"""
        if not session_id:
            return
        for item in items:
            try:
                self.message_repo.save(
                    DbMessage(
                        id=item["id"],
                        session_id=session_id,
                        role="user",
                        content=item["text"],
                        subtype="steering",
                        created_at=int(time.time()),
                    )
                )
            except Exception as exc:  # noqa: BLE001 — 落库失败不影响注入
                logger.warning("steering 落库失败（注入仍生效）: %s", exc)

    def _drain_pending_system_notes(self) -> List[str]:
        """M2: 排空后台子代理通知（run_loop 迭代顶部调用）。

        P1-1：笔记真正进入本轮上下文时才调用交付回执 —— 崩溃在 drain 前
        的 pending 记录由下一次轮次补达（at-least-once；回执失败同样重投）。
        """
        drained: List[str] = []
        delivery_ids: List[str] = []
        try:
            while self._pending_system_notes:
                item = self._pending_system_notes.popleft()
                text: Optional[str] = None
                delivery_id: Optional[str] = None
                if isinstance(item, tuple) and len(item) == 2:
                    text, delivery_id = item
                elif isinstance(item, str):
                    # 防御性兼容旧队列形态（正常流程不会出现纯字符串）
                    text = item
                if isinstance(text, str) and text.strip():
                    drained.append(text)
                    if delivery_id:
                        delivery_ids.append(str(delivery_id))
        except Exception:  # noqa: BLE001 — 通知是增强，绝不杀死 run
            logger.warning("system notes: 排空失败", exc_info=True)
        if delivery_ids and self._delivery_ack is not None:
            try:
                self._delivery_ack(delivery_ids)
            except Exception:  # noqa: BLE001 — 回执失败 → 保持 pending 重投
                logger.debug(
                    "delivery ack 失败 ids=%s", delivery_ids, exc_info=True
                )
        return drained

    def _drain_pending_user_messages(self) -> List[Dict[str, Any]]:
        """排空待注入消息（run_loop 迭代顶部调用），返回 ``{"id", "text"}`` 列表。

        P2-X：条目携带 ``delivery_id``（迟到回答写前账本）时，在真正进入本轮
        上下文后经 ``_delivery_ack`` 批量回执 delivered（与 system notes 同款
        at-least-once：未 drain 即被 run 收尾清空的条目保持 pending，下轮补达）。
        """
        drained: List[Dict[str, Any]] = []
        delivery_ids: List[str] = []
        try:
            while self._pending_user_messages:
                item = self._pending_user_messages.popleft()
                if isinstance(item, dict) and item.get("text"):
                    drained.append(
                        {"id": str(item.get("id") or uuid.uuid4()), "text": item["text"]}
                    )
                    if item.get("delivery_id"):
                        delivery_ids.append(str(item["delivery_id"]))
                elif isinstance(item, str) and item:
                    # 防御性兼容旧队列形态（正常流程不会出现纯字符串）
                    drained.append({"id": str(uuid.uuid4()), "text": item})
        except Exception:  # noqa: BLE001 — steering 是增强，绝不杀死 run
            logger.warning("steering: 排空待注入消息失败", exc_info=True)
        if delivery_ids and self._delivery_ack is not None:
            try:
                self._delivery_ack(delivery_ids)
            except Exception:  # noqa: BLE001 — 回执失败 → 保持 pending 重投
                logger.debug(
                    "steering delivery ack 失败 ids=%s", delivery_ids, exc_info=True
                )
        return drained

    def clear_cache(self) -> None:
        """清空查询缓存"""
        self._cache.clear()
        logger.info("查询缓存已清空")

    def cleanup_cache(self) -> int:
        """
        清理过期缓存

        Returns:
            清理的条目数
        """
        return self._cache.cleanup()

    def get_cache_stats(self) -> Dict[str, Any]:
        """
        获取缓存统计信息

        Returns:
            缓存统计字典
        """
        return {
            "size": len(self._cache._cache),
            "max_size": self._cache.max_size,
            "ttl": self._cache.ttl,
        }
