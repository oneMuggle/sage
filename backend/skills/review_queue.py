"""ReviewQueue: SQLite-backed async review event queue with background worker."""
import asyncio
import json
import logging
import sqlite3
import threading
import time
from dataclasses import dataclass
from typing import Any, Optional

from backend.domain.capacity import CapacityGroup
from backend.services.capacity import get_capacity_coordinator

logger = logging.getLogger(__name__)

# 2026-09-14: 并发 enqueue 偶发丢事件（CI Windows: 5 线程 x 20 条只落 97 条）。
# 根因: 每次 enqueue 新开连接、默认 busy timeout 5s, 慢盘 runner 上多写者
# 竞争会抛 "database is locked", 而 enqueue 按设计 fail-open 吞掉该异常 →
# 事件静默丢失。显式 timeout + 进程内写锁串行化, 让丢失不再可能。
_DB_TIMEOUT_SECONDS = 30.0


@dataclass
class ReviewEvent:
    """A single review event pulled from the queue."""

    id: int
    trigger_type: str
    session_id: str
    context: dict
    status: str
    created_at: int


class ReviewQueue:
    """SQLite-backed queue with a single background worker thread.

    Enqueue is thread-safe. The worker dequeues pending events one at a time,
    calls _process_event(), then marks the event done or failed.
    """

    def __init__(self, db_path: str) -> None:
        self.db_path = db_path
        self.worker_thread: Optional[threading.Thread] = None
        self.running: bool = False
        self._wake: threading.Event = threading.Event()
        # 进程内写锁: SQLite 同一时刻只允许一个写者, 与其让多个连接在
        # busy-wait 里互相踩, 不如在 Python 层直接排队 (每次写都极短)。
        self._write_lock: threading.Lock = threading.Lock()
        # Optional collaborators — wired by bootstrap_review_collaborators()
        # at lifespan startup (PR-C §5.2). Setter methods make the injection
        # idempotent + observable. When either is None, _process_event
        # degrades to a no-op with an error log.
        self.review_service: object = None  # ReviewService (late import)
        self.draft_store: object = None  # SkillDraftStore (late import)
        self._initialize_db()

    def _connect(self) -> sqlite3.Connection:
        """统一建连: 显式 busy timeout, 避免默认 5s 在慢盘上不够。"""
        return sqlite3.connect(self.db_path, timeout=_DB_TIMEOUT_SECONDS)

    def set_review_service(self, review_service: object) -> None:
        """Inject the LLM-driven ReviewService.

        Idempotent: calling twice with the same instance is a no-op.
        Calling with a different instance replaces (and logs a warning)
        — the second case mostly happens during test-suite reload.
        """
        if (
            self.review_service is not None
            and self.review_service is not review_service
        ):
            logger.warning(
                "ReviewQueue.review_service re-injected (was=%s, now=%s)",
                type(self.review_service).__name__,
                type(review_service).__name__,
            )
        self.review_service = review_service

    def set_draft_store(self, draft_store: object) -> None:
        """Inject the SkillDraftStore (persists generated skill drafts).

        Idempotent: same instance is fine; different instance replaces.
        """
        if (
            self.draft_store is not None
            and self.draft_store is not draft_store
        ):
            logger.warning(
                "ReviewQueue.draft_store re-injected (was=%s, now=%s)",
                type(self.draft_store).__name__,
                type(draft_store).__name__,
            )
        self.draft_store = draft_store

    # ------------------------------------------------------------------ #
    # Database initialization
    # ------------------------------------------------------------------ #

    def _initialize_db(self) -> None:
        """Create the review_events table if it doesn't exist."""
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS review_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    trigger_type TEXT NOT NULL,
                    session_id TEXT NOT NULL,
                    context TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    created_at INTEGER NOT NULL,
                    processed_at INTEGER,
                    error_message TEXT
                )
                """
            )

    # ------------------------------------------------------------------ #
    # Enqueue / Dequeue
    # ------------------------------------------------------------------ #

    def enqueue(self, trigger_type: str, session_id: str, context: dict) -> None:
        """Thread-safe enqueue of a new review event.

        Degrades gracefully on DB errors — logs and returns without
        blocking the caller (review is best-effort).
        """
        try:
            with self._write_lock, self._connect() as conn:
                conn.execute(
                    """INSERT INTO review_events
                       (trigger_type, session_id, context, status, created_at)
                       VALUES (?, ?, ?, 'pending', ?)""",
                    (
                        trigger_type,
                        session_id,
                        json.dumps(context),
                        int(time.time() * 1000),
                    ),
                )
            logger.info("Enqueued review event: %s", trigger_type)
            self._wake.set()  # Wake the worker
        except sqlite3.Error as e:
            logger.error("Failed to enqueue review event: %s", e)

    def _dequeue_next(self) -> Optional[ReviewEvent]:
        """Pop the oldest pending event and mark it 'processing'.

        Returns None if the queue is empty.

        NOTE: This uses a separate SELECT + UPDATE (not SELECT ... FOR UPDATE)
        which is a TOCTOU race in multi-worker scenarios. This is safe because
        ReviewQueue is designed for a single background worker thread — only
        one consumer ever calls _dequeue_next(). If multi-worker support is
        added in the future, this must be replaced with an atomic
        SELECT-and-UPDATE pattern (e.g. UPDATE ... RETURNING or a transaction
        with row-level locking).
        """
        with self._write_lock, self._connect() as conn:
            cursor = conn.execute(
                """SELECT id, trigger_type, session_id, context, status, created_at
                   FROM review_events
                   WHERE status = 'pending'
                   ORDER BY created_at ASC, id ASC
                   LIMIT 1"""
            )
            row = cursor.fetchone()
            if not row:
                return None

            event_id, trigger_type, session_id, context_json, status, created_at = row
            conn.execute(
                "UPDATE review_events SET status = 'processing' WHERE id = ?",
                (event_id,),
            )
            return ReviewEvent(
                id=event_id,
                trigger_type=trigger_type,
                session_id=session_id,
                context=json.loads(context_json),
                status="processing",
                created_at=created_at,
            )

    def _has_pending_event(self) -> bool:
        """是否有待处理事件（只读探针）。

        空闲时用它替代 ``_dequeue_next()``，避免每次轮询都走一遍写锁 + UPDATE
        路径；查库失败时按"有事件"处理（宁可多查一次，也别漏掉事件）。
        """
        try:
            with self._write_lock, self._connect() as conn:
                row = conn.execute(
                    "SELECT 1 FROM review_events WHERE status = 'pending' LIMIT 1"
                ).fetchone()
            return row is not None
        except sqlite3.Error as exc:
            logger.debug("审阅队列待处理事件探测失败: %s", exc)
            return True

    # ------------------------------------------------------------------ #
    # Event status transitions
    # ------------------------------------------------------------------ #

    def _mark_done(self, event_id: int) -> None:
        """Mark an event as successfully processed."""
        with self._write_lock, self._connect() as conn:
            conn.execute(
                """UPDATE review_events
                   SET status = 'done', processed_at = ?
                   WHERE id = ?""",
                (int(time.time() * 1000), event_id),
            )

    def _mark_failed(self, event_id: int, error_message: str) -> None:
        """Mark an event as failed with an error message."""
        with self._write_lock, self._connect() as conn:
            conn.execute(
                """UPDATE review_events
                   SET status = 'failed', processed_at = ?, error_message = ?
                   WHERE id = ?""",
                (int(time.time() * 1000), error_message, event_id),
            )

    # ------------------------------------------------------------------ #
    # Worker lifecycle
    # ------------------------------------------------------------------ #

    def start(self) -> None:
        """Start the background worker thread. Idempotent."""
        if self.worker_thread and self.worker_thread.is_alive():
            return
        self.running = True
        self._wake = threading.Event()
        self.worker_thread = threading.Thread(target=self._worker_loop, daemon=True)
        self.worker_thread.start()
        logger.info("ReviewQueue worker started")

    def stop(self, drain: bool = False) -> None:
        """Stop the background worker thread.

        Args:
            drain: If True, process all remaining pending events after the
                   worker has exited. Runs single-threaded to avoid concurrent
                   DB access with the worker.
        """
        self.running = False
        self._wake.set()  # Wake the worker so it can exit
        if self.worker_thread:
            self.worker_thread.join(timeout=5)
            if self.worker_thread.is_alive():
                logger.warning(
                    "ReviewQueue worker did not exit within 5s; "
                    "skipping drain to avoid concurrent DB access"
                )
                drain = False
        if drain:
            # Worker is confirmed dead — safe to access DB without concurrency
            while True:
                event = self._dequeue_next()
                if event is None:
                    break
                try:
                    self._process_event(event)
                    self._mark_done(event.id)
                except Exception as e:
                    logger.error("Drain: review processing failed: %s", e)
                    self._mark_failed(event.id, str(e))
        logger.info("ReviewQueue worker stopped")

    def _worker_loop(self) -> None:
        """Background worker loop: dequeue → process → mark done/failed."""
        while self.running:
            if not self._has_pending_event():
                self._wake.clear()
                self._wake.wait(timeout=1.0)
                continue

            # 容量准入（O10）：review 组槽位用尽时**不出队**——事件保持
            # 'pending'，等下一个空闲轮次再处理，既不丢事件也不写库。
            lease, denial = get_capacity_coordinator().acquire(
                CapacityGroup.REVIEW.value
            )
            if denial is not None:
                logger.debug(
                    "审阅队列容量不足，稍后重试：%s",
                    denial.detail or denial.reason,
                )
                self._wake.clear()
                self._wake.wait(timeout=1.0)
                continue

            try:
                event = self._dequeue_next()
                if event is not None:
                    try:
                        self._process_event(event)
                        self._mark_done(event.id)
                    except Exception as e:
                        logger.error("Review processing failed: %s", e)
                        self._mark_failed(event.id, str(e))
            finally:
                get_capacity_coordinator().release(lease)

    def _process_event(self, event: ReviewEvent) -> None:
        """Process a review event by calling ReviewService and storing the draft.

        Calls ``ReviewService.generate_draft()`` (async) to produce a
        ``SkillDraft``, then persists it via ``SkillDraftStore.insert()``.

        Raises:
            Any exception raised by the LLM provider or the draft store
            propagates unchanged — the caller (_worker_loop) is
            responsible for marking the event as failed.
        """
        if not self.review_service or not self.draft_store:
            logger.error(
                "ReviewService or SkillDraftStore not configured; "
                "skipping event %s",
                event.trigger_type,
            )
            return

        logger.info("Processing review event: %s", event.trigger_type)

        # Merge event-level session_id into the context dict so that
        # ReviewService.generate_draft() can populate
        # SkillDraft.source_session_id correctly.
        enriched_context = dict(event.context)
        enriched_context.setdefault("session_id", event.session_id)

        # Repeated pattern 去重 (2026-09-14): 同一 (session, signature) 已有
        # pending/approved 草稿 → 跳过, 避免重复起稿刷 reviewer. 只对
        # repeated_pattern 触发器生效, 其他 trigger 不带 signature 字段.
        ctx_signature = enriched_context.get("signature")
        if (
            ctx_signature
            and event.trigger_type == "repeated_pattern"
            and self._has_existing_draft_for_pattern(
                event.session_id, ctx_signature
            )
        ):
            logger.info(
                "跳过重复起稿 (event=%s, session=%s, signature=%s): "
                "已有 pending/approved 草稿",
                event.id,
                event.session_id,
                ctx_signature,
            )
            return

        # fix/security-perf-quickwins (2026-08-09, §1.3a d): for explicit_learn
        # triggers the route only enqueues an empty messages=[] placeholder
        # (route-side keeps the API surface small; we don't want to ship N
        # message rows in the request body). Load the conversation history
        # here from MessageRepository so the LLM prompt template actually
        # has something to summarize.
        #
        # 2026-09-14 扩展: ``repeated_pattern`` 同等待遇 —— sample_calls
        # 信息密度低, 拉完整对话喂 LLM 起稿效果更好.
        if (
            event.trigger_type in ("explicit_learn", "repeated_pattern")
            and not enriched_context.get("messages")
        ):
            try:
                from backend.data.session_repo import MessageRepository

                message_repo = MessageRepository()
                # 2026-11-05: 只喂模型可见上下文（压缩展示行已由
                # get_active_segment 过滤，且不再受 get_by_session 默认
                # limit=100（取最旧 100 条）截断）。
                db_messages = message_repo.get_active_segment(event.session_id)
                # Serialize to {role, content} dicts — ReviewService dumps the
                # whole context as JSON into the prompt template, so anything
                # we put here is visible to the LLM.
                enriched_context["messages"] = [
                    {"role": m.role, "content": m.content} for m in db_messages
                ]
                logger.info(
                    "Loaded %d message(s) for session %s (explicit_learn)",
                    len(db_messages),
                    event.session_id,
                )
            except Exception as exc:  # noqa: BLE001 - best-effort, do not break the worker
                # Fall through with whatever messages were enqueued (empty list
                # in current callers). The LLM will get low-quality context but
                # the worker must stay alive and keep draining the queue.
                logger.warning(
                    "Failed to load messages for session %s: %s",
                    event.session_id,
                    exc,
                )

        # generate_draft is async; run it in a one-shot event loop
        # from the sync worker thread.

        # Round 2 (审阅触发升级): 低阈值入队的边缘回合先过 LLM 初筛 ——
        # 对标 hermes background review 的判断力，同时保留 Sage 的
        # 人工审批闸口（初筛只决定"要不要起稿"）。显式触发
        # (explicit_learn) 不初筛 —— 用户主动要求学习，照旧直接起稿。
        if (
            enriched_context.get("needs_screening")
            and event.trigger_type != "explicit_learn"
        ):
            screen = getattr(self.review_service, "should_generate", None)
            if callable(screen):
                keep, reason = asyncio.run(screen(enriched_context))
                if not keep:
                    logger.info(
                        "初筛跳过起稿 (event=%s, trigger=%s): %s",
                        event.id,
                        event.trigger_type,
                        reason,
                    )
                    return
            else:
                # 注入的 review_service 未实现初筛（旧测试替身）——
                # 保持旧行为直接起稿，宁可多审不漏审。
                logger.debug("review_service 无 should_generate，跳过初筛")

        draft = asyncio.run(
            self.review_service.generate_draft(
                trigger_type=event.trigger_type,
                context=enriched_context,
            )
        )

        self.draft_store.insert(draft)
        logger.info("Created skill draft: %s (id=%s)", draft.name, draft.id)

    def _has_existing_draft_for_pattern(
        self,
        session_id: str,
        signature: str,
        *,
        conn: Any = None,
    ) -> bool:
        """检查同 (session_id, signature) 是否已有 pending/approved 草稿。

        Used by ``_process_event`` to dedupe ``repeated_pattern`` events:
        if a draft already exists for the same session+signature in
        ``pending`` or ``approved`` status, skip re-generating and let
        the existing draft flow through the human review surface.

        best-effort:
        - DB error → 返回 False (按"无重复"放行, 避免 dedup 故障阻塞主流程)
        - 老 SQLite (< 3.38) 无 ``json_extract`` → 自动 fallback 到 Python 端
          ``json.loads`` 过滤 (性能差但兼容)

        Args:
            session_id: 触发器的会话 ID。
            signature: 工具调用签名 (e.g. ``"read:path"``)。
            conn: 可选数据库连接 (测试用)。生产代码不传, 内部用
                ``get_database().get_connection()``。

        Returns:
            True = 有匹配的 pending/approved 草稿, 应跳过起稿。
        """
        if not session_id or not signature:
            return False
        try:
            if conn is None:
                from backend.data.database import get_database

                conn = get_database().get_connection()
            try:
                row = conn.execute(
                    "SELECT COUNT(*) FROM skill_drafts "
                    "WHERE source_session_id = ? "
                    "  AND json_extract(source_context, '$.signature') = ? "
                    "  AND status IN ('pending', 'approved')",
                    (session_id, signature),
                ).fetchone()
                return bool(row and row[0] > 0)
            except sqlite3.OperationalError:
                # 老 SQLite (< 3.38) 可能没有 json_extract —— 退化到 Python 端过滤
                logger.debug(
                    "json_extract 不可用, 退化到 Python 端 dedup 过滤"
                )
                rows = conn.execute(
                    "SELECT source_context FROM skill_drafts "
                    "WHERE source_session_id = ? "
                    "  AND status IN ('pending', 'approved')",
                    (session_id,),
                ).fetchall()
                import json as _json

                for r in rows:
                    # r[0] works for both tuple (tests) and sqlite3.Row (prod)
                    raw = r[0]
                    try:
                        ctx = _json.loads(raw or "{}")
                    except (ValueError, TypeError):
                        continue
                    if isinstance(ctx, dict) and ctx.get("signature") == signature:
                        return True
                return False
        except Exception as exc:  # noqa: BLE001 - best-effort, 失败按"无重复"放行
            logger.debug(f"Draft dedup check failed: {exc}")
            return False


# ------------------------------------------------------------------ #
# Global singleton (same pattern as get_usage_store)
# ------------------------------------------------------------------ #

_review_queue: Optional[ReviewQueue] = None


def get_review_queue(db_path: Optional[str] = None) -> ReviewQueue:
    """Return the global ReviewQueue singleton.

    Args:
        db_path: Database path for the queue.  Only used on first call
            when creating the singleton.  Subsequent calls ignore this
            parameter and return the existing instance.
    """
    global _review_queue
    if _review_queue is None:
        if db_path is None:
            # Default: colocate with the main application database
            import os

            from backend.data.database import get_database

            db = get_database()
            db_path = getattr(db, "db_path", None) or os.path.join(
                os.path.dirname(__file__), "..", "data", "sage.db"
            )
        _review_queue = ReviewQueue(db_path)
    return _review_queue


def reset_review_queue() -> None:
    """Reset the global ReviewQueue singleton (test only)."""
    global _review_queue
    if _review_queue is not None:
        _review_queue.stop()
    _review_queue = None
