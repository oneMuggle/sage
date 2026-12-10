# ruff: noqa: UP006, UP007, UP035, UP045 — release/win7 Python 3.8 兼容，保留 typing 注解
"""会话生命周期装配（C2d，DSH 对标 R29，自 legacy_routes.py 迁出）。

压缩/分叉路径的装配层唯一归属：压缩摘要 LLM 客户端装配、压缩结果落盘、
自动压缩编排、检查点触发、legacy 聊天记忆提取，以及日志脱敏小工具
``_safe_log_field``（唯一实现，legacy_routes 再导出）。

legacy_session_routes 经 ``_legacy_routes._persist_compaction`` 等模块
属性访问的既有路径由 legacy_routes 的再导出保持不变。
"""

from __future__ import annotations

import json
import logging
import time
import uuid
from typing import Any, Callable, Dict, List, Optional, Tuple

from backend.chat.compaction import (
    DEFAULT_KEEP_RECENT,
    MIN_COMPACT_MESSAGE_COUNT,
    CompactionError,
    build_summary_message,
    compact_floor_only,
    compact_messages,
    compact_messages_with_prefix,
    default_compact_threshold,
    estimate_messages_tokens,
    mechanical_compact,
    resolve_prefix_compact_max_input_tokens,
    should_compact,
)
from backend.chat.compaction_admission import (
    PREPARED_TAIL_MAX_RATIO as _PREPARED_TAIL_MAX_RATIO,
    admit_compaction_result as _admit_compaction_result,
    prepared_cache_warm as _prepared_cache_warm,
)
from backend.chat.compaction_events import (
    CompactionEvent,
    CompactionEventKind,
    CompactionOutcome,
    CompactionTrigger,
    safe_record_compaction_event,
)
from backend.chat.compaction_guard import CompactionGuard
from backend.chat.compaction_plan import resolve_keep_recent_tokens
from backend.chat.compaction_support import post_compaction_validate
from backend.chat.prepared_compaction import PreparedCompaction
from backend.chat.running_work import render_running_work
from backend.chat.summary_input_trim import prefix_summary_candidates
from backend.data.database import get_database
from backend.data.session_repo import Message as DbMessage, MessageRepository
from backend.memory import get_memory_manager
from backend.memory.summary import READY as _SUMMARY_READY
from backend.utils.py_compat import to_thread

logger = logging.getLogger(__name__)


def _safe_log_field(value: object, max_length: int = 64) -> str:
    """Sanitize a user-controlled field for safe logging.

    - Strip newlines and control chars to prevent log injection
    - Truncate to max_length to prevent log spam
    """
    s = str(value)
    s = "".join(c for c in s if c.isprintable() or c == " ")
    return s[:max_length]


def _record_session_summary(
    session_id: str,
    content: str,
    source_turn_id: Optional[str] = None,
) -> None:
    """把聊天压缩摘要追加到 session_summaries（best-effort）。

    压缩摘要是记忆页「会话摘要」最真实的来源；此前它只作为续接
    消息留在会话时间线，记忆子系统完全看不见。
    """
    text = (content or "").strip()
    if not text or not session_id:
        return
    try:
        mm = get_memory_manager()
        store = getattr(mm, "summary_store", None)
        if store is None:
            return
        store.create(
            session_id=session_id,
            content=text,
            status=_SUMMARY_READY,
            source_turn_id=source_turn_id,
        )
    except Exception as exc:  # noqa: BLE001 — 摘要入库失败不阻断压缩
        logger.warning(
            "[M4] session=%s 压缩摘要入库失败(忽略): %s",
            _safe_log_field(session_id),
            exc,
        )


# ==================== 会话压缩 / 分叉 API (M4) ====================
#
# 压缩逻辑本体在 backend/chat/compaction.py（对 DB 纯净，便于单测）；
# 本节只负责装配 LLM 客户端 + 落盘编排。

#: M3: 会话级压缩守卫表 —— 记录每个会话的压缩节奏，用于识别
#: "压缩→生成→再压缩"的 rapid refill 循环（典型症状：模型单轮输出
#: 过长，压缩完上下文立刻又被填满）。只做**检测与告警**，不跳过压缩
#: ——跳过会让超预算的上下文直接进 LLM 请求，代价是用户可见报错。
_AUTO_COMPACT_GUARDS: Dict[str, CompactionGuard] = {}

#: 守卫表上限。超出后按插入顺序淘汰最早的条目，避免长期运行后无限增长。
_MAX_TRACKED_COMPACTION_GUARDS = 64

#: M1(v6): 会话级预计算压缩状态表 —— 保存每个会话的后台摘要预计算候选。
_PREPARED_COMPACTIONS: Dict[str, PreparedCompaction] = {}

#: 预计算状态表上限。与守卫表同口径，超出后淘汰最早的会话。
_MAX_TRACKED_PREPARED_COMPACTIONS = 64


def _get_prepared_compaction(session_id: str) -> PreparedCompaction:
    """取（必要时创建）会话级预计算压缩状态。"""
    prepared = _PREPARED_COMPACTIONS.get(session_id)
    if prepared is None:
        if len(_PREPARED_COMPACTIONS) >= _MAX_TRACKED_PREPARED_COMPACTIONS:
            oldest = next(iter(_PREPARED_COMPACTIONS))
            stale = _PREPARED_COMPACTIONS.pop(oldest, None)
            if stale is not None:
                stale.discard("会话表淘汰")
        prepared = PreparedCompaction(session_id)
        _PREPARED_COMPACTIONS[session_id] = prepared
    return prepared


def _get_compaction_guard(session_id: str) -> CompactionGuard:
    """取（必要时创建）会话级压缩守卫。"""
    guard = _AUTO_COMPACT_GUARDS.get(session_id)
    if guard is None:
        if len(_AUTO_COMPACT_GUARDS) >= _MAX_TRACKED_COMPACTION_GUARDS:
            oldest = next(iter(_AUTO_COMPACT_GUARDS))
            _AUTO_COMPACT_GUARDS.pop(oldest, None)
        guard = CompactionGuard()
        _AUTO_COMPACT_GUARDS[session_id] = guard
    return guard


def _build_compaction_llm_callable(
    retry_callback: Optional[Callable[[Any], None]] = None,
):
    """从持久化的 app_settings 装配压缩摘要用的 LLM complete 回调。

    解析顺序: modelSelections.chatModel → 对应 endpoint 的 baseUrl/apiKey。
    chatModel 未选择 endpoint 时回退到第一个配置完整的 endpoint（桌面端
    单 endpoint 场景的务实兜底）。

    Returns:
        ``LLMClient.complete`` 协程函数；无可用配置时返回 ``None``。
    """
    from backend.data.settings_repo import SettingsRepository

    try:
        settings = SettingsRepository().get_json("app_settings")
    except (ValueError, TypeError):
        settings = None
    if not isinstance(settings, dict):
        return None

    selections = settings.get("modelSelections") or {}
    chat_sel = selections.get("chatModel") or {}
    endpoints = settings.get("endpoints") or []

    def _is_complete(ep: Any) -> bool:
        return isinstance(ep, dict) and bool(ep.get("baseUrl")) and bool(ep.get("apiKey"))

    endpoint = next(
        (ep for ep in endpoints if isinstance(ep, dict) and ep.get("id") == chat_sel.get("endpointId")),
        None,
    )
    if (endpoint is None or not _is_complete(endpoint)) and endpoints:
        fallback = next((ep for ep in endpoints if _is_complete(ep)), None)
        if fallback is not None:
            logger.info(
                "[M4] compact: chatModel endpoint 不可用, 回退到 endpoint id=%s",
                _safe_log_field(fallback.get("id")),
            )
            endpoint = fallback
    if not _is_complete(endpoint):
        return None

    from backend.core.legacy.llm_client import LLMClient, LLMConfig

    client = LLMClient(
        LLMConfig(
            provider="custom",
            api_key=endpoint["apiKey"],
            base_url=endpoint["baseUrl"],
            model=chat_sel.get("modelId") or "gpt-3.5-turbo",
            temperature=0.3,
        )
    )
    if retry_callback is None:
        return client.complete

    async def _complete_with_retry(prompt: str) -> str:
        return await client.complete(prompt, retry_callback=retry_callback)

    return _complete_with_retry


def _resolve_compaction_llm_callable(
    llm_config: Optional[Dict],
    retry_callback: Optional[Callable[[Any], None]] = None,
):
    """装配压缩摘要用的 LLM complete 回调。

    与 :func:`_build_compaction_llm_callable` 共享同一份"本次请求自带配置
    优先、否则回退持久化 settings"的语义，只是把两条来源收敛到一处 ——
    同步压缩与 M1(v6) 的后台预计算都要用到它。
    """
    if llm_config:
        from backend.core.legacy.llm_client import LLMClient, LLMConfig

        compaction_client = LLMClient(LLMConfig(**llm_config))
        if retry_callback is None:
            return compaction_client.complete

        async def _complete_with_retry(prompt: str) -> str:
            return await compaction_client.complete(prompt, retry_callback=retry_callback)

        return _complete_with_retry
    return _build_compaction_llm_callable(retry_callback)


def _persist_compaction(
    session_id: str,
    messages: List[DbMessage],
    new_messages: List[Any],
    removed_count: int,
    running_work_note: str = "",
) -> int:
    """把压缩结果落盘：标记被摘要替代的消息 + 插入续接消息 + 更新计数。

    2026-11-05 非破坏性压缩：前缀行保留（``compacted_at`` 标记），会话页面
    仍展示完整历史；LLM 上下文由 ``get_active_segment`` 过滤标记行。
    全部动作经 ``MessageRepository.replace_prefix_with_continuation``
    在**单事务**中完成，任何一步失败整体回滚。

    续接消息的 created_at 取第一条保留消息的时间戳 -1ms，保证
    ORDER BY created_at ASC 下排在保留尾部之前、旧消息之后的位置。

    Args:
        session_id: 目标会话
        messages: 压缩前的完整消息列表（升序，来自同一快照）
        new_messages: compact_messages 返回的新列表（首元素为续接 dict）
        removed_count: 被替代的消息数（= messages 前缀长度）
        running_work_note: P0 压缩时仍在运行的后台工作清单
            （``<running-work>`` 块）；空串表示没有或读取失败。

    Returns:
        压缩后的上下文消息数（before - removed + 1，含续接行）

    Raises:
        Exception: 落盘事务失败时抛出（DB 已回滚，保持压缩前状态）。
    """
    summary = new_messages[0]
    summary_core = str(summary["content"])
    summary_content = summary_core
    if running_work_note:
        # P0: 运行中工作清单追加在续接消息末尾——它比摘要更新，
        # 模型据此避免重复派发任务（job 完成时另有通知）。
        summary_content = f"{summary_content}\n\n{running_work_note}"
    first_kept = messages[removed_count] if len(messages) > removed_count else None
    created_at = (first_kept.created_at - 1) if first_kept is not None else int(time.time() * 1000)
    # Task 14 (context-isolation): 续接摘要继承被压缩段的 segment_id,
    # 避免落库为 segment_id=0 导致活跃段识别错乱或段感知切片丢弃压缩历史。
    last_removed = messages[removed_count - 1] if removed_count > 0 else None
    # R38 (2026-09-18): 续接行携带压缩统计 —— 重载后前端据此渲染压缩横幅。
    # 口径: before = 压缩前消息数, after = 压缩后消息数(含续接行),
    # removed = 被摘要替代的前缀长度。注意 after = before - removed + 1
    # (续接摘要自身占一行), 前端文案已按此解释。
    before = len(messages)
    after = len(new_messages)
    continuation = DbMessage(
        id=str(uuid.uuid4()),
        session_id=session_id,
        role=summary["role"],
        content=summary_content,
        compact_info=json.dumps(
            {
                "before": before,
                "after": after,
                "removed": removed_count,
                # 前端据此知道压缩前原文仍留在会话时间线（无需跳归档）
                "retained": True,
            },
            ensure_ascii=False,
        ),
        created_at=created_at,
        segment_id=last_removed.segment_id if last_removed is not None else 0,
    )

    MessageRepository().replace_prefix_with_continuation(
        session_id,
        [stale.id for stale in messages[:removed_count]],
        continuation,
    )
    # 2026-12-10 P0: 压缩摘要同步进记忆子系统（记忆页「会话摘要」数据源）。
    _record_session_summary(session_id, summary_core, source_turn_id=continuation.id)
    # P1-A: 一次成功压缩重置该会话预计算的失败预算（失败 2 次后停用）。
    prepared = _PREPARED_COMPACTIONS.get(session_id)
    if prepared is not None:
        prepared.note_compaction_completed()
    # WS-C P0-3: 压缩失效点 — 压缩事务提交后, 通知 hex 路径 ChatService
    # 实例失效该 session 的 system prompt 快照 (下一轮 run_turn 重建)。
    # _persist_compaction 是自动 / 手动压缩共用的唯一落盘出口, 挂这里
    # 一条代码路径覆盖两者。best-effort: 失败只记日志, 不影响压缩结果。
    try:
        from backend.application.services.chat_service import invalidate_session_snapshot

        invalidate_session_snapshot(session_id)
    except Exception as exc:
        logger.warning(
            "[M4] session=%s 压缩快照失效失败(忽略): %s",
            _safe_log_field(session_id),
            exc,
        )
    return after


def _try_splice_prepared(
    prepared: PreparedCompaction,
    messages: List[DbMessage],
    admission_limit: Optional[int] = None,
) -> Optional[Tuple[List[Any], int]]:
    """尝试用预计算摘要拼装压缩结果（M1(v6)）。

    命中条件：预计算覆盖的前缀消息身份未变（durable id / 内容摘要一致）。
    命中时摘要替换的是**那一个固定前缀**，其后到达的消息原样留在尾部 ——
    切点不再重算，预计算摘要也就无需重做。

    任何环节失败（指纹不匹配 / P1-3 摘要不够小 / 健康验证不通过）都返回
    ``None``，由调用方退回同步压缩，绝不返回半成品。

    Returns:
        ``(new_messages, removed_count)``；未命中返回 ``None``。
    """
    entry = prepared.take(messages)
    if entry is None:
        return None
    # P1-A: 换入时保留尾部不得超过准入预算的 40%（仿 opencode）。
    if admission_limit and admission_limit > 0:
        tail_tokens = estimate_messages_tokens(
            list(messages[entry.compress_end :])
        )
        if tail_tokens > admission_limit * _PREPARED_TAIL_MAX_RATIO:
            logger.warning(
                "[P1-A] session=%s 预计算保留尾部过大（%s tok > %.0f%% 准入），"
                "丢弃候选",
                _safe_log_field(entry.session_id),
                tail_tokens,
                _PREPARED_TAIL_MAX_RATIO * 100,
            )
            return None
    shadowed = list(messages[: entry.compress_end])
    try:
        summary_msg = build_summary_message(entry.digest, shadowed)
    except Exception as exc:
        logger.warning(
            "[M1] session=%s 预计算摘要不可用(%s)，退回同步压缩",
            _safe_log_field(entry.session_id),
            exc,
        )
        return None
    new_messages = [summary_msg] + list(messages[entry.compress_end :])
    probe = post_compaction_validate(new_messages)
    if not probe.healthy:
        logger.warning(
            "[M1] session=%s 预计算压缩后健康验证失败(%s)，退回同步压缩",
            _safe_log_field(entry.session_id),
            probe.reason,
        )
        return None
    # P1-A: 命中预计算不等于可提交——产物必须达到准入线。
    if not _admit_compaction_result(
        new_messages, estimate_messages_tokens(messages), admission_limit
    ):
        logger.warning(
            "[P1-A] session=%s 预计算摘要未达准入，退回同步压缩",
            _safe_log_field(entry.session_id),
        )
        return None
    return new_messages, entry.compress_end


async def _compact_session_messages(
    messages: List[DbMessage],
    llm_complete: Optional[Callable[[str], Any]],
    prefix_client: Any,
    keep_recent_tokens: int,
    focus_topic: Optional[str],
    admission_limit: Optional[int] = None,
) -> Tuple[List[Any], int, str]:
    """prefix 复用 → 字符串摘要 → 确定性底座 → 机械截断（永不抛错）。

    P1-A: ``admission_limit`` 给定后，每级产物必须回到准入线以内且小于
    压缩前估算才提交；否则降级下一级。mode 为
    ``"prefix" | "string" | "floor" | "mechanical"``。
    """
    before_tokens = estimate_messages_tokens(messages)
    if prefix_client is not None:
        # P2-B: prefix 候选阶梯 H0 → Htrim → Hall（超输入上限时先裁剪摘要
        # 输入视图，而不是直接放弃真实前缀复用）。
        prefix_candidates = prefix_summary_candidates(
            messages, resolve_prefix_compact_max_input_tokens()
        )
        for candidate in prefix_candidates:
            try:
                result, removed = await compact_messages_with_prefix(
                    candidate,
                    prefix_client,
                    focus_topic=focus_topic,
                    keep_recent_tokens=keep_recent_tokens,
                )
                if _admit_compaction_result(result, before_tokens, admission_limit):
                    return result, removed, "prefix"
            except CompactionError as exc:
                logger.warning("[M8] 前缀复用压缩失败，回退字符串摘要: %s", exc)
    if llm_complete is not None:
        try:
            result, removed = await compact_messages(
                messages,
                llm_complete,
                focus_topic=focus_topic,
                keep_recent_tokens=keep_recent_tokens,
            )
            if _admit_compaction_result(result, before_tokens, admission_limit):
                return result, removed, "string"
        except CompactionError as exc:
            logger.warning("[M8] LLM 摘要失败，降级确定性底座: %s", exc)
    result, removed = compact_floor_only(
        messages, keep_recent_tokens=keep_recent_tokens
    )
    if _admit_compaction_result(result, before_tokens, admission_limit):
        return result, removed, "floor"
    logger.warning("[P1-A] 确定性底座仍未达准入，退回机械截断")
    result, removed = mechanical_compact(messages, retain_count=DEFAULT_KEEP_RECENT)
    return result, removed, "mechanical"


async def _maybe_auto_compact_session(
    session_id: str,
    llm_config: Optional[Dict],
    retry_callback: Optional[Callable[[Any], None]] = None,
    query: Optional[str] = None,
    context_window: Optional[int] = None,
    tools_tokens: int = 0,
) -> Dict[str, int] | None:
    """聊天请求层的自动压缩钩子（M4）。

    在 run_loop 之前检查会话历史：达到压缩阈值时先压缩再继续。
    LLM 客户端优先用本次请求自带的 llm_config（与聊天同配置），
    缺省时回退到 app_settings 里的持久化配置。

    L1 (2026-09-06)：producer 现在把持久化历史注入本轮 LLM 请求，压缩
    直接决定每轮请求的上下文长度 —— 本函数因此必须在历史加载之前调用。
    调用顺序约定见 producer 内注释。

    本函数**可以抛 CompactionError / 其他异常**——调用方（producer）
    统一 try/except：压缩失败只记日志，绝不阻塞聊天。

    Args:
        session_id: 会话 id
        llm_config: LLM 配置（与聊天同配置）
        retry_callback: 重试回调
        query: M3。本轮用户输入。用于提取 focus_topic，让摘要优先保留
            与该主题相关的信息。None 或空串时跳过 focus 指令。
        context_window: 本轮有效上下文窗口（token）。None 表示未知——此时
            压缩阈值回退旧口径 18k。
        tools_tokens: 本轮工具 schema 的 token 开销，用于把阈值算准。

    Returns:
        压缩成功时返回 ``{"before": int, "after": int, "removed": int}``；
        未达到阈值或无 LLM 配置时返回 ``None``。
    """
    message_repo = MessageRepository()
    # Task 12 (context-isolation): 压缩只对当前 segment 起作用——
    # 历史 segment 已被 advance_segment() 封存成 topic_separator + 摘要续接,
    # 旧 segment 的对话本来就不会再注入本轮 LLM 请求, 没有压缩必要.
    # 用 get_by_session 会把多个 segment 一起塞进 LLM 摘要 prompt, 浪费 token
    # 且破坏"segment 间互相隔离"的口径.
    # 2026-09 修复: producer 是 async task, 全量历史读是秒级同步 IO,
    # 直接跑在事件循环上会冻结所有并发流的 NDJSON attach 与 HTTP 路由。
    # py_compat.to_thread: py3.8 无 asyncio.to_thread（win7 同步预铺）
    messages = await to_thread(lambda: message_repo.get_active_segment(session_id))
    # max_tokens 缺省时 LLMConfig 会用默认 4096；阈值必须按同一预留计算，
    # 否则窗口派生阈值高出机械预算 4096，机械截断会先于 LLM 摘要触发。
    max_output_tokens = (llm_config or {}).get("max_tokens")
    if not max_output_tokens:
        from backend.core.legacy.llm_client import LLMConfig

        max_output_tokens = LLMConfig.max_tokens
    threshold = default_compact_threshold(
        context_window=context_window,
        max_output_tokens=max_output_tokens,
        tools_tokens=tools_tokens,
    )
    # P1: 保留区 token 预算（预计算与真实压缩必须同口径，否则切点对不上）
    keep_recent_tokens = resolve_keep_recent_tokens(threshold)
    prepared = _get_prepared_compaction(session_id)

    # M3(v6)：从用户 query 提取焦点主题，让摘要优先保留相关信息
    focus_topic = None
    if query:
        from backend.chat.focus_topic import extract_focus_topic
        focus_topic = extract_focus_topic(query)

    if not should_compact(messages, threshold=threshold):
        # M1(v6)：还没到压缩阈值，但已进入"准备区"（阈值以下 12% 以内）——
        # 后台异步预计算一次摘要，让下一轮真正触发压缩时能直接复用，
        # 省掉一次同步 LLM 等待（压缩调用实测可达数十秒）。
        if (
            len(messages) >= MIN_COMPACT_MESSAGE_COUNT
            and prepared.should_prepare(estimate_messages_tokens(messages), threshold)
        ):
            if not _prepared_cache_warm(messages):
                logger.info(
                    "[P1-A] session=%s 会话空闲超过缓存 TTL，跳过预计算",
                    _safe_log_field(session_id),
                )
                return None
            llm_complete = _resolve_compaction_llm_callable(llm_config, retry_callback)
            if llm_complete is not None:
                await prepared.maybe_start_background_pass(
                    messages,
                    llm_complete,
                    focus_topic=focus_topic,
                    keep_recent_tokens=keep_recent_tokens,
                )
            else:
                logger.info(
                    "[M1] session=%s 进入准备区但无 LLM 配置，跳过预计算",
                    _safe_log_field(session_id),
                )
        return None

    prefix_client: Any = None
    if llm_config:
        from backend.core.legacy.llm_client import LLMClient, LLMConfig

        compaction_client = LLMClient(LLMConfig(**llm_config))
        prefix_client = compaction_client
        if retry_callback is None:
            llm_complete = compaction_client.complete
        else:

            async def _complete_with_retry(prompt: str) -> str:
                return await compaction_client.complete(
                    prompt, retry_callback=retry_callback
                )

            llm_complete = _complete_with_retry
    else:
        llm_complete = _build_compaction_llm_callable(retry_callback)
    if llm_complete is None:
        logger.info(
            "[M4] session=%s 达到压缩阈值但无 LLM 配置, 跳过自动压缩",
            _safe_log_field(session_id),
        )
        safe_record_compaction_event(
            CompactionEvent(
                kind=CompactionEventKind.SUMMARY,
                trigger=CompactionTrigger.TURN_THRESHOLD,
                outcome=CompactionOutcome.SKIPPED,
                tokens_before=estimate_messages_tokens(messages),
                layers_applied=(),
                timestamp=time.time(),
                session_id=session_id,
            )
        )
        return None

    before_count = len(messages)
    tokens_before = estimate_messages_tokens(messages)
    # P0: 压缩守卫从"只告警"升级为拦截 —— 处于快速回填冷却期或连续回填
    # 超限时，跳过 prepared/LLM 摘要，直接走零 LLM 的确定性 floor。仍然
    # 收缩上下文（而不是什么都不做），避免超预算请求直进 provider。
    guard = _get_compaction_guard(session_id)
    guard_reason = guard.llm_blocked_reason()
    spliced = None
    if guard_reason is None:
        spliced = _try_splice_prepared(
            prepared, messages, admission_limit=threshold
        )
    else:
        logger.warning(
            "[M3] session=%s 压缩守卫拦截 LLM 摘要（%s），改用确定性底座",
            _safe_log_field(session_id),
            guard_reason,
        )
    kind = (
        CompactionEventKind.PREPARED
        if spliced is not None
        else CompactionEventKind.SUMMARY
    )
    trigger = (
        CompactionTrigger.PREPARED_SPLICE
        if spliced is not None
        else CompactionTrigger.TURN_THRESHOLD
    )
    layers = ("prepared_splice",) if spliced is not None else ("llm_compact",)
    used_llm = spliced is not None
    compact_mode = "prepared" if spliced is not None else "llm"
    _started = time.monotonic()
    try:
        if guard_reason is not None:
            new_messages, removed_count = compact_floor_only(
                messages, keep_recent_tokens=keep_recent_tokens
            )
            compact_mode = "guard_floor"
            used_llm = False
        elif spliced is not None:
            new_messages, removed_count = spliced
        else:
            new_messages, removed_count, compact_mode = await _compact_session_messages(
                messages,
                llm_complete,
                prefix_client,
                keep_recent_tokens,
                focus_topic,
                admission_limit=threshold,
            )
            used_llm = compact_mode != "floor"
        running_work_note = render_running_work(session_id)
        after = await to_thread(
            lambda: _persist_compaction(
                session_id,
                messages,
                new_messages,
                removed_count,
                running_work_note=running_work_note,
            )
        )
    except Exception as exc:
        safe_record_compaction_event(
            CompactionEvent(
                kind=kind,
                trigger=trigger,
                outcome=CompactionOutcome.FAILED,
                tokens_before=tokens_before,
                tokens_after=tokens_before,
                layers_applied=(),
                timestamp=time.time(),
                session_id=session_id,
                duration_ms=int((time.monotonic() - _started) * 1000),
                failure_class=type(exc).__name__,
            )
        )
        raise
    if spliced is None:
        kind = (
            CompactionEventKind.SUMMARY if used_llm else CompactionEventKind.MECHANICAL
        )
        if compact_mode == "prefix":
            layers = ("llm_prefix_compact",)
        elif compact_mode == "string":
            layers = ("llm_compact",)
        elif compact_mode == "guard_floor":
            layers = ("guard_floor",)
        elif compact_mode == "mechanical":
            layers = ("mechanical_fallback",)
        else:
            layers = ("floor_fallback",)
    safe_record_compaction_event(
        CompactionEvent(
            kind=kind,
            trigger=trigger,
            outcome=CompactionOutcome.COMMITTED,
            tokens_before=tokens_before,
            tokens_after=estimate_messages_tokens(new_messages),
            layers_applied=layers,
            timestamp=time.time(),
            session_id=session_id,
            duration_ms=int((time.monotonic() - _started) * 1000),
        )
    )
    # M3: 记录压缩节奏，识别 rapid refill（压完又被快速填满）。
    if guard.rapid_refill():
        logger.warning(
            "[M3] session=%s 压缩后上下文被快速回填，压缩收益可能有限",
            _safe_log_field(session_id),
        )
    guard.record()
    if guard.is_looping():
        logger.warning(
            "[M3] session=%s 近期连续压缩多次（疑似 rapid refill 死循环），"
            "建议开启新会话",
            _safe_log_field(session_id),
        )
    logger.info(
        "[M4] session=%s 自动压缩完成: removed=%s after=%s",
        _safe_log_field(session_id),
        removed_count,
        after,
    )
    return {"before": before_count, "after": after, "removed": removed_count}


def _auto_checkpoint_if_enabled(session_id: str) -> str | None:
    """round5 批次 B-2: 发送前自动快照（偏好 "auto_checkpoint" 缺省/"1" 时）。

    在 run 开始前为会话绑定的工作区打一份 checkpoint，提供"整轮改动
    一键回滚"安全网。设计口径：

    - **默认开**（偏好缺省即开启；仅显式 "0" 关闭）——安全网类开关，
      2026-09-18 默认值收口时从"默认关"翻转；
    - 全程 fail-open：任何一步（偏好读 / 绑定 / zip）失败只记 debug，
      返回 None，绝不阻塞聊天流；
    - 快照即 CheckpointCreateTool（与 U2' 面板同一实现口径，受 8MiB/
      256MiB/10 份保留上限约束）。

    Returns:
        成功时的 checkpoint_id；未启用/未绑定/失败均为 None。

    注意：zip 大工作区是秒级同步操作，producer 侧须经 ``run_in_executor``
    调用本函数，不要在事件循环内直接 await。
    """
    try:
        from backend.data.settings_repo import SettingsRepository

        enabled = SettingsRepository().get("auto_checkpoint")
        if enabled == "0":
            return None
        from backend.office.session_workspace import get_workspace_binding

        root = get_workspace_binding(get_database().get_connection(), session_id)
        if root is None or not root.workspace_path:
            return None
        from backend.domain.tool_policy import ToolPolicy
        from backend.tools.checkpoint_tool import CheckpointCreateTool

        result = CheckpointCreateTool(ToolPolicy(workspace_root=root.workspace_path)).execute()
        if not result.success:
            logger.debug(
                "[B-2] session=%s 自动快照失败: %s",
                _safe_log_field(session_id),
                result.error,
            )
            return None
        content = result.content if isinstance(result.content, dict) else {}
        checkpoint_id = str(content.get("checkpoint_id", ""))
        logger.info(
            "[B-2] session=%s 发送前自动快照: %s files=%s",
            _safe_log_field(session_id),
            checkpoint_id,
            content.get("files"),
        )
        return checkpoint_id or None
    except Exception as checkpoint_err:  # noqa: BLE001 — fail-open
        logger.debug(
            "[B-2] session=%s 自动快照异常(忽略): %s",
            _safe_log_field(session_id),
            checkpoint_err,
        )
        return None


# ===== WS-C P0-2: 统一记忆写入路径 (legacy /chat/stream) =====
#: 工作记忆压缩阈值（token）—— 与 MemoryAdapter.compress 的 3000 口径一致。
_WORKING_COMPRESS_THRESHOLD_TOKENS = 3000


async def _record_legacy_working_memory(
    request_id: str,
    session_id: str,
    user_text: str,
    assistant_text: str,
    segment_id: int = 0,
) -> None:
    """把一轮对话写入工作记忆；超过阈值时压缩成会话摘要（best-effort）。

    主聊天流此前从不写 WorkingMemory（只有 legacy 非流式 agent 会写），
    导致工作记忆恒空、ConsolidationPipeline 永不触发、session_summaries
    永远没有行。这里对齐 legacy agent 的写入语义，并复用既有压缩管道。
    """
    try:
        mm = get_memory_manager()
        if not segment_id:
            try:
                segment_id = int(
                    MessageRepository().get_active_segment_id(session_id) or 0
                )
            except Exception:  # noqa: BLE001 — 段 id 解析失败按 0 处理
                segment_id = 0
        if user_text:
            mm.add_to_working(
                "user", user_text, session_id=session_id, segment_id=segment_id
            )
        if assistant_text:
            mm.add_to_working(
                "assistant",
                assistant_text,
                session_id=session_id,
                segment_id=segment_id,
            )
        if mm.working.total_tokens_for(session_id) > _WORKING_COMPRESS_THRESHOLD_TOKENS:
            await mm.consolidate(session_id)
    except Exception as exc:  # noqa: BLE001 — 记忆写入不得影响聊天
        logger.warning(f"[REQ {request_id}] legacy 工作记忆写入失败(忽略): {exc}")


async def _extract_legacy_chat_memory(
    request_id: str,
    session_id: str,
    user_text: str,
    assistant_text: str,
    agent_id: str = "primary",
) -> None:
    """legacy /chat/stream 在 assistant 消息落盘后 best-effort 提取记忆。

    记忆提取异步化：本函数只做廉价装配（读 autoMemory 开关、构建
    MemoryAdapter / MemoryExtractor），然后把耗时的 LLM 提取投递到
    后台队列（``get_memory_extraction_queue().submit``），由单 worker
    串行消费，不阻塞流式请求收尾。

    - 开关：读 app_settings.autoMemory, 缺省 True（与前端 defaultSettings
      及 hex 路径"有 memory 即写"的现行行为一致）。
    - 实例：get_memory_manager() 全局单例 + MemoryAdapter 包装（与
      main.py hex 装配方式一致）；提取 LLM 复用 HttpxLLMAdapter,
      调用失败时 MemoryExtractor 内部降级为关键词提取。
    - 函数保持 async 签名（调用点 await 不变），但 submit 非阻塞,
      装配完立即返回。
    - 任何异常只 warning 绝不外抛——记忆写入不得影响已完成的流式响应。
    - ``agent_id``：M3-Task 4 新增；记忆写入归会话专家的私有层。
    """
    try:
        from backend.data.settings_repo import SettingsRepository

        settings = SettingsRepository().get_json("app_settings")
        enabled = True
        if isinstance(settings, dict):
            enabled = bool(settings.get("autoMemory", True))
        if not enabled:
            return

        # 工作记忆接线（2026-12-10 P0）：主聊天流此前不写 WorkingMemory，
        # 导致工作记忆恒空、3000-token 压缩与 session_summaries 永不触发。
        await _record_legacy_working_memory(
            request_id, session_id, user_text, assistant_text
        )

        from backend.adapters.out.memory.adapter import MemoryAdapter

        # 记忆提取异步化：廉价装配（读设置/建 adapter）仍在本函数内完成，
        # 仅把耗时的 LLM 提取投递到后台队列，不阻塞流式请求收尾。
        from backend.application.services.chat_service import _pop_env_observations
        from backend.memory.async_extractor import (
            ExtractionRequest,
            get_memory_extraction_queue,
        )
        from backend.memory.extractor import MemoryExtractor
        from backend.orchestration.llm_factory import build_httpx_adapter_from_settings

        get_memory_extraction_queue().submit(
            ExtractionRequest(
                memory_port=MemoryAdapter(get_memory_manager()),
                extractor=MemoryExtractor(llm_client=build_httpx_adapter_from_settings()),
                user_text=user_text,
                assistant_text=assistant_text,
                session_id=session_id,
                enabled=True,
                tool_observations=_pop_env_observations(session_id),
                agent_id=agent_id,
            )
        )
    except Exception as exc:
        logger.warning(
            f"[REQ {request_id}] legacy 记忆提取失败(忽略, 不影响聊天): {exc}"
        )
# ===== WS-C P0-2 END =====
