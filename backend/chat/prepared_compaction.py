"""M1(v6)：预计算压缩（Prepared Compaction）。

对标 ``hermes-agent`` 的 ``agent/prepared_compaction.py``：当上下文压力进入
压缩阈值的最后 12%（"准备区"）时，后台异步跑一次摘要**预计算**；真正触发
压缩的那一轮若被摘要的消息还是同一批，直接复用预计算结果 —— 省掉一次同步
LLM 等待（实测压缩调用可达数十秒到分钟级，见 legacy_routes 压缩重试注释）。

对标实现的三条关键语义
----------------------
1. **固定窗口**：预计算覆盖的是 ``messages[:compress_end]`` 这段前缀。
   压缩真正发生时**不重新切点** —— 预计算摘要替换的就是这一段，之后到达
   的消息原样留在尾部（hermes: "the candidate boundary is the tail's start"）。
2. **身份校验**：只有"还是同一批消息"才复用。持久化消息用 durable id
   作证；没有 durable id 的调用方历史（裸 dict）退化为内容摘要比对。
3. **不重做**：命中即用，错过就退回同步压缩 —— 绝不"把摘要重算一遍"。

职责边界
--------
本模块只负责「算摘要 + 校验身份 + 判定命中」。摘要正文的落盘、续接消息
拼装、P1-3「摘要必须更小」校验、M5 文件操作元数据，都复用
``backend.chat.compaction`` 的既有实现，避免两处逻辑漂移。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from dataclasses import dataclass
from typing import Awaitable, Callable, Optional, Sequence, Tuple

from backend.chat.compaction import (
    DEFAULT_KEEP_RECENT,
    DEFAULT_MAX_SUMMARY_TRANSCRIPT_CHARS,
    build_compaction_prompt,
    extract_previous_summary,
    split_for_compaction,
)
from backend.chat.compaction_support import MessageLike, msg_content, msg_field, msg_role
from backend.chat.summary_audit import audit_with_repair

logger = logging.getLogger(__name__)

#: 准备区宽度：压力进入阈值的最后 12% 时启动后台预计算。
PREPARE_BAND_RATIO = 0.12

#: 全进程同时运行的后台预计算上限（防止预计算本身打爆 provider 配额）。
MAX_CONCURRENT_PASSES = 2

#: 预计算失败后的退避时长（秒）—— 失败多半是 provider 侧问题，立刻重试无意义。
FAILED_PASS_BACKOFF_SECONDS = 60.0

#: P1-A: 连续失败达到该值后停用预计算（直到一次成功压缩重置）。
MAX_CONSECUTIVE_FAILURES = 2
#: P1-A: 失败退避上限（秒）；退避按 60→120→240→… 指数增长并封顶。
MAX_FAILED_BACKOFF_SECONDS = 300.0

#: 摘要回调签名：``async (prompt) -> digest``
LLMComplete = Callable[[str], Awaitable[str]]

#: 单条消息的身份三元组：``(role, 身份指纹, tool_call_id)``
MessageIdentity = Tuple[str, str, str]


# ---- 消息身份 ----------------------------------------------------------------


def _durable_id(msg: MessageLike) -> str:
    """持久化消息的稳定 id；裸 dict 无此字段时返回空串。"""
    value = msg_field(msg, "id")
    return str(value) if value else ""


def _tool_call_ids(msg: MessageLike) -> str:
    """消息发出的 tool_call id 列表（逗号分隔）。

    ORM 里 ``tool_calls`` 存的是 JSON 字符串，dict 里是对象数组 —— 两种形态
    都要能读。无法解析时退化为内容摘要，至少保证"变了就能看出来"。
    """
    calls = msg_field(msg, "tool_calls")
    if not calls:
        return ""
    if isinstance(calls, str):
        try:
            calls = json.loads(calls)
        except (ValueError, TypeError):
            return hashlib.blake2b(
                calls.encode("utf-8", errors="replace"), digest_size=8
            ).hexdigest()
    if not isinstance(calls, (list, tuple)):  # noqa: UP038 — py38 运行期 isinstance 不支持 X | Y
        return ""
    ids = []
    for call in calls:
        if isinstance(call, dict):
            ids.append(str(call.get("id") or ""))
        else:
            ids.append(str(getattr(call, "id", "") or ""))
    return ",".join(ids)


def message_identity(msg: MessageLike) -> MessageIdentity:
    """消息身份：优先用 durable id，没有则用内容摘要。

    durable id 存在时不做文本比对 —— 会话消息落库后 id 不变，插件就地改写
    文本也不影响"还是同一批消息"的判定。
    """
    role = msg_role(msg)
    tool_call_id = str(msg_field(msg, "tool_call_id") or "")
    durable = _durable_id(msg)
    if durable:
        return (role, durable, tool_call_id)
    payload = "\x1f".join(
        [role, tool_call_id, _tool_call_ids(msg), msg_content(msg)]
    )
    digest = hashlib.blake2b(
        payload.encode("utf-8", errors="replace"), digest_size=8
    ).hexdigest()
    return (role, digest, tool_call_id)


def prefix_identities(
    messages: Sequence[MessageLike], end: int
) -> Tuple[MessageIdentity, ...]:
    """``messages[:end]`` 中每条消息的身份。"""
    return tuple(message_identity(msg) for msg in messages[:end])


def identities_match(
    identities: Tuple[MessageIdentity, ...], messages: Sequence[MessageLike]
) -> bool:
    """预计算覆盖的消息是否还是同一批。"""
    if len(messages) < len(identities):
        return False
    return all(
        expected == message_identity(messages[index])
        for index, expected in enumerate(identities)
    )


# ---- 预计算状态 --------------------------------------------------------------


@dataclass(frozen=True)
class PreparedSummary:
    """一次后台预计算产出的摘要。

    Attributes:
        session_id: 归属会话（跨会话绝不复用）。
        compress_end: 覆盖的消息条数 —— 命中时 ``messages[:compress_end]``
            被摘要替换，其后的消息原样保留。
        identities: 覆盖范围内每条消息的身份，用于命中校验。
        digest: LLM 生成的摘要正文（不含续接前缀）。
        created_at: 生成时间戳。
    """

    session_id: str
    compress_end: int
    identities: Tuple[MessageIdentity, ...]
    digest: str
    created_at: float


#: 全进程在跑的后台预计算计数（事件循环单线程，增减不需要额外同步）。
_active_passes = 0


def _acquire_slot() -> bool:
    """占用一个预计算槽位；槽位满时返回 False（不排队）。"""
    global _active_passes
    if _active_passes >= MAX_CONCURRENT_PASSES:
        return False
    _active_passes += 1
    return True


def _release_slot() -> None:
    global _active_passes
    if _active_passes > 0:
        _active_passes -= 1


class PreparedCompaction:
    """单会话的预计算压缩状态。

    生命周期与一次会话等长：会话结束/上下文重置时调用 :meth:`discard`。
    """

    def __init__(self, session_id: str) -> None:
        self._session_id = session_id
        self._entry: Optional[PreparedSummary] = None
        self._task: Optional[asyncio.Future] = None
        self._retry_after: float = 0.0
        self._consecutive_failures: int = 0

    @property
    def has_candidate(self) -> bool:
        """是否已有可复用的预计算摘要。"""
        return self._entry is not None

    @property
    def pass_running(self) -> bool:
        """后台预计算是否仍在跑。"""
        return self._task is not None and not self._task.done()

    def in_prepare_band(self, current_tokens: int, threshold_tokens: int) -> bool:
        """压力是否已进入准备区（阈值以下 12% 以内）。"""
        if threshold_tokens <= 0 or current_tokens <= 0:
            return False
        floor = int(threshold_tokens * (1.0 - PREPARE_BAND_RATIO))
        return current_tokens >= floor

    def should_prepare(self, current_tokens: int, threshold_tokens: int) -> bool:
        """本地预判是否值得启动一次后台预计算（无 IO，调用方据此省掉装配成本）。"""
        if self._entry is not None or self.pass_running:
            return False
        if self._consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
            return False
        if time.monotonic() < self._retry_after:
            return False
        return self.in_prepare_band(current_tokens, threshold_tokens)

    async def maybe_start_background_pass(
        self,
        messages: Sequence[MessageLike],
        llm_complete: LLMComplete,
        keep_recent: int = DEFAULT_KEEP_RECENT,
        previous_summary: Optional[str] = None,
        focus_topic: Optional[str] = None,
        keep_recent_tokens: Optional[int] = None,
    ) -> bool:
        """在准备区启动一次后台预计算。

        Args:
            messages: 当前完整消息列表。
            llm_complete: ``async (prompt) -> digest`` 摘要回调。
            keep_recent: 保留最近 N 条不摘要（须与真正压缩时一致，否则
                切点对不上，指纹永远不命中）。
            previous_summary: 增量合并用的旧摘要。
            focus_topic: M3 焦点主题。
            keep_recent_tokens: P1。保留区 token 预算，须与真正压缩时一致。

        Returns:
            True 表示已启动后台任务；False 表示本次不启动（已有候选 /
                上一次仍在跑 / 退避中 / 槽位满 / 无可摘要内容）。
        """
        if self._entry is not None or self.pass_running:
            return False
        if self._consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
            return False
        if time.monotonic() < self._retry_after:
            return False

        to_summarize, _kept = split_for_compaction(
            messages, keep_recent, keep_recent_tokens
        )
        if not to_summarize:
            return False
        end = len(to_summarize)
        identities = prefix_identities(messages, end)

        if not _acquire_slot():
            logger.debug("prepared compaction: 槽位已满，跳过本轮预计算")
            return False

        self._task = asyncio.ensure_future(
            self._run_pass(
                to_summarize, identities, end, llm_complete, previous_summary, focus_topic
            )
        )
        # 槽位释放在 done callback 里做（而非 _run_pass 的 finally），
        # 保证任务被 cancel 但尚未启动时 finally 不执行也不泄漏槽位。
        self._task.add_done_callback(self._on_task_done_release)
        return True

    async def _run_pass(
        self,
        to_summarize: Sequence[MessageLike],
        identities: Tuple[MessageIdentity, ...],
        end: int,
        llm_complete: LLMComplete,
        previous_summary: Optional[str],
        focus_topic: Optional[str],
    ) -> None:
        try:
            # 与 compact_messages 一致：未显式给旧摘要时，从被摘要前缀里探测，
            # 走增量合并路径（省 token）。
            prev = (
                previous_summary
                if previous_summary is not None
                else extract_previous_summary(to_summarize)
            )
            prompt = build_compaction_prompt(
                to_summarize,
                previous_summary=prev,
                focus_topic=focus_topic,
                max_transcript_chars=DEFAULT_MAX_SUMMARY_TRANSCRIPT_CHARS,
            )
            digest = await llm_complete(prompt)
            if not digest or not str(digest).strip():
                self._mark_failed("空摘要")
                return
            # P1-A: 预计算摘要同样过质量审计（fail-open，不阻断）。
            digest = await audit_with_repair(
                str(digest),
                to_summarize,
                incremental=bool(prev),
                repair_call=lambda instruction: llm_complete(
                    prompt + "\n\n" + instruction
                ),
            )
            self._entry = PreparedSummary(
                session_id=self._session_id,
                compress_end=end,
                identities=identities,
                digest=str(digest),
                created_at=time.time(),
            )
            logger.info(
                "prepared compaction: session=%s 预计算完成（覆盖 %d 条）",
                self._session_id,
                end,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._mark_failed(str(exc))
            logger.warning(
                "prepared compaction: session=%s 预计算失败: %s", self._session_id, exc
            )

    def _on_task_done_release(self, task: asyncio.Future) -> None:
        """取出后台任务的异常 + 释放槽位。

        槽位在此释放（而非 _run_pass 的 finally），保证任务被 cancel 但
        尚未进入事件循环时 finally 不执行也不会泄漏。
        """
        _release_slot()
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            logger.warning("prepared compaction: 后台任务异常: %s", exc)

    def _mark_failed(self, reason: str) -> None:
        """失败后进入指数退避，并在连续失败超限后停用预计算。"""
        self._consecutive_failures += 1
        backoff = FAILED_PASS_BACKOFF_SECONDS * (
            2 ** (self._consecutive_failures - 1)
        )
        self._retry_after = time.monotonic() + min(
            backoff, MAX_FAILED_BACKOFF_SECONDS
        )
        logger.debug(
            "prepared compaction: session=%s 进入退避(第 %d 次): %s",
            self._session_id,
            self._consecutive_failures,
            reason,
        )

    def note_compaction_completed(self) -> None:
        """一次压缩成功落盘后调用：清空失败预算与退避（P1-A）。"""
        self._consecutive_failures = 0
        self._retry_after = 0.0

    def take(self, messages: Sequence[MessageLike]) -> Optional[PreparedSummary]:
        """取走可复用的预计算摘要。

        命中条件：预计算覆盖的前 ``compress_end`` 条消息身份未变。取走后
        候选被清空 —— 一个摘要只服务一次压缩。
        """
        entry = self._entry
        self._entry = None
        if entry is None:
            return None
        if not identities_match(entry.identities, messages):
            logger.info(
                "prepared compaction: session=%s 指纹不匹配，退回同步压缩",
                self._session_id,
            )
            return None
        logger.info(
            "prepared compaction: session=%s 命中预计算摘要（覆盖 %d 条）",
            self._session_id,
            entry.compress_end,
        )
        return entry

    def discard(self, reason: str = "") -> None:
        """丢弃候选并取消正在跑的后台任务（会话边界 / 上下文重置）。"""
        self._entry = None
        self._consecutive_failures = 0
        task = self._task
        self._task = None
        if task is not None and not task.done():
            task.cancel()
        if reason:
            logger.debug("prepared compaction: session=%s 丢弃候选: %s", self._session_id, reason)


__all__ = [
    "FAILED_PASS_BACKOFF_SECONDS",
    "LLMComplete",
    "MAX_CONSECUTIVE_FAILURES",
    "MAX_CONCURRENT_PASSES",
    "MAX_FAILED_BACKOFF_SECONDS",
    "MessageIdentity",
    "PREPARE_BAND_RATIO",
    "PreparedCompaction",
    "PreparedSummary",
    "identities_match",
    "message_identity",
    "prefix_identities",
]
