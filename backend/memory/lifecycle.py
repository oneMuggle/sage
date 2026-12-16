"""MemoryLifecycleManager: wrap MemoryManager with hook-based observability.

Inspired by Hermes Agent's MemoryProvider lifecycle (initialize →
system_prompt_block → prefetch → sync_turn → on_session_end →
on_pre_compress). See docs/superpowers/specs/2026-08-04-auto-memory-wiring-design.md

Phase 1 (Task 2 — Gap B): auto_memory preference gate.
Phase 2 (Task 4 — Gap A): on_turn_complete / on_session_end / on_pre_compress
hook entry points + ``memory_written`` / ``session_ended`` / ``pre_compress``
event emission via ``HookRegistry``.
"""

from __future__ import annotations

import asyncio
import functools
import inspect
import logging
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, List, Optional, Tuple

from backend.memory.manager import classify_memory_type

logger = logging.getLogger(__name__)

# 注入 LLM 提取器的「已知事实」条数上限——太少去重不生效，太多撑爆 prompt。
KNOWN_FACTS_RECALL_LIMIT = 8

#: 画像 known-facts 最多追加条数（避免撑爆提取 prompt）。
PROFILE_KNOWN_FACTS_LIMIT = 4


def _supports_kwarg(func: Any, name: str) -> bool:
    """Whether ``func`` accepts the keyword argument ``name``.

    用于兼容旧的 extractor 实现——它们的 ``extract`` 只有两参签名，
    直接传 ``existing_facts=`` 会抛 TypeError 并中断整轮事实抽取。
    """
    try:
        sig = inspect.signature(func)
    except (TypeError, ValueError):
        return False
    if name in sig.parameters:
        return True
    return any(p.kind is inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())



def utcnow() -> datetime:
    """Timezone-aware UTC now — keeps event timestamps unambiguous."""
    return datetime.now(timezone.utc)  # noqa: UP017 — py38: datetime.UTC is 3.11+


@dataclass
class MemoryWriteEvent:
    """Emitted per fact written by ``on_turn_complete``.

    ``turn_id`` carries the current turn's id so downstream watchers (e.g.
    audit logs, UI toasts, background review) can correlate the fact with
    the message that produced it.
    """

    memory_id: str
    content: str
    memory_type: str
    memory_category: str
    session_id: str
    turn_id: Optional[str]
    timestamp: datetime


@dataclass
class SessionEndEvent:
    """Emitted after ``memory.consolidate`` runs for a session."""

    session_id: str
    timestamp: datetime


@dataclass
class PreCompressEvent:
    """Emitted after ``memory.snapshot`` runs for a session."""

    session_id: str
    timestamp: datetime


class MemoryLifecycleManager:
    """Wrap MemoryManager with hooks; never raise into ChatService.

    Two surfaces today:
    - ``is_auto_memory_enabled()``: 30s-cached read of the ``auto_memory``
      preference. Defaults to True (backward-compatible — existing users see
      no behavior change). Read errors are logged and treated as True so a
      failing preferences table can never block ChatService.
    - ``invalidate_auto_memory_cache()``: test/debug helper that forces the
      next ``is_auto_memory_enabled()`` call to re-read.

    Hook surface (``on_turn_complete`` / ``on_session_end`` /
    ``on_pre_compress``) is wired to ``HookRegistry`` and emits
    ``memory_written`` / ``session_ended`` / ``pre_compress`` events;
    all three are non-raising by contract.
    """

    _AUTO_MEMORY_TTL = 30.0
    _AUTO_MEMORY_KEY = "auto_memory"
    _MEMORY_RETRIEVAL_KEY = "memory_retrieval"

    def __init__(
        self,
        memory_manager: Any,
        hooks: Any,
        preferences_repo: Any,
        extractor: Optional[Any] = None,
    ) -> None:
        self._memory = memory_manager
        self._hooks = hooks
        self._prefs = preferences_repo
        self._auto_memory_cache: Optional[bool] = None
        self._cache_timestamp: float = 0.0
        self._memory_retrieval_cache: Optional[bool] = None
        self._retrieval_cache_timestamp: float = 0.0
        self._current_turn_id: Optional[str] = None
        # F1 — MemoryExtractor produces fact dicts from a turn's messages.
        # Default to the keyword-only extractor (no LLM) so on_turn_complete
        # works out of the box; callers with an LLM may inject a richer one.
        if extractor is None:
            from backend.memory.extractor import MemoryExtractor

            extractor = MemoryExtractor(llm_client=None)
        self._extractor = extractor

    def set_current_turn(self, turn_id: str) -> None:
        self._current_turn_id = turn_id

    async def is_auto_memory_enabled(self) -> bool:
        """Read auto_memory preference with 30s cache; default True.

        Fail-open: any exception reading the preference is logged and treated
        as True. The caller (ChatService) must never be blocked by a
        preferences-table hiccup.
        """
        now = time.monotonic()
        if (
            self._auto_memory_cache is not None
            and (now - self._cache_timestamp) < self._AUTO_MEMORY_TTL
        ):
            return self._auto_memory_cache
        try:
            val = await self._prefs.get(self._AUTO_MEMORY_KEY)
        except Exception as exc:  # noqa: BLE001 — fail-open by design
            logger.warning(
                "auto_memory pref read failed, defaulting True: %s", exc
            )
            self._auto_memory_cache = True
            self._cache_timestamp = now
            return True
        enabled = True if val is None else str(val).lower() == "true"
        self._auto_memory_cache = enabled
        self._cache_timestamp = now
        return enabled

    def invalidate_auto_memory_cache(self) -> None:
        """Force next read to hit DB (debug/testing helper)."""
        self._auto_memory_cache = None
        self._cache_timestamp = 0.0

    async def is_memory_retrieval_enabled(self) -> bool:
        """Read memory_retrieval preference with 30s cache; default True.

        Important-2 (final review): the "记忆检索注入" gate is INDEPENDENT
        of ``auto_memory``. Default True (backward compatible — retrieval
        was always on before this gate existed). Fail-open: any exception
        reading the preference is logged and treated as True so a
        preferences-table hiccup can never block ChatService.
        """
        now = time.monotonic()
        if (
            self._memory_retrieval_cache is not None
            and (now - self._retrieval_cache_timestamp) < self._AUTO_MEMORY_TTL
        ):
            return self._memory_retrieval_cache
        try:
            val = await self._prefs.get(self._MEMORY_RETRIEVAL_KEY)
        except Exception as exc:  # noqa: BLE001 — fail-open by design
            logger.warning(
                "memory_retrieval pref read failed, defaulting True: %s", exc
            )
            self._memory_retrieval_cache = True
            self._retrieval_cache_timestamp = now
            return True
        enabled = True if val is None else str(val).lower() == "true"
        self._memory_retrieval_cache = enabled
        self._retrieval_cache_timestamp = now
        return enabled

    def invalidate_memory_retrieval_cache(self) -> None:
        """Force next read to hit DB (debug/testing helper)."""
        self._memory_retrieval_cache = None
        self._retrieval_cache_timestamp = 0.0

    # ------------------------------------------------------------------
    # Hook entry points (Task 4 / Gap A)
    # ------------------------------------------------------------------
    #
    # Contract: all three methods are *non-raising* — any exception thrown
    # by the underlying memory subsystem (db locked, vector store broken,
    # network failure on a remote LLM call) is logged and swallowed so the
    # caller (ChatService / EvolutionScheduler / session watchdog) is never
    # blocked by a memory hiccup.

    async def _collect_known_facts(self, user_msg: str) -> List[str]:
        """检索与本轮相关的已知事实，供提取器去重。

        之前 ``on_turn_complete`` 调用提取器时从不传 ``existing_facts``，
        导致 prompt 里的「已知事实（避免重复）」槽恒为「（无）」——LLM
        看不到已记住的内容，每轮都把同一件事当成新事实写一遍，这是记忆
        碎片化的第二个直接根因。

        这里用 ``MemoryManager.recall``（FTS5 + jieba 分词）按本轮查询
        取回最相关的 episodic / semantic 事实；``recall`` 是同步 sqlite
        调用，放进 executor 以免阻塞事件循环。任何失败都静默降级为空列表
        ——去重是锦上添花，绝不能因此中断记忆写入。
        """
        memory = self._memory
        if memory is None:
            return []
        recall = getattr(memory, "recall", None)
        if recall is None:
            return []
        query = (user_msg or "").strip()[:200]
        if not query:
            return []

        try:
            loop = asyncio.get_running_loop()
            results = await loop.run_in_executor(
                None,
                functools.partial(
                    recall,
                    query,
                    limit=KNOWN_FACTS_RECALL_LIMIT,
                    memory_types=["episodic", "semantic"],
                ),
            )
        except Exception:  # noqa: BLE001 — 去重失败可容忍，退回空列表
            logger.warning("on_turn_complete: recall known facts failed", exc_info=True)
            return []

        if not isinstance(results, dict):
            return []

        facts: List[str] = []
        for layer in ("semantic", "episodic"):
            for row in results.get(layer) or []:
                if not isinstance(row, dict):
                    continue
                content = str(row.get("content") or "").strip()
                if content:
                    facts.append(content)
        # user_profile 的项目偏好/目标/环境不经过 recall；不带上画像
        # 内容时提取器会把同一偏好每轮重新抽成新事实。
        try:
            from backend.memory.user_profile import get_user_profile

            profile_added = 0
            for entry in get_user_profile().list() or []:
                content = str(entry.get("content") or "").strip()
                if content:
                    facts.append(content)
                    profile_added += 1
                    if profile_added >= PROFILE_KNOWN_FACTS_LIMIT:
                        break
        except Exception:  # noqa: BLE001 — 画像读取失败不影响已知事实
            logger.warning("on_turn_complete: collect profile known facts failed", exc_info=True)
        return facts

    async def on_turn_complete(
        self,
        session_id: str,
        messages: list,
        source_message_id: Optional[str] = None,
        agent_id: Optional[str] = None,
    ) -> None:
        """End-of-turn hook: extract facts and emit ``memory_written``.

        Gated by ``is_auto_memory_enabled()``. Facts are extracted from the
        turn's messages via ``MemoryExtractor`` (keyword fallback by default,
        injectable for LLM-backed extraction), persisted through the real
        ``MemoryManager.aremember`` — threading ``source_turn_id`` and
        ``memory_category`` into the episodic row — and one
        ``memory_written`` event is emitted per fact tagged with the current
        turn id (set via ``set_current_turn`` earlier in the turn).

        Task 6: ``source_message_id`` (the persisted assistant/user message
        id captured by ChatService) is threaded into the episodic row so the
        Memory page's click-to-trace can highlight the exact producing
        message (Chat renders ``data-turn-id={message.id}``) — same
        capability the legacy ``_extract_and_store_memory`` path had.

        M3-Task 4: ``agent_id`` 记忆归属维度 —— 非空时写入该专家私有层，
        None 保持共享层语义（与 ``MemoryManager.aremember`` 对齐）。

        Task 2.2: 与本轮相关的已知事实被检索出来一并交给提取器，
        让 LLM 能真正看到「已经记住什么」，从而避免重复抽取。
        """
        if not await self.is_auto_memory_enabled():
            return
        user_msg, assistant_msg = self._split_messages(messages)
        existing_facts = await self._collect_known_facts(user_msg)
        try:
            facts = await self._extract_facts(user_msg, assistant_msg, existing_facts)
        except Exception as exc:  # noqa: BLE001 — never raise into caller
            logger.exception("on_turn_complete: fact extraction failed", exc_info=exc)
            return
        for fact in facts or []:
            try:
                memory_id, conflict_op = await self._persist_fact(
                    session_id,
                    fact,
                    source_message_id=source_message_id,
                    agent_id=agent_id,
                )
            except Exception as exc:  # noqa: BLE001 — one bad fact must not stop the rest
                logger.exception("on_turn_complete: persist failed", exc_info=exc)
                continue
            if not memory_id:
                continue
            try:
                await self._hooks.emit(
                    "memory_written",
                    MemoryWriteEvent(
                        memory_id=memory_id,
                        content=fact.get("content", ""),
                        memory_type=classify_memory_type(
                            "auto",
                            fact.get("importance", 5),
                            fact.get("content", ""),
                        ),
                        memory_category=fact.get("category", "project_fact"),
                        session_id=session_id,
                        turn_id=self._current_turn_id,
                        timestamp=utcnow(),
                    ),
                )
            except Exception as exc:  # noqa: BLE001 — hook failures are non-fatal
                logger.exception(
                    "on_turn_complete: emit memory_written failed", exc_info=exc
                )
            await self._notify_evolution_trigger(memory_id, conflict_op, session_id)

    async def _extract_facts(
        self,
        user_msg: str,
        assistant_msg: str,
        existing_facts: List[str],
    ) -> list:
        """调用提取器，兼容不支持 ``existing_facts`` 的旧实现。

        自定义 / 测试用的 extractor 可能仍是两参签名；直接传
        ``existing_facts=`` 会抛 TypeError 并连带中断整轮事实抽取。
        这里先探测签名，不支持时退回两参调用。
        """
        extract = self._extractor.extract
        if existing_facts and _supports_kwarg(extract, "existing_facts"):
            return await extract(
                user_msg, assistant_msg, existing_facts=existing_facts
            )
        return await extract(user_msg, assistant_msg)

    def _split_messages(self, messages: list) -> Tuple[str, str]:
        """Derive the last user and assistant message texts from a turn.

        Accepts both plain dicts (``{"role", "content"}`` — the original
        contract, still used by tests) and ``backend.domain.message.Message``
        domain objects (the production ``ChatService.run_turn`` payload,
        Task 6). ``getattr`` / dict-access are tried so neither shape
        breaks the end-of-turn hook.
        """
        user_msg = ""
        assistant_msg = ""
        for m in messages or []:
            if isinstance(m, dict):
                role = m.get("role", "")
                content = m.get("content", "") or ""
            else:
                role = getattr(m, "role", "")
                content = getattr(m, "content", "") or ""
            if role == "user":
                user_msg = content
            elif role == "assistant":
                assistant_msg = content
        return user_msg, assistant_msg

    async def _persist_fact(
        self,
        session_id: str,
        fact: dict,
        source_message_id: Optional[str] = None,
        agent_id: Optional[str] = None,
    ) -> Tuple[Optional[str], Optional[str]]:
        """Persist one extracted fact via conflict-aware path.

        Returns:
            ``(memory_id, conflict_op)``. ``conflict_op`` ∈ ``{"add", "update",
            "noop"}`` when the conflict-aware path ran successfully, ``None``
            when the write fell back to plain ``aremember`` (conflict resolver
            unavailable / failed). Callers may branch on ``conflict_op`` to
            drive event-driven triggers without re-deriving the op.

        ``source_turn_id`` and ``memory_category`` ride along so the episodic
        row is traceable; ``source_message_id`` (Task 6) lets the UI highlight
        the exact producing message; ``agent_id`` (M3-Task 4) routes the write
        into the session specialist's private memory layer.
        """
        conflict_aware = getattr(self._memory, "aremember_with_conflict_check", None)
        if conflict_aware is not None:
            try:
                mid, op = await conflict_aware(
                    content=fact.get("content", ""),
                    session_id=session_id,
                    source_turn_id=self._current_turn_id,
                    source_message_id=source_message_id,
                    memory_category=fact.get("category", "project_fact"),
                    metadata={"importance": fact.get("importance", 5)},
                    importance=fact.get("importance", 5),
                    agent_id=agent_id,
                )
                if op != "add":
                    logger.debug(
                        "_persist_fact: conflict resolution op=%s mid=%s (skipped append)",
                        op,
                        mid or "<existing>",
                    )
                return (mid or None), op
            except Exception:  # noqa: BLE001 — 冲突路径失败退回 aremember，不丢事实
                logger.exception(
                    "_persist_fact: aremember_with_conflict_check failed; falling back to aremember"
                )

        aremember = getattr(self._memory, "aremember", None)
        if aremember is None:
            logger.warning(
                "on_turn_complete: memory has no aremember(); skipping persist"
            )
            return None, None
        mid = await aremember(
            content=fact.get("content", ""),
            session_id=session_id,
            source_turn_id=self._current_turn_id,
            source_message_id=source_message_id,
            memory_category=fact.get("category", "project_fact"),
            metadata={"importance": fact.get("importance", 5)},
            agent_id=agent_id,
        )
        return mid, None

    async def _notify_evolution_trigger(
        self,
        memory_id: str,
        conflict_op: Optional[str],
        session_id: str,
    ) -> None:
        """Drive event-driven evolution trigger after each persisted fact.

        Every persisted fact fires ``on_memory_written``; an explicit
        ``conflict_op == "add"`` also fires ``on_conflict_add`` so the
        reflection task can dedupe near-misses while they're still fresh.
        Failures are non-fatal (consistent with the existing hook contract).
        """
        try:
            from backend.memory.scope import derive_write_scope
            from backend.scheduler.evolution_trigger import get_evolution_trigger
        except Exception:  # noqa: BLE001 — 触发器模块缺失/异常 → 静默 no-op
            return

        episodic = getattr(self._memory, "episodic", None)
        db = getattr(episodic, "db", None) if episodic else None
        scope: str = "user"
        project_key: Optional[str] = None
        if db is not None:
            try:
                scope, project_key = derive_write_scope(db, session_id)
            except Exception:  # noqa: BLE001 — 作用域解析失败退回 user
                scope, project_key = "user", None

        try:
            trigger = get_evolution_trigger()
            await trigger.on_memory_written(
                memory_id, scope=scope, project_key=project_key
            )
            if conflict_op == "add":
                await trigger.on_conflict_add(
                    memory_id, scope=scope, project_key=project_key
                )
        except Exception:  # noqa: BLE001 — trigger 失败不打断主流程
            logger.debug(
                "on_turn_complete: evolution trigger failed", exc_info=True
            )

    async def on_session_end(self, session_id: str) -> None:
        """End-of-session hook: consolidate + emit ``session_ended``.

        Consolidation is driven through the real ``MemoryManager.consolidate``
        (async wrapper over ``ConsolidationPipeline``). The ``session_ended``
        event fires ONLY after consolidation succeeds — on failure we log and
        return without emitting, so watchers are never told consolidation
        succeeded when it failed.
        """
        try:
            await self._memory.consolidate(session_id)
        except Exception as exc:  # noqa: BLE001 — never raise into caller
            logger.exception("on_session_end: memory.consolidate failed", exc_info=exc)
            return
        try:
            await self._hooks.emit(
                "session_ended",
                SessionEndEvent(session_id=session_id, timestamp=utcnow()),
            )
        except Exception as exc:  # noqa: BLE001 — hook failures are non-fatal
            logger.exception("on_session_end: emit session_ended failed", exc_info=exc)

    async def on_pre_compress(self, session_id: str) -> None:
        """Pre-compress hook: snapshot + emit ``pre_compress``.

        Fires before a context-window compression event (e.g. before
        ``ConsolidationPipeline`` runs), giving listeners (audit logs,
        background review) a chance to read the current state first. The
        snapshot is driven through the real ``MemoryManager.snapshot``
        (persists the working-memory state). ``pre_compress`` is emitted only
        after the snapshot succeeds — on failure we log and return without
        emitting.
        """
        try:
            await self._memory.snapshot(session_id)
        except Exception as exc:  # noqa: BLE001 — never raise into caller
            logger.exception("on_pre_compress: memory.snapshot failed", exc_info=exc)
            return
        try:
            await self._hooks.emit(
                "pre_compress",
                PreCompressEvent(session_id=session_id, timestamp=utcnow()),
            )
        except Exception as exc:  # noqa: BLE001 — hook failures are non-fatal
            logger.exception("on_pre_compress: emit pre_compress failed", exc_info=exc)
