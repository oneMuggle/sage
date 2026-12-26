"""
进化任务实现
包含每日摘要、记忆修剪、偏好学习、重要性重评估等任务
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sqlite3
import time
import uuid
<<<<<<< HEAD
from contextlib import suppress
from datetime import datetime, timezone
=======
from datetime import datetime
>>>>>>> origin/main
from typing import Any, Callable, Dict, List, Optional, Tuple

from backend.agents.memory_policy import parse_memory_policy
from backend.data.database import get_database
from backend.memory.episodic import EpisodicMemory
from backend.memory.preference_labels import (
    PREFERENCE_DIMENSION_LABELS,
    PREFERENCE_VALUE_LABELS,
    format_preference,
)
from backend.memory.quality_scorer import (
    MemoryQualityScorer,
    find_duplicate_leaders,
)
from backend.memory.time_utils import now_ms
from backend.memory.vector_store import prune_orphan_vectors
from backend.scheduler.evolution_log import (
    STATUS_FAILED,
    STATUS_SKIPPED,
    STATUS_SKIPPED_NO_LLM,
    LlmUsageTracker,
    elapsed_ms,
    format_trigger_condition,
    record_evolution_log,
)
from backend.scheduler.evolution_registry import EvolutionTaskRegistry

logger = logging.getLogger(__name__)

# Wall-clock timeout for evolution tasks (default 30 minutes)
# Prevents APScheduler thread from hanging indefinitely if LLM call stalls
_EVOLUTION_TASK_TIMEOUT_S = float(
    os.environ.get("SAGE_EVOLUTION_TASK_TIMEOUT_S", "1800")
)

#: 近重复分组单次评估的条数下限 —— 实际上限取
#: ``max(此值, 2 * max_memories)``。
#:
#: 分组是 O(n²)，扫描量按平方增长；下限保证常规库（max_memories 默认
#: 1000）留出两倍余量，让修剪保留的记忆一定落在分组窗口内、认得自己的
#: 组长。窗口一旦装不下全部有效行，``_load_prunable_rows`` 会记录告警 ——
#: 此时窗口外的最优副本可能失去组长保护。
_PRUNE_SCAN_MIN_ROWS = 2000

#: 单次质量合并最多删除多少条 —— 宁可分多次跑，也不一次清空。
_PRUNE_QUALITY_DELETE_MAX = 100

#: 2026-12-10 P0：年龄软归档天数 —— importance<=3 且超过该天数的记忆
#: 转 archived（invalid_at + is_valid=0），不再只依赖"从未访问"。
_AGE_ARCHIVE_DAYS = 180

#: semantic 表容量上限默认值（可由 task config 的 max_semantic_memories 覆盖）。
_SEMANTIC_DEFAULT_MAX_MEMORIES = 500

#: 单轮年龄归档上限（防止一次扫爆）。
_PRUNE_ARCHIVE_MAX = 200

#: 访问陈旧窗口（天）：与修剪规则 3/4 的 thirty_days_ago 同口径。
#: 年龄归档会跳过该窗口内仍有访问的记录，避免误归档"老但仍在用"的记忆。
_STALE_ACCESS_DAYS = 30

#: episodic 容量上限默认值（可由 task config 的 max_memories 覆盖）。
_DEFAULT_MAX_MEMORIES = 1000

<<<<<<< HEAD

def _utcnow_iso() -> str:
    """ISO 8601 UTC now — for evolution_completed event timestamps."""
    return datetime.now(timezone.utc).isoformat()  # noqa: UP017 — py38: datetime.UTC is 3.11+

=======
>>>>>>> origin/main

#: 阶段进度回调：``(phase, phase_label, extra)``，由执行器注入；
#: extra 是增量指标（如 llm_done / llm_total），合并进运行快照的 progress。
ProgressReporter = Callable[[str, str, Dict[str, Any]], None]


class EvolutionTaskCancelled(Exception):  # noqa: N818 — 控制流信号，不是错误条件
    """协作式取消信号：任务在检查点发现取消请求时抛出。

    执行器捕获后把运行登记为 cancelled 终态；任务自身的兜底
    ``except Exception`` 必须先 re-raise 本异常，避免被记成失败。
    """


class BaseEvolutionTask:
    """进化任务基类

    Subclasses can:
    - set ``self._hooks`` to a ``HookRegistry`` instance to receive
      ``evolution_completed`` events after each successful run.
    - leave ``self._hooks`` unset; the helper will silently no-op so
      existing tests / callers don't need to be modified.
    """

    #: 日志里标识调用方的任务名（子类覆盖）
    LLM_PURPOSE = "进化任务"

    def __init__(self, db=None, memory_manager=None, hooks: Optional[Any] = None):
        # Optional — see ``_emit_evolution_completed``. Set externally
        # by ``create_evolution_tasks(hooks=...)`` or by the lifespan.
        self._hooks = hooks
        self.db = db or get_database()
        self.memory_manager = memory_manager
        self._llm_cache = None
        self._llm_cache_resolved = False
        self._progress_reporter: Optional[ProgressReporter] = None
        self._cancel_check: Optional[Callable[[], bool]] = None

    async def run_async(self):
        """异步执行任务（子类实现）"""
        raise NotImplementedError

    def set_progress_reporter(self, reporter: Optional[ProgressReporter]) -> None:
        """注入/清除阶段进度回调（执行器调用，None 表示清除）。"""
        self._progress_reporter = reporter

    def set_cancel_check(self, checker: Optional[Callable[[], bool]]) -> None:
        """注入/清除取消检查回调（执行器调用，None 表示清除）。"""
        self._cancel_check = checker

    def _check_cancelled(self) -> None:
        """检查点：已被请求取消则抛出 EvolutionTaskCancelled。"""
        checker = self._cancel_check
        if checker is None:
            return
        try:
            requested = bool(checker())
        except Exception:  # noqa: BLE001 — 检查失败按未取消处理，不打断任务
            logger.debug("进化任务取消检查失败", exc_info=True)
            return
        if requested:
            raise EvolutionTaskCancelled()

    def _report_progress(self, phase: str, label: str, **extra: Any) -> None:
        """上报阶段进度。旁路语义：无回调或回调异常都静默，绝不打断任务。"""
        reporter = self._progress_reporter
        if reporter is None:
            return
        try:
            reporter(phase, label, extra)
        except Exception:  # noqa: BLE001 — 进度上报失败不影响任务结果
            logger.debug("进化任务进度上报失败", exc_info=True)

    def _resolve_llm(self):
        """解析 LLM 客户端（注入优先，settings 兜底）。不可用返回 None。

        与 orchestration/llm_factory 同模式：调用方可注入客户端（测试 /
        编排链），缺省从 app_settings 解析用户配置的端点。

        降级语义：任何解析失败都返回 None，由各任务决定降级策略，
        绝不抛异常中断定时任务。解析结果缓存，避免同一轮里反复
        构造 LLMClient（会重复建连接）。
        """
        injected = getattr(self, "llm", None)
        if injected is not None:
            return injected
        if self._llm_cache_resolved:
            return self._llm_cache
        try:
            from backend.core.legacy.llm_client import LLMClient, LLMConfig
            from backend.orchestration.llm_factory import load_llm_config_from_settings

            cfg = load_llm_config_from_settings()
            self._llm_cache = LLMClient(LLMConfig(**cfg)) if cfg is not None else None
        except Exception as exc:  # noqa: BLE001 — 降级路径, 不拖垮定时任务
            logger.warning(f"{self.LLM_PURPOSE} LLM 客户端解析失败: {exc}")
            self._llm_cache = None
        self._llm_cache_resolved = True
        return self._llm_cache

    async def _complete_text(self, llm, prompt: str, tracker=None) -> Optional[str]:
        """单轮补全，并（尽力）把 token 用量记进 ``tracker``。

        生产 ``LLMClient`` 有 ``chat()``，返回带 ``usage`` 的 ``LLMResponse``；
        测试注入的 client 往往只有 ``complete() -> str``（无 usage 信息）。
        优先走 ``chat()`` 以拿到 ``tokens_used``，不可用时回退 ``complete()``
        —— 此时 ``tracker`` 只能计 ``llm_calls``，token 数按 None 落库（不臆造）。
        """
        chat = getattr(llm, "chat", None)
        if callable(chat):
            response = await chat(messages=[{"role": "user", "content": prompt}])
            if tracker is not None:
                tracker.record(response)
            content = response if isinstance(response, str) else getattr(response, "content", None)
            if content is None and isinstance(response, dict):
                content = response.get("content")
            text = content if isinstance(content, str) else str(content or "")
            return text.strip() or None
        result = await llm.complete(prompt)
        if tracker is not None:
            tracker.record(result)
        return result.strip() if result else None

    def run(self):
        """同步执行任务（带 wall-clock 超时保护）"""
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            return loop.run_until_complete(
                asyncio.wait_for(self.run_async(), timeout=_EVOLUTION_TASK_TIMEOUT_S)
            )
        except asyncio.TimeoutError:  # noqa: UP041 — py3.8 下 asyncio.TimeoutError 不等于内置 TimeoutError
            task_name = type(self).__name__
            logger.error(
                f"Evolution task {task_name} timed out after "
                f"{_EVOLUTION_TASK_TIMEOUT_S:.0f}s, forcing termination"
            )
            raise
        finally:
            loop.close()

    async def _emit_evolution_completed(
        self, items_processed: int, duration_ms: int = 0
    ) -> None:
        """Fire ``evolution_completed`` hook (Task 4 / Gap A).

        Best-effort: any exception in the hook registry is logged but does
        not propagate. If no ``_hooks`` is attached, this is a no-op.
        """
        hooks = getattr(self, "_hooks", None)
        if hooks is None:
            return
        try:
            await hooks.emit(
                "evolution_completed",
                {
                    "task_name": type(self).__name__,
                    "items_processed": items_processed,
                    "duration_ms": duration_ms,
                    "timestamp": _utcnow_iso(),
                },
            )
        except Exception as exc:  # noqa: BLE001 — must not break the task
            logger.warning("evolution_completed hook emit failed: %s", exc)


def _write_evolution_log(
    db,
    memory_type: str,
    memory_id: str,
    operation: str,
    before_content: str = None,
    after_content: str = None,
    reason: str = None,
) -> None:
    """
    写入一条记忆级进化日志 (memories_evolution_log)

    统一 INSERT 入口，供 MemoryConsolidationTask / ImportanceReevaluationTask /
    MemoryPruningTask 记录记忆级变更。采用 best-effort 语义：写入失败只
    logger.warning，不让进化任务整体失败（日志缺失可接受，进化中断不可接受）。

    表结构 (PRAGMA table_info 确认):
        id, memory_type, memory_id, operation,
        before_content, after_content, reason, created_at

    Args:
        db: Database 实例
        memory_type: 记忆类型 (episodic / semantic)
        memory_id: 记忆 ID（批量操作用 batch:<规则>:<时间戳> 合成 id）
        operation: 操作类型 (promote / importance_adjust / prune)
        before_content: 变更前内容或位置描述
        after_content: 变更后内容或位置描述
        reason: 变更原因（任务名；批量操作附带规则名）
    """
    try:
        conn = db.get_connection()
        conn.execute(
            """
            INSERT INTO memories_evolution_log
            (id, memory_type, memory_id, operation, before_content, after_content,
             reason, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
            (
                str(uuid.uuid4()),
                memory_type,
                memory_id,
                operation,
                before_content,
                after_content,
                reason,
                # 毫秒时间戳，与 memories_episodic/memories_semantic 仓储层一致
                int(time.time() * 1000),
            ),
        )
        conn.commit()
    except Exception as e:
        logger.warning(
            f"写入 memories_evolution_log 失败 (operation={operation}, "
            f"memory_id={memory_id}): {e}"
        )


class DailySummaryTask(BaseEvolutionTask):
    """
    每日摘要任务

    功能:
    1. 获取今日所有会话
    2. 对每个会话生成摘要（调用 LLM）
    3. 保存到情景记忆 (importance=6)
    """

    LLM_PURPOSE = "每日摘要"

    def __init__(
        self,
        db=None,
        memory_manager=None,
        llm_client=None,
        config: dict = None,
        hooks: Optional[Any] = None,
    ):
        super().__init__(db, memory_manager, hooks=hooks)
        self.llm = llm_client
        self.config = config or {}
        self.min_messages = self.config.get("min_messages", 3)

    async def run_async(self):
        """执行每日摘要"""
        start = time.monotonic()
        logger.info("开始执行每日摘要任务...")
        _started = time.monotonic()
        tracker = LlmUsageTracker()

        llm = self._resolve_llm()
        if llm is None:
            logger.info("LLM 不可用，跳过每日摘要（不写关键词兜底摘要）")
            record_evolution_log(
                self.db,
                evolution_type="daily_summary",
                description="跳过: LLM 不可用",
                status=STATUS_SKIPPED_NO_LLM,
                trigger_condition=format_trigger_condition(llm_available=False),
                tokens_used=tracker.tokens_used,
                duration_ms=elapsed_ms(_started),
                metrics={"llm_available": False, **tracker.metrics()},
<<<<<<< HEAD
            )
            await self._emit_evolution_completed(
                items_processed=0,
                duration_ms=int((time.monotonic() - start) * 1000),
=======
>>>>>>> origin/main
            )
            return 0

        conn = self.db.get_connection()
        cursor = conn.cursor()

        # 获取今日时间范围（毫秒；sessions.created_at/updated_at 均为 ms）
        today_start = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
        today_start_ms = int(today_start.timestamp() * 1000)
        now_ts = now_ms()

        # 1. 获取今日有活动的会话：created_at 是毫秒；用 updated_at /
        # last_message_at 兜底 —— 昨天创建、今天继续聊的会话也必须摘要。
        cursor.execute(
            """
            SELECT id, title, message_count
            FROM sessions
            WHERE COALESCE(last_message_at, updated_at, created_at) >= ?
              AND COALESCE(last_message_at, updated_at, created_at) <= ?
            ORDER BY COALESCE(last_message_at, updated_at, created_at) DESC
        """,
            [today_start_ms, now_ts],
        )

        sessions = cursor.fetchall()
        logger.info(f"今日会话数量: {len(sessions)}")

        processed = 0

        # G5：唯一写入口 —— 走 EpisodicMemory.save() 而非直写 SQL，
        # INSERT 与 FTS 同步由其内部完成。
        episodic = EpisodicMemory(self.db)

        for session in sessions:
            session_id = session["id"]

            # 启动补跑/重启可能重复触发：同一会话当天已有摘要则跳过。
            cursor.execute(
                """
                SELECT 1 FROM memories_episodic
                WHERE session_id = ? AND memory_type = 'daily_summary'
                  AND created_at >= ?
                LIMIT 1
                """,
                [session_id, today_start_ms],
            )
            if cursor.fetchone():
                logger.debug(f"会话 {session_id} 今日已有摘要，跳过")
                continue

            # 2. 获取会话消息
            cursor.execute(
                """
                SELECT role, content
                FROM messages
                WHERE session_id = ?
                ORDER BY created_at ASC
            """,
                [session_id],
            )

            messages = cursor.fetchall()

            if len(messages) < self.min_messages:
                continue

            # 3. 生成摘要
            summary = await self._generate_summary(messages, llm, tracker)

            if not summary:
                continue

            # 4. 保存到情景记忆 —— 走 EpisodicMemory.save() 这一唯一写入口，
            #    INSERT 与 FTS 同步在其内部完成，调用方不会再漏同步。
            episodic.save(
                content=f"每日摘要: {summary}",
                summary=summary,
                importance=6,  # importance=6
                memory_type="daily_summary",
                session_id=session_id,
                source="evolution",
            )

            # 5. 标记会话已摘要
            cursor.execute(
                """
                UPDATE sessions
                SET metadata = json_set(COALESCE(metadata, '{}'), '$.summarized', 1)
                WHERE id = ?
            """,
                [session_id],
            )

            processed += 1
            logger.info(f"会话 {session_id} 摘要完成: {summary[:50]}...")

        conn.commit()
        logger.info(f"每日摘要完成，处理了 {processed} 个会话")

        # 记录进化日志
        record_evolution_log(
            self.db,
            evolution_type="daily_summary",
            description=f"每日摘要完成，处理了 {processed} 个会话",
            status="success",
            trigger_condition=format_trigger_condition(sessions_scanned=len(sessions)),
            tokens_used=tracker.tokens_used,
            duration_ms=elapsed_ms(_started),
            metrics={
                "sessions_scanned": len(sessions),
                "sessions_summarized": processed,
                "llm_available": True,
                **tracker.metrics(),
            },
        )

        await self._emit_evolution_completed(
            items_processed=processed,
            duration_ms=int((time.monotonic() - start) * 1000),
        )
        return processed

<<<<<<< HEAD
    async def _generate_summary(
        self, messages: List[dict], llm, tracker=None
    ) -> Optional[str]:
=======
    async def _generate_summary(self, messages: List[dict], llm, tracker=None) -> str | None:
>>>>>>> origin/main
        """
        生成对话摘要（仅 LLM 路；无 LLM 时 run_async 已跳过整轮）。
        """
        if not messages or llm is None:
            return None

        # 构建消息文本
        messages_text = "\n".join(
            [
                f"[{msg['role']}]: {msg['content'][:200]}"
                for msg in messages[:20]  # 最多20条消息
            ]
        )

        try:
            prompt = f"""请总结以下对话的要点，生成一段简洁的摘要 (100字以内):

{messages_text}

摘要:"""

            return await self._complete_text(llm, prompt, tracker)
        except Exception as e:
            logger.error(f"LLM 生成摘要失败: {e}")
            return None


class MemoryPruningTask(BaseEvolutionTask):
    """
    记忆修剪任务

    功能:
    1. 删除 expires_at < now 的记忆
    2. 删除 importance<=1 且 30天未访问的记忆
    3. 删除低价值孤儿记忆（importance<=3 且长期未访问）
    4. 超过上限(默认1000条)时删除最旧最不重要的
    5. 质量合并 —— 删除"低质 + 陈旧 + 存在更优副本"的冗余记忆
    6. 质量分清理（软失效）—— 质量分低 且 长期未访问

    **近重复保护**：第 2-6 条只看 importance / access_count / created_at
    以及质量分，几份内容完全一样的记忆会被这几条规则一视同仁地删光 ——
    知识随之消失。因此先做一次近重复分组（字符二元组 Jaccard），每组
    挑出最优的一条当"组长"，组长不被任何规则删除，冗余副本才允许被清理。
    分组只覆盖 ``_load_prunable_rows`` 的扫描窗口，故窗口需容纳全部有效行。
    """

    def __init__(
        self,
        db=None,
        memory_manager=None,
        config: dict = None,
        hooks: Optional[Any] = None,
    ):
        super().__init__(db, memory_manager, hooks=hooks)
        self.config = config or {}
        self.max_memories = self.config.get("max_memories", _DEFAULT_MAX_MEMORIES)

    # ------------------------------------------------------------------ #
    # 近重复分组
    # ------------------------------------------------------------------ #

    def _scan_limit(self) -> int:
        """近重复分组单次能评估多少条。

        上限跟随 ``max_memories`` 放大 —— 修剪保留的记忆必须落在分组窗口
        内，否则它们可能认不出自己的组长，被后面的规则误删。两倍余量留
        给尚未被上限规则裁剪的临时峰值。
        """
        return max(_PRUNE_SCAN_MIN_ROWS, 2 * int(self.max_memories))

    def _load_prunable_rows(self) -> List[Dict]:
        """载入待评估的情景记忆行（有效 + 非 environment 标签）。"""
        conn = self.db.get_connection()
        cursor = conn.cursor()
        base_where = """
            WHERE is_valid = 1
              AND invalid_at IS NULL
              AND COALESCE(tags, '') NOT LIKE '%environment%'
        """
        limit = self._scan_limit()
        cursor.execute(f"SELECT COUNT(*) FROM memories_episodic {base_where}")
        total = cursor.fetchone()[0] or 0
        if total > limit:
            logger.warning(
                "有效情景记忆 %d 条超过近重复分组扫描窗口 %d，本次只评估最新的 "
                "%d 条；窗口外的最优副本可能失去组长保护",
                total,
                limit,
                limit,
            )
        cursor.execute(
            """
            SELECT e.id, e.content, e.importance, e.access_count, e.created_at,
                   e.accessed_at, e.tags, e.agent_id, f.feedback AS user_feedback
            FROM memories_episodic e
            LEFT JOIN memories_feedback f
              ON f.memory_id = e.id AND f.memory_type = 'episodic'
            WHERE e.is_valid = 1
              AND e.invalid_at IS NULL
              AND COALESCE(e.tags, '') NOT LIKE '%environment%'
            ORDER BY e.created_at DESC
            LIMIT ?
            """,
            [limit],
        )
        return [dict(row) for row in cursor.fetchall()]

    def _duplicate_leaders(self, rows: List[Dict]) -> Dict[str, str]:
        """近重复分组 —— 记忆 id → 所在组的组长 id。

        组长 = 组内最优的一条（importance / access_count / created_at / id
        逐项比较）；没有近重复的记忆映射到自己。
        """
        if len(rows) < 2:
            return {}
        return find_duplicate_leaders(rows)

    def _sole_valid_group_members(self, leaders: Dict[str, str]) -> set:
        """近重复组里"组内仅剩这一条有效记忆"的 id 集合。

        这些记忆是该组内容的唯一存世副本 —— 软失效它们等于整组知识丢失。
        组内还有其他有效成员时不在此列（那些成员仍是内容的备份）。
        """
        if not leaders:
            return set()
        groups: Dict[str, List[str]] = {}
        for member_id, leader_id in leaders.items():
            groups.setdefault(leader_id, []).append(member_id)
        conn = self.db.get_connection()
        sole_valid = set()
        for members in groups.values():
            if len(members) < 2:
                continue
            placeholders = ",".join(["?"] * len(members))
            try:
                rows = conn.execute(
                    "SELECT id FROM memories_episodic "
                    f"WHERE id IN ({placeholders}) "
                    "AND is_valid = 1 AND invalid_at IS NULL",
                    members,
                ).fetchall()
            except Exception:  # noqa: BLE001 — 查询失败不阻断清理
                logger.warning("近重复组有效成员查询失败", exc_info=True)
                continue
            if len(rows) == 1:
                sole_valid.add(rows[0][0])
        return sole_valid

    # ------------------------------------------------------------------ #
    # 专家保留策略（G3：MemoryPolicy.retention_days 的消费点）
    # ------------------------------------------------------------------ #

    def _load_agent_retention_days(self) -> Dict[str, Optional[int]]:
        """``agent_id`` → 保留天数；``None`` = 永久。

        读取 ``agents.memory_policy`` 并解析为 :class:`MemoryPolicy`。任何
        解析/读取失败都回退到空映射（全部交给默认硬规则），坏配置不阻断修剪。
        """
        try:
            rows = (
                self.db.get_connection()
                .execute("SELECT id, memory_policy FROM agents")
                .fetchall()
            )
        except Exception:  # noqa: BLE001 — 策略读取失败按“无策略”处理
            logger.warning("读取专家记忆策略失败，修剪回退默认规则", exc_info=True)
            return {}
        result: Dict[str, Optional[int]] = {}
        for row in rows:
            try:
                policy = parse_memory_policy(row["memory_policy"])
            except Exception:  # noqa: BLE001 — 单条坏策略不影响其他 agent
                logger.debug("解析记忆策略失败 agent=%s", row["id"], exc_info=True)
                continue
            result[row["id"]] = policy.retention_days
        return result

    def _partition_by_retention(
        self,
        rows: List[Dict],
        retention_days_by_agent: Dict[str, Optional[int]],
        now_ts: int,
    ) -> Tuple[set, List[Dict]]:
        """按专家保留策略把待评估行拆成（未到期受保护, 已到期待失效）。

        只处理带 ``agent_id`` 且该专家显式配置了策略的行；未配置策略或
        ``agent_id`` 为空的行不在拆分范围内，交给默认硬规则。
        """
        protected: set = set()
        expired: List[Dict] = []
        for row in rows:
            agent_id = row.get("agent_id")
            if not agent_id or agent_id not in retention_days_by_agent:
                continue
            days = retention_days_by_agent[agent_id]
            if days is None:
                # None = 永久保留
                protected.add(row["id"])
                continue
            cutoff = now_ts - int(days) * 24 * 3600 * 1000
            if int(row.get("created_at") or 0) < cutoff:
                expired.append(row)
            else:
                protected.add(row["id"])
        return protected, expired

    def _prune_by_agent_retention(self, rows: List[Dict], now_ts: int) -> int:
        """对超出专家保留天数的记忆做软失效（先失效，硬删留待后续周期）。

        与质量合并同口径：``invalid_at`` + ``is_valid=0`` + 清向量，可恢复
        可审计。硬删除推迟是为了不打断 ``memory_consolidation`` 的 supersedes
        链 —— 被删行可能仍需可查。
        """
        if not rows:
            return 0
        conn = self.db.get_connection()
        cursor = conn.cursor()
        invalidated = 0
        for row in rows:
            memory_id = row.get("id")
            cursor.execute(
                """
                UPDATE memories_episodic
                SET invalid_at = ?, is_valid = 0
                WHERE id = ? AND is_valid = 1 AND invalid_at IS NULL
                """,
                (now_ts, memory_id),
            )
            if cursor.rowcount <= 0:
                # 已被前面的硬规则删除
                continue
            try:
                cursor.execute(
                    "DELETE FROM memories_vec WHERE memory_id = ?", (memory_id,)
                )
            except Exception:  # noqa: BLE001 — 向量清理失败不阻断软失效
                logger.warning(
                    "向量索引删除失败 (memory_id=%s)", memory_id, exc_info=True
                )
            invalidated += 1
            _write_evolution_log(
                self.db,
                memory_type="episodic",
                memory_id=memory_id,
                operation="prune",
                before_content=str(row.get("content") or "")[:500],
                after_content="(invalidated)",
                reason="memory_pruning:retention",
            )
        if invalidated:
            conn.commit()
            logger.info("专家保留策略到期软失效: %d 条", invalidated)
        return invalidated

    # ------------------------------------------------------------------ #
    # 专家保留策略（G3：MemoryPolicy.retention_days 的消费点）
    # ------------------------------------------------------------------ #

    def _load_agent_retention_days(self) -> Dict[str, Optional[int]]:
        """``agent_id`` → 保留天数；``None`` = 永久。

        读取 ``agents.memory_policy`` 并解析为 :class:`MemoryPolicy`。任何
        解析/读取失败都回退到空映射（全部交给默认硬规则），坏配置不阻断修剪。
        """
        try:
            rows = (
                self.db.get_connection()
                .execute("SELECT id, memory_policy FROM agents")
                .fetchall()
            )
        except Exception:  # noqa: BLE001 — 策略读取失败按“无策略”处理
            logger.warning("读取专家记忆策略失败，修剪回退默认规则", exc_info=True)
            return {}
        result: Dict[str, Optional[int]] = {}
        for row in rows:
            try:
                policy = parse_memory_policy(row["memory_policy"])
            except Exception:  # noqa: BLE001 — 单条坏策略不影响其他 agent
                logger.debug("解析记忆策略失败 agent=%s", row["id"], exc_info=True)
                continue
            result[row["id"]] = policy.retention_days
        return result

    def _partition_by_retention(
        self,
        rows: List[Dict],
        retention_days_by_agent: Dict[str, Optional[int]],
        now_ts: int,
    ) -> Tuple[set, List[Dict]]:
        """按专家保留策略把待评估行拆成（未到期受保护, 已到期待失效）。

        只处理带 ``agent_id`` 且该专家显式配置了策略的行；未配置策略或
        ``agent_id`` 为空的行不在拆分范围内，交给默认硬规则。
        """
        protected: set = set()
        expired: List[Dict] = []
        for row in rows:
            agent_id = row.get("agent_id")
            if not agent_id or agent_id not in retention_days_by_agent:
                continue
            days = retention_days_by_agent[agent_id]
            if days is None:
                # None = 永久保留
                protected.add(row["id"])
                continue
            cutoff = now_ts - int(days) * 24 * 3600 * 1000
            if int(row.get("created_at") or 0) < cutoff:
                expired.append(row)
            else:
                protected.add(row["id"])
        return protected, expired

    def _prune_by_agent_retention(self, rows: List[Dict], now_ts: int) -> int:
        """对超出专家保留天数的记忆做软失效（先失效，硬删留待后续周期）。

        与质量合并同口径：``invalid_at`` + ``is_valid=0`` + 清向量，可恢复
        可审计。硬删除推迟是为了不打断 ``memory_consolidation`` 的 supersedes
        链 —— 被删行可能仍需可查。
        """
        if not rows:
            return 0
        conn = self.db.get_connection()
        cursor = conn.cursor()
        invalidated = 0
        for row in rows:
            memory_id = row.get("id")
            cursor.execute(
                """
                UPDATE memories_episodic
                SET invalid_at = ?, is_valid = 0
                WHERE id = ? AND is_valid = 1 AND invalid_at IS NULL
                """,
                (now_ts, memory_id),
            )
            if cursor.rowcount <= 0:
                # 已被前面的硬规则删除
                continue
            try:
                cursor.execute(
                    "DELETE FROM memories_vec WHERE memory_id = ?", (memory_id,)
                )
            except Exception:  # noqa: BLE001 — 向量清理失败不阻断软失效
                logger.warning(
                    "向量索引删除失败 (memory_id=%s)", memory_id, exc_info=True
                )
            invalidated += 1
            _write_evolution_log(
                self.db,
                memory_type="episodic",
                memory_id=memory_id,
                operation="prune",
                before_content=str(row.get("content") or "")[:500],
                after_content="(invalidated)",
                reason="memory_pruning:retention",
            )
        if invalidated:
            conn.commit()
            logger.info("专家保留策略到期软失效: %d 条", invalidated)
        return invalidated

    # ------------------------------------------------------------------ #
    # 质量合并
    # ------------------------------------------------------------------ #

    def _prune_low_quality(
        self,
        rows: List[Dict],
        leaders: Dict[str, str],
        now_ts: int,
        protected_ids: Optional[set] = None,
    ) -> int:
        """删除"低质 + 陈旧 + 有更优副本"的冗余记忆。

        判定用 :class:`MemoryQualityScorer`（质量分 < 阈值且长期未访问），
        再叠加近重复约束：**只删副本，从不删组长** —— 一组近重复里最优的
        那条永远留着，所以知识不会因为合并而丢失。

        软失效（``invalid_at`` + ``is_valid=0``）+ 清向量，可恢复、可审计。

        Args:
            rows: 待评估的情景记忆行
            leaders: 记忆 id → 所在近重复组的组长 id
<<<<<<< HEAD
            now_ts: 本次运行的毫秒时间戳
=======
            now_ts: 失效时间（毫秒），由调用方统一取，保证同批一致
            protected_ids: 受保护记忆（专家保留策略未到期）；不得清理
>>>>>>> origin/main

        Returns:
            实际删除条数
        """
        if len(rows) < 2:
            return 0

        # 语料用全库（而非抽样）—— 副本判定的参照物必须包含全部同类内容
        scorer = MemoryQualityScorer(corpus=rows, max_corpus=len(rows))
        conn = self.db.get_connection()
        cursor = conn.cursor()

        deleted = 0
        for row in rows:
            if deleted >= _PRUNE_QUALITY_DELETE_MAX:
                logger.warning(
                    f"质量合并达到单次上限 {_PRUNE_QUALITY_DELETE_MAX} 条，"
                    f"剩余留到下次运行"
                )
                break
            memory_id = row.get("id")
            # leaders[id] == id → 没有更优副本（要么是组长，要么本就唯一）
            if leaders.get(memory_id) == memory_id:
                continue
            # 专家保留策略未到期的记忆不受质量合并影响（G3 语义一致）。
            if protected_ids and memory_id in protected_ids:
                continue
            try:
                if not scorer.should_delete(row):
                    continue
            except Exception:
                logger.debug("质量评分失败 %s", memory_id, exc_info=True)
                continue

            cursor.execute(
                """
                UPDATE memories_episodic
                SET invalid_at = ?, is_valid = 0
                WHERE id = ? AND is_valid = 1 AND invalid_at IS NULL
                """,
                (now_ts, memory_id),
            )
            if cursor.rowcount <= 0:
                # 已被前面的规则硬删除
                continue
            # 软删除同样要清向量 —— 行还在主表，对账清扫看不见它
            try:
                cursor.execute(
                    "DELETE FROM memories_vec WHERE memory_id = ?", (memory_id,)
                )
            except Exception:
                logger.warning("向量索引删除失败 (memory_id=%s)", memory_id, exc_info=True)

            deleted += 1
            _write_evolution_log(
                self.db,
                memory_type="episodic",
                memory_id=memory_id,
                operation="prune",
                before_content=str(row.get("content") or "")[:500],
                after_content="(invalidated)",
                reason="memory_pruning:quality_merge",
            )

        if deleted:
            conn.commit()
            logger.info(f"质量合并删除冗余记忆: {deleted} 条")
        return deleted

    # ------------------------------------------------------------------ #
    # 2026-12-10 P0：年龄软归档 + semantic 容量
    # ------------------------------------------------------------------ #

    def _archive_stale_low_importance(
        self,
        rows: List[Dict],
        protected_ids: set,
        now_ts: int,
    ) -> int:
        """把"低重要性 + 超龄"的记忆软归档（invalid_at + is_valid=0）。

        为什么忽略 access_count：注入 system prompt 即 track_access，
        被注入过的低价值记忆会永久逃过 ``access_count=0`` 规则。年龄 + 低
        重要性是更可靠的生命周期信号；软失效保留可恢复性，可审计。

        ``protected_ids`` 只包含多成员近重复组的组长（unique 行不在其中），
        因此唯一行的过期低价值记忆会被归档，而"有副本可依托的组长"保留。
        """
        cutoff = now_ts - _AGE_ARCHIVE_DAYS * 24 * 3600 * 1000
        conn = self.db.get_connection()
        cursor = conn.cursor()
        archived = 0
        for row in rows:
            if archived >= _PRUNE_ARCHIVE_MAX:
                break
            memory_id = row.get("id")
            if memory_id in protected_ids:
                continue
            if int(row.get("importance") or 0) > 3:
                continue
            if int(row.get("created_at") or 0) >= cutoff:
                continue
            # 近 30 天仍有访问的"老但仍在用"记忆不归档（与规则 3/4 同口径）。
            accessed = row.get("accessed_at")
            if (
                accessed is not None
                and int(accessed) >= now_ts - _STALE_ACCESS_DAYS * 24 * 3600 * 1000
            ):
                continue
            cursor.execute(
                """
                UPDATE memories_episodic
                SET invalid_at = ?, is_valid = 0
                WHERE id = ? AND is_valid = 1 AND invalid_at IS NULL
                """,
                (now_ts, memory_id),
            )
            if cursor.rowcount <= 0:
                continue
            try:
                cursor.execute(
                    "DELETE FROM memories_vec WHERE memory_id = ?", (memory_id,)
                )
            except Exception:  # noqa: BLE001 — 向量清理失败不阻断归档
                logger.warning(
                    "向量索引删除失败 (memory_id=%s)", memory_id, exc_info=True
                )
            archived += 1
            _write_evolution_log(
                self.db,
                memory_type="episodic",
                memory_id=memory_id,
                operation="prune",
                before_content=str(row.get("content") or "")[:500],
                after_content="(archived)",
                reason="memory_pruning:age_archive",
            )
        if archived:
            conn.commit()
            logger.info("年龄软归档: %d 条", archived)
        return archived

    def _prune_semantic_capacity(self, now_ts: int) -> int:
        """semantic 表容量上限：超出时软失效最旧的超额行。

        ``memories_semantic`` 没有 importance/access_count 列，只能按
        ``created_at`` 排序淘汰最旧的行；软失效（invalid_at）保留可恢复性。
        """
        cap = int(
            self.config.get("max_semantic_memories", _SEMANTIC_DEFAULT_MAX_MEMORIES)
        )
        conn = self.db.get_connection()
        cursor = conn.cursor()
        count = cursor.execute(
            "SELECT COUNT(*) FROM memories_semantic WHERE invalid_at IS NULL"
        ).fetchone()[0] or 0
        excess = int(count) - cap
        if excess <= 0:
            return 0
        rows = cursor.execute(
            """
            SELECT id, content FROM memories_semantic
            WHERE invalid_at IS NULL
            ORDER BY created_at ASC, id ASC
            LIMIT ?
            """,
            [excess],
        ).fetchall()
        invalidated = 0
        for row in rows:
            cursor.execute(
                "UPDATE memories_semantic SET invalid_at = ? "
                "WHERE id = ? AND invalid_at IS NULL",
                (now_ts, row["id"]),
            )
            if cursor.rowcount <= 0:
                continue
            try:
                cursor.execute(
                    "DELETE FROM memories_vec WHERE memory_id = ?", (row["id"],)
                )
            except Exception:  # noqa: BLE001
                logger.warning(
                    "向量索引删除失败 (memory_id=%s)", row["id"], exc_info=True
                )
            invalidated += 1
            _write_evolution_log(
                self.db,
                memory_type="semantic",
                memory_id=row["id"],
                operation="prune",
                before_content=str(row["content"] or "")[:500],
                after_content="(invalidated)",
                reason="memory_pruning:semantic_cap",
            )
        if invalidated:
            conn.commit()
            logger.info("semantic 容量清理: %d 条", invalidated)
        return invalidated

    async def run_async(self):
        """执行记忆修剪"""
        start = time.monotonic()
        logger.info("开始执行记忆修剪任务...")
        _started = time.monotonic()

        conn = self.db.get_connection()
        cursor = conn.cursor()

        total_deleted = 0
        now_ts = now_ms()
        thirty_days_ago = now_ts - 30 * 24 * 3600 * 1000

        # 修剪前的有效记忆数 —— 用来算"还剩多少"（规则逐条删，改用末尾
        # 查到的数会重复扣减）
        cursor.execute("SELECT COUNT(*) FROM memories_episodic WHERE is_valid = 1")
        initial_count = cursor.fetchone()[0]

        # 1. 删除过期记忆
        cursor.execute(
            """
            DELETE FROM memories_episodic
            WHERE expires_at IS NOT NULL AND expires_at < ?
        """,
            [now_ts],
        )
        expired_deleted = cursor.rowcount
        total_deleted += expired_deleted
        logger.info(f"删除过期记忆: {expired_deleted} 条")
        if expired_deleted > 0:
            _write_evolution_log(
                self.db,
                memory_type="episodic",
                memory_id=f"batch:expired:{now_ts}",
                operation="prune",
                before_content=str(expired_deleted),
                reason="memory_pruning:expired",
            )

        # 2. 近重复分组 —— 组长受保护，避免整组被下面的规则删光。
        #    放在过期清理之后算：过期行已经不在库里，不该参与分组
        #    （否则组长可能是个马上要删的过期行，整组仍会被连坐）。
        prunable_rows = self._load_prunable_rows()
        leaders = self._duplicate_leaders(prunable_rows)
        group_sizes: Dict[str, int] = {}
        for leader_id in leaders.values():
            group_sizes[leader_id] = group_sizes.get(leader_id, 0) + 1
        protected_ids = {lid for lid, n in group_sizes.items() if n > 1}
        if protected_ids:
            logger.info(f"近重复分组: {len(protected_ids)} 组组长受保护")

        # G3：专家保留策略 —— 未到期的记忆纳入保护集（默认硬规则跳过），
        # 已到期的在默认规则之后做软失效。
        retention_days_by_agent = self._load_agent_retention_days()
        retention_protected, retention_expired = self._partition_by_retention(
            prunable_rows, retention_days_by_agent, now_ts
        )
        if retention_protected:
            protected_ids |= retention_protected
            logger.info(f"专家保留策略保护 {len(retention_protected)} 条未到期记忆")
        # P1: 用户点赞（👍）的记忆永不自动清理（硬规则/归档/质量合并全豁免）。
        feedback_protected = {
            row.get("id")
            for row in prunable_rows
            if row.get("user_feedback") == "up"
        }
        if feedback_protected:
            protected_ids |= feedback_protected
            logger.info(f"用户点赞保护 {len(feedback_protected)} 条记忆")
        # 受保护的组长不参与后面的清理
        protect_sql = ""
        protect_params: List = []
        if protected_ids:
            protect_sql = " AND id NOT IN ({})".format(
                ",".join(["?"] * len(protected_ids))
            )
            protect_params = list(protected_ids)

        # 3. 删除极低价值且长期未访问的记忆
        # （environment 标签 = 本机工具链事实，豁免清理：环境记忆化 PR）
        # 2026-12-10 P0：注入即 track_access 会刷新 access_count/accessed_at，
        # 原 "access_count = 0" 让被注入过的低价值记忆永久免疫 —— 改为
        # "从未访问 或 访问已陈旧"，用 accessed_at 的真实陈旧度判定。
        cursor.execute(
            """
            DELETE FROM memories_episodic
            WHERE importance <= 1
            AND (access_count = 0 OR (accessed_at IS NOT NULL AND accessed_at < ?))
            AND created_at < ?
            AND COALESCE(tags, '') NOT LIKE '%environment%'
            """
            + protect_sql,
            [thirty_days_ago, thirty_days_ago] + protect_params,
        )
        low_value_deleted = cursor.rowcount
        total_deleted += low_value_deleted
        logger.info(f"删除低价值记忆: {low_value_deleted} 条")
        if low_value_deleted > 0:
            _write_evolution_log(
                self.db,
                memory_type="episodic",
                memory_id=f"batch:low_value:{now_ts}",
                operation="prune",
                before_content=str(low_value_deleted),
                reason="memory_pruning:low_value",
            )

        # 4. 删除孤儿记忆（无关联会话且无重要内容）
        # 2026-12-10 P0：同规则 3，用 accessed_at 陈旧度替代 access_count=0。
        cursor.execute(
            """
            DELETE FROM memories_episodic
            WHERE session_id IS NOT NULL
            AND importance <= 3
            AND (access_count = 0 OR (accessed_at IS NOT NULL AND accessed_at < ?))
            AND created_at < ?
            AND COALESCE(tags, '') NOT LIKE '%environment%'
            """
            + protect_sql,
            [thirty_days_ago, thirty_days_ago] + protect_params,
        )
        orphaned_deleted = cursor.rowcount
        total_deleted += orphaned_deleted
        logger.info(f"删除孤儿记忆: {orphaned_deleted} 条")
        if orphaned_deleted > 0:
            _write_evolution_log(
                self.db,
                memory_type="episodic",
                memory_id=f"batch:orphaned:{now_ts}",
                operation="prune",
                before_content=str(orphaned_deleted),
                reason="memory_pruning:orphaned",
            )

        # 5. 超过上限时删除最旧的
        #    只统计仍然有效的行 —— 质量合并走的是软删除，不该占额度
        cursor.execute(
            "SELECT COUNT(*) FROM memories_episodic WHERE is_valid = 1"
        )
        current_count = cursor.fetchone()[0]

        if current_count > self.max_memories:
            excess = current_count - self.max_memories
            cursor.execute(
                """
                DELETE FROM memories_episodic
                WHERE id IN (
                    SELECT id FROM memories_episodic
                    WHERE is_valid = 1
                    AND COALESCE(tags, '') NOT LIKE '%environment%'
                    ORDER BY importance ASC, created_at ASC
                    LIMIT ?
                )
                """
                + protect_sql,
                [excess] + protect_params,
            )
            limit_deleted = cursor.rowcount
            total_deleted += limit_deleted
            logger.info(f"超过上限删除: {limit_deleted} 条")
            if limit_deleted > 0:
                _write_evolution_log(
                    self.db,
                    memory_type="episodic",
                    memory_id=f"batch:limit:{now_ts}",
                    operation="prune",
                    before_content=str(limit_deleted),
                    reason="memory_pruning:limit",
                )


        conn.commit()

        # 5.5 专家保留策略到期软失效（先失效，硬删留待后续周期）
        retention_deleted = self._prune_by_agent_retention(retention_expired, now_ts)
        total_deleted += retention_deleted
<<<<<<< HEAD
        # 6. 质量合并 —— 删掉"低质 + 陈旧 + 有更优副本"的冗余记忆。
        #    必须排在低质量软失效之前：合并规则按组判定、组长受保护，
        #    若先软失效，整组会被一起抹平，重复内容就此丢失。
        quality_deleted = self._prune_low_quality(prunable_rows, leaders, now_ts)
        total_deleted += quality_deleted

        # 7. 质量分清理（软失效）：质量分低 **且** 长期未访问。
        #    与上面四条硬删除规则不重叠 —— 它们按固定门槛扫，这里按
        #    "写得差 + 从未有用过 + 已经放了很久" 综合判定。
        quality_pruned = await self._prune_low_quality_memories(
            leaders, protected_ids
        )
        if quality_pruned:
            logger.info(f"低质量记忆软失效: {quality_pruned} 条")

=======

        # 6. 质量合并 —— 删掉"低质 + 陈旧 + 有更优副本"的冗余记忆。
        #    放在最后：前面的规则已经清掉的行不必再评一次分。
        quality_deleted = self._prune_low_quality(
            prunable_rows, leaders, now_ts, protected_ids
        )
        total_deleted += quality_deleted

>>>>>>> origin/main
        # 6.5 2026-12-10 P0：年龄软归档 + semantic 容量（可恢复的软失效）。
        age_archived = self._archive_stale_low_importance(
            prunable_rows, protected_ids, now_ts
        )
        semantic_capped = self._prune_semantic_capacity(now_ts)
        total_deleted += age_archived + semantic_capped

<<<<<<< HEAD
        conn.commit()

=======
>>>>>>> origin/main
        # D1 (P6): 向量库补偿式对账 —— 上面的批量 DELETE 只写主表,
        # memories_vec 的对应条目由对账清扫, 避免已删记忆仍被向量检索命中。
        orphan_vectors = prune_orphan_vectors(self.db)

        logger.info(f"记忆修剪完成，共删除 {total_deleted} 条记忆")

        # 记录进化日志
        record_evolution_log(
            self.db,
            evolution_type="memory_pruning",
            description=(
                f"记忆修剪完成，删除了 {total_deleted} 条记忆，"
                f"当前记忆数: {initial_count - total_deleted}，"
<<<<<<< HEAD
                f"低质量软失效: {quality_pruned} 条，"
=======
>>>>>>> origin/main
                f"清理孤儿向量: {orphan_vectors} 条，"
                f"专家保留策略软失效: {retention_deleted} 条，"
                f"年龄软归档: {age_archived} 条，"
                f"semantic 容量清理: {semantic_capped} 条"
            ),
            status="success",
            trigger_condition=format_trigger_condition(
                threshold_days=30,
                max_memories=self.max_memories,
                retention_agents=len(retention_days_by_agent),
            ),
            tokens_used=0,
            duration_ms=elapsed_ms(_started),
            metrics={
                "memories_deleted": total_deleted,
                "memories_remaining": initial_count - total_deleted,
                "memories_quality_pruned": quality_pruned,
                "orphan_vectors_cleaned": orphan_vectors,
                "retention_invalidated": retention_deleted,
                "age_archived": age_archived,
                "semantic_capped": semantic_capped,
                "llm_calls": 0,
            },
        )

        await self._emit_evolution_completed(
            items_processed=total_deleted,
            duration_ms=int((time.monotonic() - start) * 1000),
        )
        return total_deleted

    async def _prune_low_quality_memories(
        self,
        leaders: Optional[Dict[str, str]] = None,
        protected_ids: Optional[set] = None,
    ) -> int:
        """按质量分软失效长期未访问的低质量记忆（不物理删除）。

        与上面四条硬删除规则的分工：这里只处理"质量分低 **且** 超过 90 天
        未被访问"的记忆，用软失效（``invalid_at`` + ``is_valid=0``）而非
        DELETE —— 物理删除会切断 ``supersedes`` 链，事后无法追溯。
        ``tags`` 含 ``environment`` 的记忆豁免（已验证的环境解决方案，
        往往是低频但高价值的）。

        Args:
            leaders: 近重复分组（记忆 id → 组长 id）。组长是各组内容的
                唯一代表，跳过它 —— 否则整组近重复会被抹平，重复内容
                就此丢失。

        Returns:
            本次软失效的记忆条数。
        """
        # 与近重复分组共用同一扫描窗口：既给 O(n²) 的独特性评分设上限，
        # 又让规则 6 不再无界扫库。窗口正常情况下覆盖全部有效行。
        try:
            rows = self._load_prunable_rows()
        except Exception as exc:  # noqa: BLE001 — 读取失败不拖垮修剪任务
            logger.warning(f"低质量记忆读取失败: {exc}")
            return 0
        if not rows:
            return 0

        scorer = MemoryQualityScorer(corpus=rows)
        invalid_ts = now_ms()
        # 组长受保护。判定靠"有没有别的记忆映射到它" —— 独条映射到自己，
        # 不算组长（否则独条永不被软失效，这条规则就形同虚设）。
        group_leaders = {
            leader for member, leader in (leaders or {}).items() if member != leader
        }
        sole_valid = self._sole_valid_group_members(leaders or {})
        pruned = 0
        for row in rows:
            memory_id = row.get("id")
            if memory_id in group_leaders or memory_id in sole_valid:
                continue
            # 专家保留策略未到期的记忆不受质量清理影响（G3 语义一致）。
            if protected_ids and memory_id in protected_ids:
                continue
            if "environment" in (row.get("tags") or ""):
                continue
            try:
                if not scorer.should_delete(row):
                    continue
                quality = scorer.calculate_quality_score(row)
            except Exception as exc:  # noqa: BLE001 — 单条评分失败跳过
                logger.debug(f"记忆质量评分失败({row.get('id')}): {exc}")
                continue
            if self._soft_invalidate_memory(row, invalid_ts, quality):
                pruned += 1
        return pruned

    def _soft_invalidate_memory(self, row: dict, now_ms: int, quality: float) -> bool:
        """软失效一条记忆，并同步清掉它的向量条目。"""
        memory_id = row.get("id")
        if not memory_id:
            return False
        conn = self.db.get_connection()
        try:
            cursor = conn.execute(
                """
                UPDATE memories_episodic
                SET invalid_at = ?, is_valid = 0
                WHERE id = ? AND is_valid = 1 AND invalid_at IS NULL
                """,
                (now_ms, memory_id),
            )
            if cursor.rowcount <= 0:
                return False
        except Exception as exc:  # noqa: BLE001 — 单条失效失败不影响其余
            logger.warning(f"低质量记忆失效失败({memory_id}): {exc}")
            return False
        # 主表行保留供审计，但失效记忆不应再被向量检索命中（best-effort）
        with suppress(sqlite3.DatabaseError):
            conn.execute("DELETE FROM memories_vec WHERE memory_id = ?", (memory_id,))
        conn.commit()
        _write_evolution_log(
            self.db,
            memory_type="episodic",
            memory_id=memory_id,
            operation="prune_quality",
            before_content=(row.get("content") or "")[:200],
            after_content=f"quality={quality:.2f}",
            reason="memory_pruning:low_quality",
        )
        return True


class PreferenceLearningTask(BaseEvolutionTask):
    """
    偏好学习任务

    功能:
    1. 获取用户反馈消息
    2. 分析偏好模式 (response_length, tone, detail_level)
    3. 保存到语义记忆
    """

    LLM_PURPOSE = "偏好学习"

    def __init__(
        self,
        db=None,
        memory_manager=None,
        llm_client=None,
        config: dict = None,
        hooks: Optional[Any] = None,
    ):
        super().__init__(db, memory_manager, hooks=hooks)
        self.llm = llm_client
        self.config = config or {}

    async def run_async(self):
        """执行偏好学习

        双路分析（对标 hermes-agent: 偏好应语义化理解而非关键词匹配）:
        1. 关键词路（零依赖兜底）: LIKE 扫描显式反馈关键词 → 规则映射
        2. LLM 路（配置了端点时）: 近 7 天用户消息采样 → LLM 抽取有明确
           证据的稳定偏好 JSON → 覆盖关键词基线
        持久化不变: semantic 记忆 + preferences 表 + evolution_log 审计。
        """
        start = time.monotonic()
        logger.info("开始执行偏好学习任务...")
        _started = time.monotonic()
        tracker = LlmUsageTracker()

        conn = self.db.get_connection()
        cursor = conn.cursor()

        # 1a. 关键词路: 获取近期反馈消息（包含反馈关键词的用户消息）
        cursor.execute("""
            SELECT id, session_id, content, created_at
            FROM messages
            WHERE role = 'user'
            AND (
                content LIKE '%反馈%' OR
                content LIKE '%评分%' OR
                content LIKE '%喜欢%' OR
                content LIKE '%不喜欢%' OR
                content LIKE '%太短%' OR
                content LIKE '%太长%' OR
                content LIKE '%详细%' OR
                content LIKE '%简单%'
            )
            ORDER BY created_at DESC
            LIMIT 50
        """)

        feedback_messages = cursor.fetchall()
        logger.info(f"找到 {len(feedback_messages)} 条关键词反馈消息")

        # 1b. LLM 路: 近 7 天用户消息采样（不受关键词预过滤, 语义化理解）
        llm = self._resolve_llm()
        llm_preferences: Dict[str, str] = {}
        llm_free_text: List[Dict[str, str]] = []
        if llm is not None:
            recent_messages = self._fetch_recent_user_messages(cursor)
<<<<<<< HEAD
            llm_preferences, llm_free_text = await self._analyze_preferences_with_llm(
=======
            llm_preferences = await self._analyze_preferences_with_llm(
>>>>>>> origin/main
                llm, recent_messages, tracker
            )
            if llm_preferences or llm_free_text:
                logger.info(
                    f"LLM 偏好抽取命中 {len(llm_preferences)} 个维度 / "
                    f"{len(llm_free_text)} 条自由文本"
                )
        else:
            logger.debug("LLM 不可用，偏好学习仅走关键词路径")

        # 2. 分析偏好模式: 关键词结果 + LLM 结果覆盖
        preferences = self._analyze_preferences(feedback_messages)
        preferences.update(llm_preferences)

        # 值域白名单: 维度→合法取值的单一真相源在 preference_labels。
        # 关键词/LLM 路径一旦映射出非法值（如 detail_level=detailed），
        # format_preference 查不到 value label 便回落到原始字符串落库，
        # 产生"用户偏好详细程度: detailed"这类中英混杂脏数据。
        # 已知维度丢弃非法取值；未知维度保留，维持 format_preference 的
        # 前向兼容回落行为。
        preferences = {
            key: value
            for key, value in preferences.items()
            if key not in PREFERENCE_VALUE_LABELS
            or value in PREFERENCE_VALUE_LABELS[key]
        }

        # 证据门槛: 关键词与 LLM 采样均无信号时不落库 ——
        # 关键词路径只返回**有命中**的维度（无证据也写入会用默认值
        # 覆盖用户此前学到的偏好，preferences 表是 ON CONFLICT DO UPDATE）。
        if not feedback_messages and not llm_preferences and not llm_free_text:
            logger.info("没有发现新的反馈（关键词与 LLM 采样均无信号），跳过")
<<<<<<< HEAD
            await self._emit_evolution_completed(
                items_processed=0,
                duration_ms=int((time.monotonic() - start) * 1000),
            )
=======
>>>>>>> origin/main
            record_evolution_log(
                self.db,
                evolution_type="preference_learning",
                description="跳过: 关键词与 LLM 采样均无偏好信号",
                status=STATUS_SKIPPED,
                trigger_condition=format_trigger_condition(evidence=0),
                tokens_used=tracker.tokens_used,
                duration_ms=elapsed_ms(_started),
                metrics={"preferences_learned": 0, **tracker.metrics()},
            )
            return 0

        if not preferences and not llm_free_text:
            logger.info("无法分析出明确偏好")
<<<<<<< HEAD
            await self._emit_evolution_completed(
                items_processed=0,
                duration_ms=int((time.monotonic() - start) * 1000),
            )
=======
>>>>>>> origin/main
            record_evolution_log(
                self.db,
                evolution_type="preference_learning",
                description="跳过: 未解析出明确偏好维度",
                status=STATUS_SKIPPED,
                trigger_condition=format_trigger_condition(
                    feedback_messages=len(feedback_messages),
                    llm_dimensions=len(llm_preferences),
                ),
                tokens_used=tracker.tokens_used,
                duration_ms=elapsed_ms(_started),
                metrics={"preferences_learned": 0, **tracker.metrics()},
            )
            return 0

        # 3. 保存到语义记忆
        profile_lines = [format_preference(k, v) for k, v in preferences.items()]
        profile_lines.extend(
            f"用户偏好{item['category']}: {item['preference']}" for item in llm_free_text
        )
        profile_text = "\n".join(profile_lines)
        memory_id = str(uuid.uuid4())
        now_ts = int(time.time())

        summary_parts = [
            f"{PREFERENCE_DIMENSION_LABELS.get(key, key)}="
            f"{PREFERENCE_VALUE_LABELS.get(key, {}).get(value, value)}"
            for key, value in preferences.items()
        ]
        summary_parts.extend(
            f"{item['category']}: {item['preference']}" for item in llm_free_text
        )

        cursor.execute(
            """
            INSERT INTO memories_semantic
            (id, content, summary, tags, created_at)
            VALUES (?, ?, ?, ?, ?)
        """,
            (
                memory_id,
                f"用户偏好总结:\n{profile_text}",
                "用户偏好: " + ", ".join(summary_parts),
                '["user_preference", "evolution"]',
                now_ts,
            ),
        )

        # 同时更新用户偏好表
        for key, value in preferences.items():
            cursor.execute(
                """
                INSERT INTO preferences (key, value, value_type, category, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value = excluded.value,
                    updated_at = excluded.updated_at
            """,
                (f"pref_{key}", str(value), "string", "preference", now_ts, now_ts),
            )

        conn.commit()

        # P0-2：同步写入 user_profile，让学到的偏好真正进 system prompt
        # 用全局单例（与进程共享，不构造局部实例避免快照分裂）；upsert 走
        # 结构化维度覆盖（dimension=key），新偏好自动 supersedes 旧偏好。
        try:
            from backend.memory.user_profile import get_user_profile

            profile_store = get_user_profile(self.db)
            for key, value in preferences.items():
                profile_store.upsert(
                    content=format_preference(key, value),
                    category="preference",
                    importance=6,
                    source="evolution",
                    evidence_session_id=None,
                    dimension=key,
                )
            for item in llm_free_text:
                profile_store.add(
                    content=f"用户偏好{item['category']}: {item['preference']}",
                    category="preference",
                    importance=6,
                )
        except Exception as exc:  # noqa: BLE001 — 偏好写 user_profile 是旁路，不阻断主流程
            logger.warning(f"偏好写入 user_profile 失败（旁路）: {exc}")

        logger.info(f"偏好学习完成: {preferences} + {len(llm_free_text)} 条自由文本")

        # 记录进化日志
        llm_available = self._resolve_llm() is not None
        record_evolution_log(
            self.db,
            evolution_type="preference_learning",
            description=(
                f"偏好学习完成，分析出 {len(preferences)} 个偏好维度"
                f" / {len(llm_free_text)} 条自由文本偏好"
                + ("" if llm_available else "（LLM 不可用，仅关键词路径）")
            ),
            status="success",
            after_state=profile_text,
            trigger_condition=format_trigger_condition(
                feedback_messages=len(feedback_messages),
                llm_available=llm_available,
            ),
            tokens_used=tracker.tokens_used,
            duration_ms=elapsed_ms(_started),
            metrics={
                "preferences_learned": len(preferences),
                "free_text_preferences": len(llm_free_text),
                "llm_available": llm_available,
                **tracker.metrics(),
            },
        )

        return len(preferences) + len(llm_free_text)

    def _analyze_preferences(self, feedback_messages: List[dict]) -> Dict[str, str]:
        """关键词路径分析用户偏好。

        只返回**有证据**的维度 —— 没有命中关键词的维度不落库，避免用
        默认值覆盖用户此前学到的偏好（``preferences`` 表是
        ``ON CONFLICT(key) DO UPDATE``，写入即覆盖）。

        Args:
            feedback_messages: 反馈消息列表

        Returns:
            偏好字典（键 → 机器值），可能为空
        """
        preferences: Dict[str, str] = {}

        # 简单的关键词分析
        # response_length 与 detail_level 的合法值域见 preference_labels.PREFERENCE_VALUE_LABELS：
        #   response_length ∈ {short, medium, long, detailed}
        #   detail_level    ∈ {brief, medium, comprehensive}
        # "detailed" 属于 response_length 的枚举，此前误填进 detail_level，
        # 导致 format_preference 查不到 value label 而回落到原始字符串，
        # 渲染出"用户偏好详细程度: detailed"这种中英混杂文本。
        length_prefs = {
            "太短": "long",
            "太长": "short",
            "简短": "short",
            "简洁": "short",
            "详细": "detailed",
        }
        tone_prefs = {
            "友好": "friendly",
            "专业": "professional",
            "幽默": "humorous",
            "严肃": "formal",
        }
        detail_prefs = {
            "详细": "comprehensive",
            "全面": "comprehensive",
            "复杂": "comprehensive",
            "简单": "brief",
            "简洁": "brief",
        }
        code_style_prefs = {
            "函数式": "functional",
            "面向对象": "oop",
            "OOP": "oop",
            "functional": "functional",
        }
        comment_prefs = {
            "别加注释": "none",
            "不用加注释": "none",
            "不要注释": "none",
            "加注释": "detailed",
            "详细注释": "detailed",
            "关键注释": "minimal",
        }
        explanation_prefs = {
            "详细推导": "detailed",
            "详细解释": "detailed",
            "直接给答案": "direct",
            "直接给结果": "direct",
            "简要说明": "brief",
        }

        for msg in feedback_messages:
            content = msg["content"]

            for keyword, pref in length_prefs.items():
                if keyword in content:
                    preferences["response_length"] = pref

            for keyword, pref in tone_prefs.items():
                if keyword in content:
                    preferences["tone"] = pref

            for keyword, pref in detail_prefs.items():
                if keyword in content:
                    preferences["detail_level"] = pref

            for keyword, pref in code_style_prefs.items():
                if keyword in content:
                    preferences["code_style"] = pref

            for keyword, pref in comment_prefs.items():
                if keyword in content:
                    preferences["comment_preference"] = pref

            for keyword, pref in explanation_prefs.items():
                if keyword in content:
                    preferences["explanation_depth"] = pref

        return preferences

    def _fetch_recent_user_messages(self, cursor, days: int = 7):
        """取近 N 天用户消息采样（LLM 路输入, 不做关键词预过滤）"""
        try:
            sample_limit = int(self.config.get("llm_sample_limit", 100))
        except (TypeError, ValueError):
            sample_limit = 100
        cursor.execute(
            """
            SELECT id, session_id, content, created_at
            FROM messages
            WHERE role = 'user'
              AND created_at >= ?
            ORDER BY created_at DESC
            LIMIT ?
            """,
            (int(time.time()) - days * 86400, sample_limit),
        )
        return cursor.fetchall()

    async def _analyze_preferences_with_llm(
        self, llm, recent_messages: List[dict], tracker=None
<<<<<<< HEAD
    ) -> Tuple[Dict[str, str], List[Dict[str, str]]]:
=======
    ) -> Dict[str, str]:
>>>>>>> origin/main
        """LLM 抽取稳定偏好（只输出有明确证据的维度，宽容解析）

        Returns:
            ``(structured, free_text)``：
            * structured —— 形如 ``{"response_length": "short", ...}`` 的枚举维度；
            * free_text —— 形如 ``[{"category": "代码风格", "preference": "..."}]``
              的自由文本偏好（枚举维度覆盖不了的具体要求）。

            LLM 失败 / 输出不可解析 / 无证据时返回 ``({}, [])``。
        """
        if llm is None or not recent_messages:
            return {}, []

        # 消息截断: 单条 200 字符足够表达偏好, 控制提示词体积
        # （recent_messages 为 sqlite3.Row 或 dict, 统一用下标访问）
        lines = []
        for msg in recent_messages:
            try:
                content = msg["content"]
            except (KeyError, IndexError, TypeError):
                continue
            if content:
                lines.append(f"- {content[:200]}")
        if not lines:
            return {}, []

        prompt = (
            "以下是用户最近与 AI 助手的对话消息采样。请从中提取用户的稳定偏好，"
            "只关注以下维度（取值约定）:\n"
            "- response_length: short / medium / long / detailed（用户对回复长度的要求）\n"
            "- tone: friendly / professional / humorous / formal（用户期望的语气）\n"
            "- detail_level: brief / medium / comprehensive（用户期望的详细程度）\n"
            "- code_style: functional / oop / mixed（用户偏好的代码风格）\n"
            "- comment_preference: none / minimal / detailed（用户对代码注释的偏好）\n"
            "- explanation_depth: direct / brief / detailed（用户期望的解释深度）\n\n"
            "严格要求:\n"
            "1. 只输出用户**明确表达过**的偏好（例如『回答简短点』『用函数式风格』『别加注释』）；\n"
            "2. 没有证据的维度直接省略，不要猜测；\n"
            "3. 只输出 JSON 对象，无其他文字。\n\n"
            "输出格式:\n"
            '{"structured": {"response_length": "short"}, '
            '"free_text": [{"category": "代码风格", "preference": "偏好函数式编程，避免 class"}]}\n'
            "structured 放能归入上述枚举维度的偏好；free_text 放枚举维度覆盖不了的"
            "具体要求（例如『关键函数需要 docstring』『回复里先给结论再给推导』），"
            "没有就写空数组 []。\n\n"
            "用户消息采样:\n" + "\n".join(lines)
        )

        try:
            # 统一走基类 _complete_text：正确处理生产 LLMResponse dataclass
            # （.content）、dict 与纯字符串客户端，避免误用 .get() 丢结果。
            content = await self._complete_text(llm, prompt, tracker)
        except Exception as exc:  # noqa: BLE001 — LLM 故障降级, 不抛出
            logger.warning(f"偏好学习 LLM 调用失败，忽略本轮 LLM 信号: {exc}")
            return {}, []

        return self._parse_preference_json(content if isinstance(content, str) else "")

    def _parse_preference_json(
        self, raw: str
    ) -> Tuple[Dict[str, str], List[Dict[str, str]]]:
        """宽容解析 LLM 输出的偏好 JSON（容忍代码围栏与多余文字）。

        兼容两种输出形态：
        * 嵌套式 ``{"structured": {...}, "free_text": [...]}``（当前 prompt）
        * 扁平式 ``{"response_length": "short"}``（旧 prompt / 保守模型）

        Returns:
            ``(structured, free_text)`` —— 结构化维度字典 + 自由文本偏好列表。
            解析失败时返回 ``({}, [])``。
        """
        import json

        if not raw:
            return {}, []
        text = raw.strip()
        # 剥离 ```json ... ``` 围栏
        if text.startswith("```"):
            text = text.strip("`")
            if text.lower().startswith("json"):
                text = text[4:]
        # 截取首个 { 到末个 } 之间
        start, end = text.find("{"), text.rfind("}")
        if start == -1 or end <= start:
            return {}, []
        try:
            data = json.loads(text[start : end + 1])
        except json.JSONDecodeError:
            return {}, []
        if not isinstance(data, dict):
            return {}, []

        # 白名单从 PREFERENCE_VALUE_LABELS 派生 —— 维度与合法取值的
        # 单一真相源在 backend/memory/preference_labels.py，
        # 这里不再各写一份（曾因两处不同步漏掉新维度）。
        allowed = {key: set(values) for key, values in PREFERENCE_VALUE_LABELS.items()}

        # 嵌套式取 structured 子对象；扁平式整个对象就是结构化偏好
        raw_structured = data.get("structured")
        if not isinstance(raw_structured, dict):
            raw_structured = data

        structured: Dict[str, str] = {}
        for key, allowed_values in allowed.items():
            value = raw_structured.get(key)
            if isinstance(value, str) and value.lower() in allowed_values:
                structured[key] = value.lower()

        free_text: List[Dict[str, str]] = []
        raw_free_text = data.get("free_text")
        if isinstance(raw_free_text, list):
            for item in raw_free_text:
                if not isinstance(item, dict):
                    continue
                category = str(item.get("category", "")).strip()
                preference = str(item.get("preference", "")).strip()
                if not category or not preference:
                    continue
                free_text.append(
                    {"category": category[:20], "preference": preference[:120]}
                )

        return structured, free_text


class ImportanceReevaluationTask(BaseEvolutionTask):
    """
    重要性重评估任务

    功能:
    1. 高重要性(>=7)但长期未访问 -> 降低重要性
    2. 低重要性(<=4)但频繁访问 -> 提高重要性
    """

    def __init__(
        self,
        db=None,
        memory_manager=None,
        config: dict = None,
        hooks: Optional[Any] = None,
    ):
        super().__init__(db, memory_manager, hooks=hooks)
        self.config = config or {}

    async def run_async(self):
        """执行重要性重评估"""
        start = time.monotonic()
        logger.info("开始执行重要性重评估任务...")
        _started = time.monotonic()

        conn = self.db.get_connection()
        cursor = conn.cursor()

        now_ts = now_ms()
        seven_days_ago = now_ts - 7 * 24 * 3600 * 1000
        thirty_days_ago = now_ts - 30 * 24 * 3600 * 1000

        total_adjusted = 0

        # 1. 重评估长期未访问的高重要性记忆
        # （environment 标签豁免：环境事实不因低频而降权）
        cursor.execute(
            """
            SELECT id, importance, access_count, content
            FROM memories_episodic
            WHERE importance >= 7
            AND access_count < 2
            AND created_at < ?
            AND COALESCE(tags, '') NOT LIKE '%environment%'
        """,
            [seven_days_ago],
        )

        high_importance = cursor.fetchall()
        logger.info(f"高重要性长期未访问记忆: {len(high_importance)} 条")

        for memory in high_importance:
            new_importance = max(5, memory["importance"] - 1)  # 最低降到5
            if new_importance != memory["importance"]:
                cursor.execute(
                    """
                    UPDATE memories_episodic
                    SET importance = ?
                    WHERE id = ?
                """,
                    [new_importance, memory["id"]],
                )
                total_adjusted += 1
                logger.debug(
                    f"降低记忆重要性: {memory['id']}, {memory['importance']} -> {new_importance}"
                )
                _write_evolution_log(
                    self.db,
                    memory_type="episodic",
                    memory_id=memory["id"],
                    operation="importance_adjust",
                    before_content=str(memory["importance"]),
                    after_content=str(new_importance),
                    reason="importance_reevaluation",
                )

        # 2. 重评估频繁访问的低重要性记忆
        cursor.execute(
            """
            SELECT id, importance, access_count, content
            FROM memories_episodic
            WHERE importance <= 4
            AND access_count >= 5
            AND created_at > ?
        """,
            [thirty_days_ago],
        )

        low_importance = cursor.fetchall()
        logger.info(f"低重要性频繁访问记忆: {len(low_importance)} 条")

        for memory in low_importance:
            new_importance = min(10, memory["importance"] + 1)  # 最高升到10
            if new_importance != memory["importance"]:
                cursor.execute(
                    """
                    UPDATE memories_episodic
                    SET importance = ?
                    WHERE id = ?
                """,
                    [new_importance, memory["id"]],
                )
                total_adjusted += 1
                logger.debug(
                    f"提高记忆重要性: {memory['id']}, {memory['importance']} -> {new_importance}"
                )
                _write_evolution_log(
                    self.db,
                    memory_type="episodic",
                    memory_id=memory["id"],
                    operation="importance_adjust",
                    before_content=str(memory["importance"]),
                    after_content=str(new_importance),
                    reason="importance_reevaluation",
                )

        conn.commit()
        logger.info(f"重要性重评估完成，调整了 {total_adjusted} 条记忆")

        # 记录进化日志
        record_evolution_log(
            self.db,
            evolution_type="importance_reevaluation",
            description=f"重要性重评估完成，调整了 {total_adjusted} 条记忆",
            status="success",
            trigger_condition=format_trigger_condition(
                demote_after_days=7, promote_after_days=30
            ),
            tokens_used=0,
            duration_ms=elapsed_ms(_started),
            metrics={"memories_adjusted": total_adjusted, "llm_calls": 0},
        )

        await self._emit_evolution_completed(
            items_processed=total_adjusted,
            duration_ms=int((time.monotonic() - start) * 1000),
        )
        return total_adjusted


class MemoryConsolidationTask(BaseEvolutionTask):
    """
    记忆整合任务（"做梦"）— 借鉴 Letta 的 sleep-time compute

    功能（定期运行，例如每周日凌晨）:
    1. 识别高频访问的情景记忆 → 提升为语义记忆
    2. 降低长期未访问记忆的重要性

    注意：重复/相似记忆的合并由 :class:`MemoryReflectionTask` 负责；
    本任务只做晋升与重要性衰减，不做去重。

    类似人脑在睡眠期间整合记忆的过程。
    """

    def __init__(
        self,
        db=None,
        memory_manager=None,
        config: dict = None,
        hooks: Optional[Any] = None,
    ):
        super().__init__(db, memory_manager, hooks=hooks)
        self.config = config or {}
        self.promotion_threshold = self.config.get("promotion_access_count", 5)
        self.decay_days = self.config.get("decay_days", 30)

    async def run_async(self):
        """执行记忆整合"""
        start = time.monotonic()
        logger.info("开始执行记忆整合任务（做梦）...")
        _started = time.monotonic()

        conn = self.db.get_connection()
        cursor = conn.cursor()
        total_consolidated = 0

        # 1. 提升高频访问的情景记忆为语义记忆
        cursor.execute(
            """
            SELECT id, content, summary, tags, importance, scope, project_key
            FROM memories_episodic
            WHERE is_valid = 1
            AND access_count >= ?
            AND memory_type != 'summary'
        """,
            [self.promotion_threshold],
        )

        promoted = 0
        for row in cursor.fetchall():
            memory = dict(row)
            # 检查语义记忆中是否已有相似内容
            existing = self.memory_manager.semantic.search(query=memory["content"][:50], limit=3)
            already_exists = any(
                e.get("content", "")[:50] == memory["content"][:50] for e in existing
            )
            if already_exists:
                continue

            try:
                semantic_id = self.memory_manager.semantic.save(
                    content=memory["content"],
                    summary=memory.get("summary"),
                    tags=_safe_json_loads(memory.get("tags", "[]")),
                    # P1 作用域轴：晋升保留归属，项目级记忆不会因晋升
                    # 变成全局可见（scope 为空的存量行由存储层兜底为 user）
                    scope=memory.get("scope"),
                    project_key=memory.get("project_key"),
                )
                # 晋升软删：写入 semantic 成功后，把源 episodic 行 is_valid 置 0，
                # 避免检索出现重复事实。semantic.save 与本 UPDATE 复用同一连接，
                # 紧随其后 commit 使两者一起持久化；任一步失败则回滚并跳过该条，
                # 不留半完成状态（源行保持有效，下轮去重检查可识别已写入的语义行）。
                cursor.execute(
                    """
                    UPDATE memories_episodic
                    SET is_valid = 0
                    WHERE id = ?
                """,
                    [memory["id"]],
                )
                conn.commit()
                promoted += 1
            except Exception as e:
                conn.rollback()
                logger.warning(f"记忆晋升失败，已回滚并跳过: {memory['id']}: {e}")
                continue

            # 晋升记录落记忆进化日志（best-effort，失败只 warning）
            _write_evolution_log(
                self.db,
                memory_type="episodic",
                memory_id=memory["id"],
                operation="promote",
                before_content=f"episodic:{memory['id']}",
                after_content=f"semantic:{semantic_id}",
                reason="memory_consolidation",
            )

        total_consolidated += promoted
        logger.info(f"提升高频记忆到语义记忆: {promoted} 条")

        # 2. 降低长期未访问记忆的重要性
        decay_cutoff = now_ms() - self.decay_days * 24 * 3600 * 1000
        cursor.execute(
            """
            UPDATE memories_episodic
            SET importance = MAX(1, importance - 1)
            WHERE is_valid = 1
            AND (accessed_at IS NULL OR accessed_at < ?)
            AND created_at < ?
            AND importance > 1
            AND COALESCE(tags, '') NOT LIKE '%environment%'
        """,
            [decay_cutoff, decay_cutoff],
        )
        decayed = cursor.rowcount
        total_consolidated += decayed
        logger.info(f"降低未访问记忆重要性: {decayed} 条")

        conn.commit()
        logger.info(f"记忆整合完成，共处理 {total_consolidated} 条记忆")

<<<<<<< HEAD
        # F5 — return an int (total items processed), matching the other
        # tasks, so the scheduler runner's ``int(result)`` conversion works.
        # main 侧调用方/测试还按 ``result["promoted"]`` 读取明细，故返回
        # ``ConsolidationResult``（int 子类 + 只读字典视图）同时满足两者。
        await self._emit_evolution_completed(
            items_processed=total_consolidated,
            duration_ms=int((time.monotonic() - start) * 1000),
        )
=======
>>>>>>> origin/main
        # 记录进化日志（纯规则路径，tokens_used=0）。此前本任务不写任务级
        # evolution_log，补跑器永远看不到"已完成"而反复补跑；补上后同时
        # 让晋升/衰减阈值随日志留存，便于调参后回溯。
        record_evolution_log(
            self.db,
            evolution_type="memory_consolidation",
            description=(
                f"记忆整合完成，晋升 {promoted} 条、衰减 {decayed} 条，"
                f"共处理 {total_consolidated} 条"
            ),
            status="success",
            trigger_condition=format_trigger_condition(
                promotion_threshold=self.promotion_threshold,
                decay_days=self.decay_days,
            ),
            tokens_used=0,
            duration_ms=elapsed_ms(_started),
            metrics={
                "promoted": promoted,
                "decayed": decayed,
                "total": total_consolidated,
                "llm_calls": 0,
            },
        )
<<<<<<< HEAD
        return ConsolidationResult(
            total_consolidated, promoted=promoted, decayed=decayed
        )


class ConsolidationResult(int):
    """MemoryConsolidationTask 的返回值：既是 int（items_processed 总数，
    与其他 evolution task / scheduler ``int(result)`` 约定一致），又支持
    ``result["promoted"]`` / ``result["decayed"]`` / ``result["total"]``
    明细读取（main 侧约定）。"""

    def __new__(cls, total: int, *, promoted: int = 0, decayed: int = 0):
        obj = super().__new__(cls, total)
        obj._stats = {"promoted": promoted, "decayed": decayed, "total": total}
        return obj

    def __getitem__(self, key: str) -> int:
        return self._stats[key]

    def get(self, key: str, default: Any = None) -> Any:
        return self._stats.get(key, default)

    def keys(self):
        return self._stats.keys()

    def items(self):
        return self._stats.items()

    def as_dict(self) -> Dict[str, int]:
        return dict(self._stats)
=======

        return {
            "promoted": promoted,
            "decayed": decayed,
            "total": total_consolidated,
        }
>>>>>>> origin/main


def _safe_json_loads(s: str) -> list:
    """安全地解析 JSON 字符串"""
    import json

    try:
        return json.loads(s) if s else []
    except (json.JSONDecodeError, TypeError):
        return []


class SkillConsolidationTask(BaseEvolutionTask):
    """技能巡检任务 (Round 5/7, 对标 hermes curator consolidation review)

    每周用 LLM 审阅 active 技能清单，产出 merge/archive/revise 建议，
    追加进技能审计台账（consolidation_note，append-only，不动文件）。
    人工审阅建议后走既有 archive / draft-approve 流程收口。
    LLM/provider 不可用时静默跳过（no-op，不影响调度）。
    """

    def __init__(self, db=None, config: dict = None, hooks: Optional[Any] = None):
        super().__init__(db=db, hooks=hooks)
        self.config = config or {}

    async def run_async(self):
        start = time.monotonic()
        logger.info("开始执行技能巡检任务...")
        _started = time.monotonic()
        try:
            from backend.skills.consolidator import (
                collect_active_skills,
                get_consolidation_service,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("巡检模块导入失败，跳过: %s", exc)
<<<<<<< HEAD
            await self._emit_evolution_completed(
                items_processed=0,
                duration_ms=int((time.monotonic() - start) * 1000),
            )
=======
>>>>>>> origin/main
            record_evolution_log(
                self.db,
                evolution_type="skill_consolidation",
                description=f"失败: 巡检模块导入失败 ({exc})",
                status=STATUS_FAILED,
                error_message=str(exc),
                trigger_condition=format_trigger_condition(reason="import_failed"),
                tokens_used=0,
                duration_ms=elapsed_ms(_started),
                metrics={"llm_calls": 0},
            )
            return 0

        service = get_consolidation_service()
        if service is None:
            logger.info("LLM provider 未装配，技能巡检跳过")
            record_evolution_log(
                self.db,
                evolution_type="skill_consolidation",
                description="跳过: LLM provider 未装配",
                status=STATUS_SKIPPED_NO_LLM,
                trigger_condition=format_trigger_condition(llm_available=False),
                tokens_used=0,
                duration_ms=elapsed_ms(_started),
                metrics={"llm_available": False, "llm_calls": 0},
<<<<<<< HEAD
            )
            await self._emit_evolution_completed(
                items_processed=0,
                duration_ms=int((time.monotonic() - start) * 1000),
=======
>>>>>>> origin/main
            )
            return 0

        skills = collect_active_skills()
        if not skills:
            logger.info("无 active 技能，巡检跳过")
<<<<<<< HEAD
            await self._emit_evolution_completed(
                items_processed=0,
                duration_ms=int((time.monotonic() - start) * 1000),
            )
=======
>>>>>>> origin/main
            record_evolution_log(
                self.db,
                evolution_type="skill_consolidation",
                description="跳过: 无 active 技能",
                status=STATUS_SKIPPED,
                trigger_condition=format_trigger_condition(active_skills=0),
                tokens_used=0,
                duration_ms=elapsed_ms(_started),
                metrics={"skills_scanned": 0, "llm_calls": 0},
            )
            return 0

        pinned = self._pinned_names()

        # M1 相似度预筛接入
        from backend.skills.similarity import get_similarity_service

        similarity_service = get_similarity_service()
        suggestions = await service.scan(
            skills, pinned_names=sorted(pinned), similarity_service=similarity_service
        )

        from backend.skills.audit import SkillAuditLog

        audit_log = SkillAuditLog(db=self.db)
        recorded = 0
        for suggestion in suggestions:
            ok = audit_log.record(
                "+".join(suggestion.get("skill_names", [])),
                "consolidation_note",
                actor="system",
                after_content=json.dumps(suggestion, ensure_ascii=False),
                source="consolidation_cron",
            )
            if ok:
                recorded += 1

        # Round 9: merge/revise 建议自动生成草稿（pending，走既有审批面）
        drafts_created = 0
        try:
            from backend.skills.consolidator import collect_skill_docs

            skill_docs = collect_skill_docs(
                sorted({n for s in suggestions for n in s.get("skill_names", [])})
            )
            from backend.skills.draft_store import get_skill_draft_store as _gds

            drafts_created = await service.generate_drafts(
                suggestions, skill_docs, _gds(), source="consolidation_cron"
            )
        except Exception as exc:  # noqa: BLE001 — 草稿生成失败不影响台账记录
            logger.warning("巡检草稿生成失败: %s", exc)

        record_evolution_log(
            self.db,
            evolution_type="skill_consolidation",
            description=f"技能巡检完成: {len(skills)} 个技能, {recorded} 条建议",
            status="success",
            trigger_condition=format_trigger_condition(active_skills=len(skills)),
            # LLM 调用封装在 consolidator service 内，usage 无法回传 ——
            # 不臆造 token 数（写 None），用标记说明"有调用但用量不可得"。
            tokens_used=None,
            duration_ms=elapsed_ms(_started),
            metrics={
                "skills_scanned": len(skills),
                "suggestions_recorded": recorded,
                "drafts_created": drafts_created,
                "token_usage_unavailable": True,
            },
        )
        logger.info(f"技能巡检完成: {recorded} 条建议, {drafts_created} 个草稿")
        await self._emit_evolution_completed(
            items_processed=recorded + drafts_created,
            duration_ms=int((time.monotonic() - start) * 1000),
        )
        return recorded + drafts_created

    def _pinned_names(self):
        try:
            from backend.skills.lifecycle import get_lifecycle_store

            return get_lifecycle_store().get_pinned_names()
        except Exception:  # noqa: BLE001
            return set()


class MemoryReflectionTask(BaseEvolutionTask):
    """P4 每周反思（对标 Generative Agents reflection + Mem0 consolidation）。

    写入口的 P3 冲突消解只看"这一次写入"；时间一长仍会积累跨时间的
    近重复与相互矛盾的事实。反思任务每周把近窗口新增记忆按**归属**
    (scope + project_key) 分组整理：

    - 启发式路（恒执行，确定性）：组内近重复聚类（相似度 ≥0.97），
      保留最新一条，其余 ``invalidate()``；
    - LLM 路（best-effort）：编号事实交给模型，输出 MERGE（多条同主题
      精炼成一条）、KEEP（显式保留的独特记忆，优先于其余两种操作）与
      INVALIDATE（被新事实否定 = DELETE 型冲突）操作。
      模型不可用 / 输出不可解析 / 越界 id 一律忽略，绝不抛异常。
    - 主题簇巩固（Task 3.2）：同归属、同分类的记忆按相似度聚成主题簇，
      ≥3 条的簇由 LLM 归纳出一条主题摘要（importance=7），作为额外的
      "主题入口"写入情景层。原始记忆保持有效 —— 摘要可能丢细节，
      用它取代原始事实风险过高。

    绝不跨组整理（与 P3 冲突候选的归属对齐语义一致）；每个操作写
    ``memories_evolution_log`` 审计，任务级写 ``evolution_log``
    （``SELECT MAX(created_at) WHERE evolution_type='memory_reflection'``
    即"上次反思时间"，无需新表）。
    """

    LLM_PURPOSE = "记忆反思"

    DEFAULT_WINDOW_DAYS = 7
    DEFAULT_SAMPLE_LIMIT = 120
    #: 每轮 backlog 每表扫描条数（存量 300 条约 2-3 轮覆盖）
    DEFAULT_BACKLOG_BATCH_LIMIT = 80
    #: 与 conflict.NOOP_THRESHOLD 同值：字面近重复判定
    DEDUPE_SIMILARITY = 0.97
    #: 语义嵌入器可用时的近重复阈值 —— 字面 0.97 太严，
    #: 同义改写（"喜欢简洁" vs "偏好简短"）语义余弦通常 0.92+。
    SEMANTIC_DEDUPE_SIMILARITY = 0.92
<<<<<<< HEAD
    #: 单组送 LLM 的条数上限（控提示词体积）。80 条仍远低于上下文预算：
    #: 每条截断 300 字 ≈ 24k 字符，而分组本身已按归属（scope+project）切小。
    LLM_GROUP_LIMIT = 80
    #: 单条内容截断长度 —— 160 字会截掉长句后半段，模型据此判重/合并时
    #: 看不到关键限定语（"……不使用 ruff……"），合并产物容易丢约束。
    LLM_CONTENT_TRUNC = 300
=======
    #: 单组送 LLM 的条数上限（控提示词体积）
    LLM_GROUP_LIMIT = 40
    LLM_CONTENT_TRUNC = 160
>>>>>>> origin/main
    #: 单轮反思最多处理的候选条数 —— 防止高活跃用户一轮写入 200+ 条记忆
    #: 后反思任务跑超 LLM 预算。按优先级（access_count + created_at）截断，
    #: 超出部分留到下一轮（backlog 游标机制保证最终覆盖）。
    MAX_PER_RUN = 50
<<<<<<< HEAD
    #: 主题簇聚类阈值（语义嵌入器可用时用余弦，否则退化为字面相似度）
    CLUSTER_SIMILARITY = 0.75
    #: 少于 3 条不生成主题摘要 —— 2 条同主题更接近重复，交给去重/MERGE
    MIN_CLUSTER_SIZE = 3
=======
>>>>>>> origin/main

    def __init__(
        self, db=None, memory_manager=None, llm_client=None, config: dict = None
    ):
        super().__init__(db=db, memory_manager=memory_manager)
        self.llm = llm_client
        self.config = config or {}

    # ---- 数据收集 ----------------------------------------------------------

    def _collect_recent(self) -> List[dict]:
        """取反思窗口内的活跃记忆（两表, 带归属与层级标记）。"""
        try:
            window_days = int(self.config.get("window_days", self.DEFAULT_WINDOW_DAYS))
        except (TypeError, ValueError):
            window_days = self.DEFAULT_WINDOW_DAYS
        try:
            sample_limit = int(self.config.get("sample_limit", self.DEFAULT_SAMPLE_LIMIT))
        except (TypeError, ValueError):
            sample_limit = self.DEFAULT_SAMPLE_LIMIT
        cutoff_ms = now_ms() - window_days * 86_400_000

        conn = self.db.get_connection()
        rows: List[dict] = []
<<<<<<< HEAD
        # semantic 表没有 memory_category / access_count 列 —— 用 NULL/0 对齐结果形状，
        # 主题簇巩固只处理情景层（有分类轴的记忆）。
        for layer, table, extra, category_expr, access_expr in (
            ("episodic", "memories_episodic", "AND is_valid = 1", "memory_category", "access_count"),
            ("semantic", "memories_semantic", "", "NULL", "0"),
=======
        # semantic 表没有 access_count 列 —— 用 0 对齐结果形状，
        # 记忆反思的优先级排序只对情景层有效。
        for layer, table, extra, access_expr in (
            ("episodic", "memories_episodic", "AND is_valid = 1", "access_count"),
            ("semantic", "memories_semantic", "", "0"),
>>>>>>> origin/main
        ):
            try:
                cursor = conn.execute(
                    f"SELECT id, content, created_at, scope, project_key, agent_id, "
<<<<<<< HEAD
                    f"{category_expr} AS memory_category, "
=======
>>>>>>> origin/main
                    f"{access_expr} AS access_count "
                    f"FROM {table} "
                    f"WHERE invalid_at IS NULL AND created_at >= ? {extra} "
                    f"ORDER BY created_at DESC LIMIT ?",
                    (cutoff_ms, sample_limit),
                )
            except Exception as exc:  # noqa: BLE001 — 表异常时按无候选处理
                logger.warning(f"反思候选读取失败({layer}): {exc}")
                continue
            for row in cursor.fetchall():
                d = dict(row)
                d["memory_layer"] = layer
                rows.append(d)
        return rows

    def _backlog_start_cursor(self) -> int:
        """backlog 首次扫描的起点：recent 窗口之外。"""
        try:
            window_days = int(self.config.get("window_days", self.DEFAULT_WINDOW_DAYS))
        except (TypeError, ValueError):
            window_days = self.DEFAULT_WINDOW_DAYS
        return now_ms() - window_days * 86_400_000

    def _load_backlog_cursor(self):
        """从上一轮反思日志的 metrics 读取 backlog 游标（毫秒）。

        没有游标（首次运行/旧日志）时返回 None，由调用方用
        :meth:`_backlog_start_cursor` 初始化。
        """
        try:
            row = self.db.get_connection().execute(
                """
                SELECT metrics_json FROM evolution_log
                WHERE evolution_type = 'memory_reflection'
                  AND status = 'success'
                  AND metrics_json IS NOT NULL
                ORDER BY created_at DESC, rowid DESC
                LIMIT 1
                """
            ).fetchone()
        except Exception as exc:  # noqa: BLE001 — 读日志失败按首次处理
            logger.warning(f"反思 backlog 游标读取失败: {exc}")
            return None
        if row is None:
            return None
        try:
            data = json.loads(row["metrics_json"])
        except (TypeError, ValueError):
            return None
        if not isinstance(data, dict):
            return None
        value = data.get("reflection_backlog_cursor_ms")
        if value is not None:
            try:
                cursor_ms = int(value)
            except (TypeError, ValueError):
                pass
            else:
                raw_id = data.get("reflection_backlog_cursor_id")
                cursor_id = str(raw_id) if raw_id else None
                return (cursor_ms, cursor_id)
        return None

    def _collect_backlog(
        self, cursor_ms: int, cursor_id: Optional[str] = None
    ) -> List[dict]:
        """按游标向前扫描旧记忆（每表 ``backlog_batch_limit`` 条）。

        活跃行才参与；已失效/被取代的记忆不再进反思候选。
        """
        try:
            batch_limit = int(
                self.config.get(
                    "backlog_batch_limit", self.DEFAULT_BACKLOG_BATCH_LIMIT
                )
            )
        except (TypeError, ValueError):
            batch_limit = self.DEFAULT_BACKLOG_BATCH_LIMIT
        conn = self.db.get_connection()
        rows: List[dict] = []
        for layer, table, extra, category_expr, access_expr in (
            ("episodic", "memories_episodic", "AND is_valid = 1", "memory_category", "access_count"),
            ("semantic", "memories_semantic", "", "NULL", "0"),
        ):
            try:
                if cursor_id:
                    where_cursor = (
                        "invalid_at IS NULL AND (created_at < ? OR "
                        "(created_at = ? AND id < ?))"
                    )
                    params = (cursor_ms, cursor_ms, cursor_id, batch_limit)
                else:
                    where_cursor = "invalid_at IS NULL AND created_at < ?"
                    params = (cursor_ms, batch_limit)
                cursor = conn.execute(
                    f"SELECT id, content, created_at, scope, project_key, agent_id, "
                    f"{category_expr} AS memory_category, "
                    f"{access_expr} AS access_count "
                    f"FROM {table} "
                    f"WHERE {where_cursor} {extra} "
                    f"ORDER BY created_at DESC, id DESC LIMIT ?",
                    params,
                )
            except Exception as exc:  # noqa: BLE001 — 表异常时按无候选处理
                logger.warning(f"反思 backlog 读取失败({layer}): {exc}")
                continue
            for row in cursor.fetchall():
                d = dict(row)
                d["memory_layer"] = layer
                rows.append(d)
        return rows

    def _collect_candidates(self):
        """收集本轮反思候选：recent + backlog，返回 (rows, scan_stats, next_cursor)。

        ``scan_mode`` 支持 ``recent`` / ``backlog`` / ``both``（默认）。
        backlog 游标存在 ``evolution_log.metrics_json``，每轮向前推进，
        扫到最早后回绕到 recent 窗口边界。
        """
        mode = str(self.config.get("scan_mode", "both")).lower()
        if mode not in ("recent", "backlog", "both"):
            mode = "both"

        recent: List[dict] = []
        backlog: List[dict] = []
        if mode in ("recent", "both"):
            recent = self._collect_recent()
        cursor = self._load_backlog_cursor()
        if mode in ("backlog", "both"):
            if cursor is None:
                cursor = (self._backlog_start_cursor(), None)
            backlog = self._collect_backlog(cursor[0], cursor[1])
        return self._select_candidates(recent, backlog, cursor, mode)

    def _select_candidates(
        self,
        recent: List[dict],
        backlog: List[dict],
        cursor,
        mode: str,
    ):
        """按预算选择本轮候选，并返回不跳过未处理 backlog 的下一游标。"""
        if isinstance(cursor, tuple):
            cursor_state = cursor
        elif cursor is None:
            cursor_state = None
        else:
            cursor_state = (int(cursor), None)

        def _unique(rows: List[dict]) -> List[dict]:
            seen = set()
            out: List[dict] = []
            for row in rows:
                key = (row.get("memory_layer"), row.get("id"))
                if key in seen:
                    continue
                seen.add(key)
                out.append(row)
            return out

        recent_rows = _unique(recent)
        backlog_rows = _unique(backlog)
        # 新近候选按重要度/访问优先；backlog 必须按时间连续前缀消费，
        # 否则任意优先级选择后推进游标会跳过未处理的旧行。
        recent_rows.sort(
            key=lambda r: (
                int(r.get("access_count") or 0),
                int(r.get("created_at") or 0),
            ),
            reverse=True,
        )
        backlog_rows.sort(
            key=lambda r: (int(r.get("created_at") or 0), str(r.get("id") or "")),
            reverse=True,
        )

        budget = self.MAX_PER_RUN
        if recent_rows and backlog_rows:
            # 给 backlog 预留至少一半预算，避免高活跃时旧记忆永久饿死。
            backlog_quota = min(len(backlog_rows), max(1, budget // 2))
            recent_quota = max(0, budget - backlog_quota)
            selected_recent = recent_rows[:recent_quota]
            selected_backlog = backlog_rows[:backlog_quota]
        elif backlog_rows:
            selected_recent = []
            selected_backlog = backlog_rows[:budget]
        else:
            selected_recent = recent_rows[:budget]
            selected_backlog = []

        selected = selected_recent + selected_backlog
        scanned = len(recent_rows) + len(backlog_rows)
        stats: Dict[str, int] = {
            "recent_scanned": len(recent_rows),
            "backlog_scanned": len(backlog_rows),
            "recent_processed": len(selected_recent),
            "backlog_processed": len(selected_backlog),
        }
        if scanned > len(selected):
            stats["truncated"] = scanned - len(selected)

        if mode in ("backlog", "both"):
            if selected_backlog:
                oldest = selected_backlog[-1]
                next_cursor = (
                    int(oldest.get("created_at") or 0),
                    oldest.get("id"),
                )
            elif backlog_rows:
                # 扫描到但未处理：保持游标不动，下一轮仍从同一批开始。
                next_cursor = cursor_state
            else:
                next_cursor = (self._backlog_start_cursor(), None)
        else:
            next_cursor = cursor_state
        return selected, stats, next_cursor

    @staticmethod
    def _group_by_attribution(rows: List[dict]) -> Dict[tuple, List[dict]]:
        """按归属分组：scope + project_key 完全一致才可能互相整理。"""
        groups: Dict[tuple, List[dict]] = {}
        for r in rows:
            key = (r.get("scope") or "user", r.get("project_key"))
            groups.setdefault(key, []).append(r)
        return groups

    # ---- 启发式：组内近重复去重 ---------------------------------------------

<<<<<<< HEAD
=======
    def _resolve_semantic_embedder(self):
        """解析语义嵌入器：manager 注入优先，其次工厂；不可用返回 None。"""
        if self.memory_manager is None:
            return None
        candidates = []
        source = getattr(self.memory_manager, "embedder", None)
        if source is not None:
            candidates.append(source)
        try:
            from backend.memory.embedder_factory import get_shared_embedder

            candidates.append(get_shared_embedder)
        except Exception as exc:  # noqa: BLE001 — 工厂不可用按无语义处理
            logger.debug(f"语义嵌入器工厂不可用，去重退化为字面: {exc}")
        for candidate in candidates:
            try:
                embedder = candidate if hasattr(candidate, "encode") else candidate()
            except Exception:  # noqa: BLE001 — 实例化失败按不可用处理
                continue
            if embedder is not None and getattr(embedder, "is_semantic", False):
                return embedder
        return None

>>>>>>> origin/main
    def _dedupe_similarity_fn(self, rows: List[dict]):
        """返回 ``(相似度函数, 阈值)``：语义可用 0.92，否则字面 0.97。

        语义嵌入器存在但编码失败时，阈值随函数一起退回字面 0.97 ——
        避免用 0.92 的字面相似度误合并不同事实。
        """
        from backend.memory.conflict import _cosine_similarity, _similarity

        embedder = self._resolve_semantic_embedder()
        if embedder is not None and rows:
            try:
                vectors = embedder.encode_batch(
                    [r.get("content") or "" for r in rows]
                )
            except Exception as exc:  # noqa: BLE001 — 编码失败退回字面
                logger.debug(f"反思去重语义编码失败，退化为字面相似度: {exc}")
                vectors = None
            if vectors and len(vectors) == len(rows):
                by_id = {r["id"]: v for r, v in zip(rows, vectors)}
                return (
                    lambda a, b: _cosine_similarity(by_id[a["id"]], by_id[b["id"]]),
                    self.SEMANTIC_DEDUPE_SIMILARITY,
                )
        return (
            lambda a, b: _similarity(a.get("content") or "", b.get("content") or ""),
            self.DEDUPE_SIMILARITY,
        )

    def _heuristic_dedupe(self, groups: Dict[tuple, List[dict]]) -> List[str]:
        invalidated_ids: List[str] = []
        for rows in groups.values():
            if len(rows) < 2:
                continue
            # created_at 降序：第一条为"最新代表"，与其近重复的旧行失效
            ordered = sorted(rows, key=lambda r: r.get("created_at") or 0, reverse=True)
            sim_fn, threshold = self._dedupe_similarity_fn(ordered)
            reps: List[dict] = []
            for row in ordered:
                dup_of = next(
                    (rep for rep in reps if sim_fn(row, rep) >= threshold),
                    None,
                )
                if dup_of is not None:
                    if self._invalidate(row, f"duplicate of {dup_of['id']} (reflect dedupe)"):
                        invalidated_ids.append(row["id"])
                else:
                    reps.append(row)
        return invalidated_ids

    # ---- 主题簇巩固：同分类聚类 → 主题摘要 ----------------------------------

<<<<<<< HEAD
    def _resolve_semantic_embedder(self):
        """取语义嵌入器（manager 自带优先，其次进程共享单例）；没有返回 None。"""
        if self.memory_manager is None:
            return None
        candidates = []
        source = getattr(self.memory_manager, "embedder", None)
        if source is not None:
            candidates.append(source)
        try:
            from backend.memory.embedder_factory import get_shared_embedder

            candidates.append(get_shared_embedder())
        except Exception as exc:  # noqa: BLE001 — 共享嵌入器不可用按无语义处理
            logger.debug(f"共享嵌入器解析失败，主题簇退化字面相似度: {exc}")
        for candidate in candidates:
            try:
                embedder = candidate if hasattr(candidate, "encode") else candidate()
            except Exception:  # noqa: BLE001 — 工厂异常按不可用处理
                continue
            if embedder is not None and getattr(embedder, "is_semantic", False):
                return embedder
        return None

    def _similarity_fn(self, rows: List[dict]):
        """返回 ``(a_row, b_row) -> 相似度``；语义余弦优先，失败退化字面。"""
        from backend.memory.conflict import _cosine_similarity, _similarity

        embedder = self._resolve_semantic_embedder()
        if embedder is not None and rows:
            try:
                vectors = embedder.encode_batch(
                    [r.get("content") or "" for r in rows]
                )
            except Exception as exc:  # noqa: BLE001 — 编码失败退化字面
                logger.debug(f"主题簇语义编码失败，退化为字面相似度: {exc}")
                vectors = None
            if vectors and len(vectors) == len(rows):
                by_id = {r["id"]: v for r, v in zip(rows, vectors)}
                return lambda a, b: _cosine_similarity(by_id[a["id"]], by_id[b["id"]])
        return lambda a, b: _similarity(a.get("content") or "", b.get("content") or "")

    @staticmethod
    def _cluster_by_similarity(
        rows: List[dict], threshold: float, sim_fn
    ) -> List[List[dict]]:
        """贪心前导聚类：与簇代表（最新一条）相似度 ≥ threshold 即入簇。

        单链接而非全连接：主题簇允许"链式"相关，只要都与代表足够像。
        调用方保证 rows 按 created_at 降序，结果确定可复现。
        """
        clusters: List[List[dict]] = []
        for row in rows:
            for cluster in clusters:
                if sim_fn(row, cluster[0]) >= threshold:
                    cluster.append(row)
                    break
            else:
                clusters.append([row])
        return clusters

    async def _generate_topic_summary(
        self, cluster: List[dict], category: str
    ) -> Optional[str]:
        """用 LLM 把一个主题簇归纳成一条可独立理解的摘要。"""
=======
    async def _run_llm_ops(
        self, groups: Dict[tuple, List[dict]], tracker=None
    ) -> Dict[str, int]:
        stats = {"merged": 0, "invalidated": 0}
>>>>>>> origin/main
        llm = self._resolve_llm()
        if llm is None:
            return None
        lines = [
            f"- {(r.get('content') or '')[: self.LLM_CONTENT_TRUNC]}"
            for r in cluster[: self.LLM_GROUP_LIMIT]
        ]
        prompt = (
            f"下面是同一主题（分类: {category}）的 {len(lines)} 条记忆。请归纳成一条"
            "完整、可独立理解的主题摘要，不超过 200 字。必须保留关键限定语"
            "（版本、范围、例外、否定表述），不要编造未出现的信息。"
            "只输出摘要正文，不要编号、不要解释。\n\n" + "\n".join(lines)
        )
        summary = (await self._chat(llm, prompt)).strip()
        return summary[:400] if summary else None

    def _summary_exists(self, category: str, summary: str) -> bool:
        """同分类已有近重复摘要则跳过（每周运行会反复看到同一簇）。"""
        from backend.memory.conflict import _similarity

        try:
            rows = self.memory_manager.episodic.find_by_category(
                f"{category}_summary", limit=50
            )
        except Exception as exc:  # noqa: BLE001 — 查不到按"不存在"处理
            logger.debug(f"主题摘要查重失败: {exc}")
            return False
        return any(
            _similarity(summary, r.get("content") or "") >= 0.90 for r in rows
        )

    def create_summary_memory(
        self,
        content: str,
        category: str,
        source_memory_ids: List[str],
        importance: int = 7,
        attribution: tuple = ("user", None),
    ) -> Optional[str]:
        """写一条主题摘要记忆；原始记忆保持有效（摘要是补充入口，不是取代）。

        来源 id 记入记忆级审计日志：schema 没有来源列，
        ``memories_evolution_log.before_content`` 是既有的可审计通道。
        """
        if self.memory_manager is None or not content:
            return None
        if self._summary_exists(category, content):
            return None
        scope, project_key = attribution
        try:
            memory_id = self.memory_manager.episodic.save(
                content=content,
                summary=content,
                importance=importance,
                memory_type="summary",
                memory_category=f"{category}_summary",
                scope=scope,
                project_key=project_key,
            )
        except Exception as exc:  # noqa: BLE001 — 摘要写入失败不拖垮任务
            logger.warning(f"主题摘要落库失败: {exc}")
            return None
        _write_evolution_log(
            self.db,
            memory_type="episodic",
            memory_id=memory_id,
            operation="consolidate_summary",
            before_content="+".join(source_memory_ids)[:512],
            after_content=content,
            reason=f"memory_reflection:consolidation:{category}",
        )
        return memory_id

    async def _consolidate_related_memories(
        self, groups: Dict[tuple, List[dict]], skip_ids: Optional[set] = None
    ) -> int:
        """同归属、同分类 → 相似度聚类 → 为 ≥MIN_CLUSTER_SIZE 的簇生成主题摘要。

        原始记忆保持有效：主题摘要可能丢细节，用它取代原始事实风险过高；
        摘要的价值是给检索多一个"主题入口"。
        """
        skip_ids = skip_ids or set()
        created = 0
        for (scope, project_key), rows in groups.items():
            by_category: Dict[str, List[dict]] = {}
            for row in rows:
                if row["id"] in skip_ids:
                    continue
                category = (row.get("memory_category") or "").strip()
                # 摘要行不再参与巩固（否则会出现 *_summary_summary 套娃）
                if not category or category.endswith("_summary"):
                    continue
                by_category.setdefault(category, []).append(row)
            for category, members in by_category.items():
                if len(members) < self.MIN_CLUSTER_SIZE:
                    continue
                ordered = sorted(
                    members, key=lambda r: r.get("created_at") or 0, reverse=True
                )
                sim_fn = self._similarity_fn(ordered)
                for cluster in self._cluster_by_similarity(
                    ordered, self.CLUSTER_SIMILARITY, sim_fn
                ):
                    if len(cluster) < self.MIN_CLUSTER_SIZE:
                        continue
                    summary = await self._generate_topic_summary(cluster, category)
                    if not summary:
                        continue
                    if self.create_summary_memory(
                        content=summary,
                        category=category,
                        source_memory_ids=[m["id"] for m in cluster],
                        attribution=(scope, project_key),
                    ):
                        created += 1
        return created

    # ---- LLM 路：MERGE / KEEP / INVALIDATE ----------------------------------

    async def _run_llm_ops(
        self, groups: Dict[tuple, List[dict]], tracker=None
    ) -> Tuple[Dict[str, int], set]:
        """跑 LLM 整理。返回 (计数, 被失效的行 id)。

        被失效的 id 要交给主题簇巩固 —— 已被合并/判过时的行不该再进摘要，
        否则摘要把一条已经被取代的旧事实又写一遍。
        """
        stats = {"merged": 0, "invalidated": 0, "kept": 0}
        touched: set = set()
        llm = self._resolve_llm()
        if llm is None:
            return stats, touched
        # 只有 ≥2 条的分组才会真正送模型；进度分母按此计，避免展示空转。
        eligible = sum(1 for rows in groups.values() if len(rows) >= 2)
        done = 0
        if eligible:
            self._report_progress("llm", "LLM 合并", llm_done=0, llm_total=eligible)
        for (scope, project_key), rows in groups.items():
            if len(rows) < 2:
                continue
            self._check_cancelled()
            ordered = sorted(rows, key=lambda r: r.get("created_at") or 0, reverse=True)
            sample = ordered[: self.LLM_GROUP_LIMIT]
            lines = [
                f"{i}. [{r['memory_layer']}] {(r.get('content') or '')[: self.LLM_CONTENT_TRUNC]}"
                for i, r in enumerate(sample, 1)
            ]
            prompt = (
                "你是记忆整理专家。下面是同一归属下的近期记忆（编号列出，每条带存储层级）。"
                "你的目标是减少重复、剔除过时事实，同时保留独特且重要的信息。请输出一个 "
                "JSON 数组，每项是一个操作，只允许三种操作：\n"
                '1. {"op": "MERGE", "ids": [<同一主题的多条编号，2 条以上>], '
                '"content": "<合并精炼后的一条事实，不超过 120 字>"}\n'
                '2. {"op": "KEEP", "id": <编号>, "reason": "<为什么独特且应当保留>"}\n'
                '3. {"op": "INVALIDATE", "id": <编号>, "reason": "<为什么被更晚的记忆否定或已过时>"}\n'
                "规则：只在列表内部操作，编号必须真实存在；MERGE 只合并语义重复或同一主题"
                "的不同侧面，主题不同不要强行合并；KEEP 用于明确标记不参与合并的独特记忆"
                "（与 MERGE/INVALIDATE 冲突时以 KEEP 为准）；没有值得整理的就输出 []。"
                "只输出 JSON，无其他文字。\n\n" + "\n".join(lines)
            )
            content = await self._chat(llm, prompt, tracker)
<<<<<<< HEAD
            ops = self._parse_ops(content)
            kept_ids = self._kept_ids(ops, sample)
            for op_obj in ops:
                self._apply_llm_op(
                    op_obj, sample, (scope, project_key), stats, kept_ids, touched
                )
=======
            for op_obj in self._parse_ops(content):
                self._apply_llm_op(op_obj, sample, (scope, project_key), stats)
>>>>>>> origin/main
            done += 1
            self._report_progress(
                "llm",
                "LLM 合并",
                llm_done=done,
                llm_total=eligible,
                merged=stats["merged"],
                invalidated=stats["invalidated"],
            )
        return stats, touched

    @staticmethod
    def _indexed_row(raw_idx, sample: List[dict]) -> Optional[dict]:
        """1-based 序号 → sample 行；非法或越界返回 None（模型不可信）。"""
        try:
            idx = int(raw_idx) - 1
        except (TypeError, ValueError):
            return None
        return sample[idx] if 0 <= idx < len(sample) else None

    @classmethod
    def _kept_ids(cls, ops: List[dict], sample: List[dict]) -> set:
        """KEEP 显式保护的行 id。

        模型偶尔自相矛盾（同一编号既 MERGE 又 KEEP）。丢失记忆不可逆，
        因此 KEEP 优先：被保护的行不参与失效。空 KEEP 无副作用。
        """
        kept = set()
        for op_obj in ops:
            if str(op_obj.get("op", "")).upper() != "KEEP":
                continue
            row = cls._indexed_row(op_obj.get("id"), sample)
            if row is not None:
                kept.add(row["id"])
        return kept

    def _apply_llm_op(
        self,
        op_obj: dict,
        sample: List[dict],
        attribution: tuple,
        stats: Dict[str, int],
        kept_ids: Optional[set] = None,
        touched: Optional[set] = None,
    ) -> None:
        """应用一条 LLM 操作；编号用 1-based 序号（模型不擅长复述 UUID）。

        ``touched`` 收集被失效的行 id，供主题簇巩固跳过它们。
        """
        kept_ids = kept_ids or set()
        touched = touched if touched is not None else set()
        op = str(op_obj.get("op", "")).upper()
        if op == "MERGE":
            members = []
            seen_ids = set()
            for raw_idx in op_obj.get("ids") or []:
                row = self._indexed_row(raw_idx, sample)
                if row is None or row["id"] in seen_ids or row["id"] in kept_ids:
                    continue
                seen_ids.add(row["id"])
                members.append(row)
            merged = str(op_obj.get("content") or "").strip()[:300]
            if len(members) < 2 or not merged:
                return
            if not all(self._invalidate(m, f"merged by reflection: {merged[:80]}") for m in members):
                # 部分失效失败也继续写合并产物（丢失的行仍在, 只是未退出检索）
                logger.warning("反思 MERGE: 部分成员失效失败")
            self._write_merged_fact(merged, members, attribution)
            stats["merged"] += 1
            touched.update(m["id"] for m in members)
        elif op == "INVALIDATE":
            row = self._indexed_row(op_obj.get("id"), sample)
            if row is None or row["id"] in kept_ids:
                return
            reason = str(op_obj.get("reason") or "negated by newer fact")[:200]
            if self._invalidate(row, f"reflect invalidate: {reason}"):
                stats["invalidated"] += 1
                touched.add(row["id"])
        elif op == "KEEP":
            stats["kept"] += 1

    def _write_merged_fact(
        self, merged: str, members: List[dict], attribution: tuple
    ) -> None:
        """合并产物写回最新成员所在层，携带 supersedes 链与归属。"""
        scope, project_key = attribution
        newest = max(members, key=lambda r: r.get("created_at") or 0)
        try:
            if newest["memory_layer"] == "semantic":
                self.memory_manager.semantic.save(
                    content=merged,
                    summary=None,
                    tags=["reflection"],
                    scope=scope,
                    project_key=project_key,
                    supersedes_id=newest["id"],
                )
            else:
                self.memory_manager.episodic.save(
                    content=merged,
                    importance=6,
                    memory_type="reflection",
                    scope=scope,
                    project_key=project_key,
                    supersedes_id=newest["id"],
                )
            _write_evolution_log(
                self.db,
                memory_type=newest["memory_layer"],
                memory_id="+".join(m["id"] for m in members)[:512],
                operation="reflect_merge",
                before_content=" | ".join((m.get("content") or "")[:80] for m in members),
                after_content=merged,
                reason="memory_reflection",
            )
        except Exception as exc:  # noqa: BLE001 — 单条合并失败不拖垮任务
            logger.warning(f"反思 MERGE 落库失败: {exc}")

    def _invalidate(self, row: dict, reason: str) -> bool:
        """按层失效一条记忆 + 记忆级审计日志。"""
        try:
            store = (
                self.memory_manager.episodic
                if row["memory_layer"] == "episodic"
                else self.memory_manager.semantic
            )
            ok = store.invalidate(row["id"])
            if ok:
                _write_evolution_log(
                    self.db,
                    memory_type=row["memory_layer"],
                    memory_id=row["id"],
                    operation="reflect_invalidate",
                    before_content=(row.get("content") or "")[:200],
                    reason=f"memory_reflection: {reason}"[:300],
                )
            return bool(ok)
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"反思失效失败({row.get('id')}): {exc}")
            return False

    # ---- LLM 客户端 / 调用（与 PreferenceLearningTask 同模式） ----------------

    async def _chat(self, llm, prompt: str, tracker=None) -> str:
        try:
            # 生产 LLMClient.chat 返回 LLMResponse dataclass（.content），
            # 测试替身可能是 dict / str / 只有 complete() 的对象 —— 统一由
            # 基类 _complete_text 解析，避免对 dataclass 调 .get() 每轮失败。
            return await self._complete_text(llm, prompt, tracker) or ""
        except Exception as exc:  # noqa: BLE001 — LLM 故障降级
            logger.warning(f"记忆反思 LLM 调用失败，本轮跳过模型整理: {exc}")
            return ""

    @staticmethod
    def _parse_ops(raw: str) -> List[dict]:
        """宽容解析 LLM 输出的操作数组（容忍围栏与多余文字）。"""
        if not raw:
            return []
        text = raw.strip()
        if text.startswith("```"):
            text = text.strip("`")
            if text.lower().startswith("json"):
                text = text[4:]
        start, end = text.find("["), text.rfind("]")
        if start == -1 or end <= start:
            return []
        try:
            data = json.loads(text[start : end + 1])
        except (json.JSONDecodeError, ValueError):
            return []
        return [o for o in data if isinstance(o, dict)][:20]

    # ---- 用户画像 LLM 整理 ---------------------------------------------------

    def _load_profile_store(self):
        """按当前反思任务同一个 db 加载用户画像库（避免全局单例串库）。"""
        from backend.memory.user_profile import UserProfileStore

        store = UserProfileStore(self.db)
        store.load()
        return store

    async def _reflect_user_profiles(self, tracker=None) -> Dict[str, int]:
        """对自由文本用户画像做类别内 LLM MERGE / INVALIDATE。"""
        stats: Dict[str, int] = {
            "profile_scanned": 0,
            "profile_merged": 0,
            "profile_invalidated": 0,
            "profile_llm_available": 0,
        }
        try:
            store = self._load_profile_store()
            rows = [r for r in (store.list() or []) if not r.get("dimension")]
        except Exception as exc:  # noqa: BLE001 — 画像读取失败不拖垮反思任务
            logger.warning(f"用户画像反思加载失败: {exc}")
            return stats
        stats["profile_scanned"] = len(rows)
        llm = self._resolve_llm()
        stats["profile_llm_available"] = 1 if llm is not None else 0
        if llm is None or len(rows) < 2:
            return stats

        by_category: Dict[str, List[dict]] = {}
        for row in rows:
            by_category.setdefault(
                str(row.get("category") or "preference"), []
            ).append(row)
        for category, entries in by_category.items():
            if len(entries) < 2:
                continue
            self._check_cancelled()
            ordered = sorted(
                entries, key=lambda r: int(r.get("created_at") or 0), reverse=True
            )[: self.LLM_GROUP_LIMIT]
            lines = [
                f"{i}. {(r.get('content') or '')[: self.LLM_CONTENT_TRUNC]}"
                for i, r in enumerate(ordered, 1)
            ]
            prompt = (
                f"你是用户画像整理器。下面是同一类别（{category}）下的近期画像条目。"
                "请输出一个 JSON 数组，每项只允许两种操作：\n"
                '1. {"op": "MERGE", "ids": [<同一主题的多条编号，2 条以上>], '
                '"content": "<合并精炼后的一条用户画像，不超过 120 字>"}\n'
                '2. {"op": "INVALIDATE", "id": <编号>, "reason": '
                '"<为什么已被更晚的记忆否定或过时>"}\n'
                "规则：只在列表内部操作，编号必须真实存在；不同主题不要强行合并；"
                "没有值得整理的就输出 []。只输出 JSON，无其他文字。\n\n"
                + "\n".join(lines)
            )
            try:
                content = await self._chat(llm, prompt, tracker)
                for op_obj in self._parse_ops(content):
                    self._apply_profile_op(op_obj, ordered, category, store, stats)
            except EvolutionTaskCancelled:
                raise
            except Exception as exc:  # noqa: BLE001 — 单组失败不拖垮任务
                logger.warning(f"用户画像反思组处理失败({category}): {exc}")
        return stats

    def _apply_profile_op(
        self,
        op_obj: dict,
        sample: List[dict],
        category: str,
        store,
        stats: Dict[str, int],
    ) -> None:
        """应用一条画像 LLM 操作（编号 1-based），成员软失效并写审计。"""
        op = str(op_obj.get("op", "")).upper()
        if op == "MERGE":
            members: List[dict] = []
            for raw_idx in op_obj.get("ids") or []:
                try:
                    idx = int(raw_idx) - 1
                except (TypeError, ValueError):
                    continue
                if 0 <= idx < len(sample):
                    row = sample[idx]
                    if all(m.get("id") != row.get("id") for m in members):
                        members.append(row)
            merged = str(op_obj.get("content") or "").strip()[:200]
            if len(members) < 2 or not merged:
                return
            importance = max(int(m.get("importance") or 5) for m in members)
            new_id = store.upsert(
                merged,
                category=category,
                importance=importance,
                source="evolution",
            )
            if not new_id:
                return
            for member in members:
                if member.get("id") == new_id:
                    continue
                if not store.invalidate_entry(member.get("id")):
                    continue
                _write_evolution_log(
                    self.db,
                    memory_type="user_profile",
                    memory_id=member["id"],
                    operation="reflect_merge",
                    before_content=(member.get("content") or "")[:80],
                    after_content=merged,
                    reason="memory_reflection: user_profile merge",
                )
            stats["profile_merged"] += 1
        elif op == "INVALIDATE":
            try:
                idx = int(op_obj.get("id")) - 1
            except (TypeError, ValueError):
                return
            if not 0 <= idx < len(sample):
                return
            row = sample[idx]
            reason = str(op_obj.get("reason") or "negated by newer fact")[:200]
            if store.invalidate_entry(row.get("id")):
                _write_evolution_log(
                    self.db,
                    memory_type="user_profile",
                    memory_id=row["id"],
                    operation="reflect_invalidate",
                    before_content=(row.get("content") or "")[:200],
                    reason=f"memory_reflection: {reason}"[:300],
                )
                stats["profile_invalidated"] += 1

    # ---- 项目画像 LLM 整理 ---------------------------------------------------

    def _load_project_profile_store(self):
        """按当前反思任务同一个 db 加载项目画像库。"""
        from backend.memory.project_profile import ProjectProfileStore

        store = ProjectProfileStore(self.db)
        store.load()
        return store

    async def _reflect_project_profiles(self, tracker=None) -> Dict[str, int]:
        """对项目画像按 (project_key, category) 分组做 LLM MERGE / INVALIDATE。"""
        stats: Dict[str, int] = {
            "project_profile_scanned": 0,
            "project_profile_merged": 0,
            "project_profile_invalidated": 0,
            "project_profile_llm_available": 0,
        }
        try:
            store = self._load_project_profile_store()
            rows: List[dict] = []
            for project_key in store.projects():
                for entry in store.list(project_key) or []:
                    row = dict(entry)
                    row["project_key"] = project_key
                    rows.append(row)
        except Exception as exc:  # noqa: BLE001 — 画像读取失败不拖垮反思任务
            logger.warning(f"项目画像反思加载失败: {exc}")
            return stats
        stats["project_profile_scanned"] = len(rows)
        llm = self._resolve_llm()
        stats["project_profile_llm_available"] = 1 if llm is not None else 0
        if llm is None or len(rows) < 2:
            return stats

        grouped: Dict[tuple, List[dict]] = {}
        for row in rows:
            key = (
                str(row.get("project_key") or ""),
                str(row.get("category") or "convention"),
            )
            grouped.setdefault(key, []).append(row)
        for (project_key, category), entries in grouped.items():
            if len(entries) < 2:
                continue
            self._check_cancelled()
            ordered = sorted(
                entries, key=lambda r: int(r.get("created_at") or 0), reverse=True
            )[: self.LLM_GROUP_LIMIT]
            lines = [
                f"{i}. {(r.get('content') or '')[: self.LLM_CONTENT_TRUNC]}"
                for i, r in enumerate(ordered, 1)
            ]
            prompt = (
                f"你是项目画像整理器。下面是同一项目（{project_key}）同一类别"
                f"（{category}）下的近期画像条目。请输出一个 JSON 数组，"
                "每项只允许两种操作：\n"
                '1. {"op": "MERGE", "ids": [<同一主题的多条编号，2 条以上>], '
                '"content": "<合并精炼后的一条项目约定/事实，不超过 120 字>"}\n'
                '2. {"op": "INVALIDATE", "id": <编号>, "reason": '
                '"<为什么已被更晚的记忆否定或过时>"}\n'
                "规则：只在列表内部操作，编号必须真实存在；不同主题不要强行合并；"
                "没有值得整理的就输出 []。只输出 JSON，无其他文字。\n\n"
                + "\n".join(lines)
            )
            try:
                content = await self._chat(llm, prompt, tracker)
                for op_obj in self._parse_ops(content):
                    self._apply_project_profile_op(
                        op_obj, ordered, project_key, category, store, stats
                    )
            except EvolutionTaskCancelled:
                raise
            except Exception as exc:  # noqa: BLE001 — 单组失败不拖垮任务
                logger.warning(
                    f"项目画像反思组处理失败({project_key}/{category}): {exc}"
                )
        return stats

    def _apply_project_profile_op(
        self,
        op_obj: dict,
        sample: List[dict],
        project_key: str,
        category: str,
        store,
        stats: Dict[str, int],
    ) -> None:
        """应用一条项目画像 LLM 操作（编号 1-based）。"""
        op = str(op_obj.get("op", "")).upper()
        if op == "MERGE":
            members: List[dict] = []
            for raw_idx in op_obj.get("ids") or []:
                try:
                    idx = int(raw_idx) - 1
                except (TypeError, ValueError):
                    continue
                if 0 <= idx < len(sample):
                    row = sample[idx]
                    if all(m.get("id") != row.get("id") for m in members):
                        members.append(row)
            merged = str(op_obj.get("content") or "").strip()[:200]
            if len(members) < 2 or not merged:
                return
            newest = max(members, key=lambda r: int(r.get("created_at") or 0))
            importance = max(int(m.get("importance") or 5) for m in members)
            new_id = store.merge_entries(
                project_key,
                [m.get("id") for m in members],
                merged,
                category=category,
                importance=importance,
                supersedes_id=newest.get("id"),
            )
            if not new_id:
                return
            for member in members:
                _write_evolution_log(
                    self.db,
                    memory_type="project_profile",
                    memory_id=member["id"],
                    operation="reflect_merge",
                    before_content=(member.get("content") or "")[:80],
                    after_content=merged,
                    reason="memory_reflection: project_profile merge",
                )
            stats["project_profile_merged"] += 1
        elif op == "INVALIDATE":
            try:
                idx = int(op_obj.get("id")) - 1
            except (TypeError, ValueError):
                return
            if not 0 <= idx < len(sample):
                return
            row = sample[idx]
            reason = str(op_obj.get("reason") or "negated by newer fact")[:200]
            if store.invalidate_entry(row.get("id")):
                _write_evolution_log(
                    self.db,
                    memory_type="project_profile",
                    memory_id=row["id"],
                    operation="reflect_invalidate",
                    before_content=(row.get("content") or "")[:200],
                    reason=f"memory_reflection: {reason}"[:300],
                )
                stats["project_profile_invalidated"] += 1

    # ---- M3 观察层整合 -----------------------------------------------------

    def _filter_active_rows(self, rows: List[dict]) -> List[dict]:
        """过滤掉已失效/被去重的行（观察层只能消费活跃事实）。

        反思流程的启发式去重与 LLM MERGE/INVALIDATE 会对本批行做
        invalidate；观察层若消费原始 rows 会把被否定的事实"复活"成信念。
        """
        ids = [str(r["id"]) for r in rows if r.get("id")]
        if not ids or self.db is None:
            return rows
        conn = self.db.get_connection()
        active = set()
        placeholders = ",".join("?" for _ in ids)
        for table, extra in (
            ("memories_episodic", "AND is_valid = 1"),
            ("memories_semantic", ""),
        ):
            try:
                cur = conn.execute(
                    f"SELECT id FROM {table} WHERE id IN ({placeholders}) "
                    f"AND invalid_at IS NULL {extra}",
                    ids,
                )
                active.update(str(row["id"]) for row in cur.fetchall())
            except Exception:  # noqa: BLE001 — 单表查询失败按无活跃行
                continue
        return [r for r in rows if str(r.get("id")) in active]

    async def _reflect_observations(
        self, rows: List[dict], tracker=None
    ) -> Dict[str, int]:
        """M3 观察层整合：按归属分组事实 → ObservationConsolidator。

        attach（restates，不调 LLM）/ refine（change，LLM 重写保留演进史）/
        create（new）。只消费**活跃**事实（去重/LLM 合并失效后的行不再进
        观察）；按 (scope, project_key, agent_id) 三维分组隔离；refine 的
        LLM 调用受 ``observation_llm_max_calls``（默认 10，含页面刷新）
        预算约束，循环响应任务取消。best-effort：任何失败只记日志，
        绝不使反思任务失败。
        """
        stats: Dict[str, int] = {
            "observation_created": 0,
            "observation_refined": 0,
            "observation_attached": 0,
            "observation_skipped": 0,
            "observation_pending_refine": 0,
            "observation_pages_refreshed": 0,
        }
        if not rows or self.db is None:
            return stats
        try:
            from backend.memory.observation import ObservationStore
            from backend.memory.observation_consolidation import (
                ObservationConsolidator,
            )

            active_rows = self._filter_active_rows(rows)
            if not active_rows:
                return stats
            store = ObservationStore(self.db)
            llm = self._resolve_llm()
            complete = None
            if llm is not None:

                async def complete(prompt: str) -> str:
                    return await self._chat(llm, prompt, tracker)

            def _should_cancel() -> bool:
                try:
                    self._check_cancelled()
                    return False
                except EvolutionTaskCancelled:
                    return True

            try:
                llm_cap = int(
                    self.config.get("observation_llm_max_calls", 10)
                )
            except (TypeError, ValueError):
                llm_cap = 10

            consolidator = ObservationConsolidator(
                store,
                complete=complete,
                embedder=self._resolve_semantic_embedder(),
            )
            # agent 维度参与分组：专家私有事实只与同专家私有观察整合
            groups: Dict[tuple, List[dict]] = {}
            for row in active_rows:
                key = (
                    row.get("scope") or "user",
                    row.get("project_key"),
                    row.get("agent_id"),
                )
                groups.setdefault(key, []).append(row)
            llm_used = 0
            for (scope, project_key, agent_id), group_rows in groups.items():
                if _should_cancel():
                    break
                remaining = max(0, llm_cap - llm_used)
                group_stats = await consolidator.consolidate_group(
                    group_rows,
                    scope=scope,
                    project_key=project_key,
                    agent_id=agent_id,
                    llm_budget=remaining,
                    should_cancel=_should_cancel,
                )
                llm_used += group_stats["llm_calls"]
                stats["observation_created"] += group_stats["created"]
                stats["observation_refined"] += group_stats["refined"]
                stats["observation_attached"] += group_stats["attached"]
                stats["observation_skipped"] += group_stats["skipped"]
                stats["observation_pending_refine"] += group_stats["pending_refine"]

            # M4 pages：项目归属整合完成后 delta 刷新常驻问题页
            # （无新观察零 LLM 调用；预算耗尽时退化为确定性追加）
            project_keys = sorted(
                {
                    pk
                    for (scope, pk, _agent) in groups
                    if scope == "project" and pk
                }
            )[:3]
            if project_keys:
                from backend.memory.pages import PagesStore

                pages_store = PagesStore(self.db)
                for pk in project_keys:
                    for page_id in pages_store.ensure_default_pages(pk):
                        remaining = max(0, llm_cap - llm_used)
                        page_stats = await pages_store.refresh(
                            page_id,
                            complete=complete if remaining > 0 else None,
                        )
                        llm_used += page_stats.get("llm_calls", 0)
                        stats["observation_pages_refreshed"] += page_stats.get(
                            "updated", 0
                        )
        except EvolutionTaskCancelled:
            raise
        except Exception as exc:  # noqa: BLE001 — 观察层整合失败不影响反思主流程
            logger.warning(f"观察层整合失败(已忽略): {exc}")
        return stats

    # ---- 主流程 -------------------------------------------------------------

    async def run_async(self) -> Dict[str, int]:
        logger.info("开始执行记忆反思任务...")
        _started = time.monotonic()
        tracker = LlmUsageTracker()
<<<<<<< HEAD
        stats = {
            "scanned": 0,
            "deduped": 0,
            "merged": 0,
            "invalidated": 0,
            "kept": 0,
            "consolidated": 0,
        }
=======
        stats = {"scanned": 0, "deduped": 0, "merged": 0, "invalidated": 0}
>>>>>>> origin/main
        try:
            self._check_cancelled()
            if self.memory_manager is None:
                logger.info("记忆反思缺少 memory_manager，跳过")
                record_evolution_log(
                    self.db,
                    evolution_type="memory_reflection",
                    description="跳过: 无 memory_manager",
                    status="skipped",
                    trigger_condition=format_trigger_condition(reason="no_memory_manager"),
                    tokens_used=0,
                    duration_ms=elapsed_ms(_started),
                    metrics=stats,
                )
                return stats

            rows, scan_stats, backlog_cursor = self._collect_candidates()
            stats.update(scan_stats)
            stats["scanned"] = len(rows)
            if backlog_cursor is not None:
                if isinstance(backlog_cursor, tuple):
                    stats["reflection_backlog_cursor_ms"] = int(backlog_cursor[0])
                    if backlog_cursor[1] is not None:
                        stats["reflection_backlog_cursor_id"] = backlog_cursor[1]
                else:
                    stats["reflection_backlog_cursor_ms"] = backlog_cursor
            self._report_progress(
                "collect",
                "扫描记忆",
                scanned=stats["scanned"],
                recent_scanned=stats.get("recent_scanned", 0),
                backlog_scanned=stats.get("backlog_scanned", 0),
            )
            groups = self._group_by_attribution(rows)
            self._report_progress("group", "按归属分组", groups=len(groups))
            self._check_cancelled()

            deduped_ids = set(self._heuristic_dedupe(groups))
            stats["deduped"] = len(deduped_ids)
            self._report_progress("dedupe", "启发式去重", deduped=stats["deduped"])
            self._check_cancelled()
            if deduped_ids:
                # 已失效行不再送 LLM（避免对同一批内容重复出 MERGE 操作）
                groups = {
                    key: [r for r in v if r["id"] not in deduped_ids]
                    for key, v in groups.items()
                }
<<<<<<< HEAD
            llm_stats, invalidated_ids = await self._run_llm_ops(groups, tracker)
=======
            llm_stats = await self._run_llm_ops(groups, tracker)
>>>>>>> origin/main
            self._check_cancelled()
            self._report_progress("finalize", "写入结果")
            stats["merged"] = llm_stats["merged"]
            stats["invalidated"] = llm_stats["invalidated"]
            stats["kept"] = llm_stats["kept"]
            stats["llm_available"] = self._resolve_llm() is not None
            stats.update(await self._reflect_user_profiles(tracker))
            stats.update(await self._reflect_project_profiles(tracker))
            stats.update(await self._reflect_observations(rows, tracker))

            stats["consolidated"] = await self._consolidate_related_memories(
                groups, skip_ids=deduped_ids | invalidated_ids
            )
            stats.update(await self._reflect_user_profiles(tracker))
            stats.update(await self._reflect_project_profiles(tracker))
            stats.update(await self._reflect_observations(rows, tracker))

            description = (
                f"记忆反思完成: 扫描 {stats['scanned']}"
                f"（recent {stats.get('recent_scanned', 0)} / "
                f"backlog {stats.get('backlog_scanned', 0)}）, "
                f"去重 {stats['deduped']}, 合并 {stats['merged']}, "
                f"失效 {stats['invalidated']}, 主题摘要 {stats['consolidated']}"
                + ("" if stats["llm_available"] else "（LLM 不可用，仅启发式去重）")
            )
            record_evolution_log(
                self.db,
                evolution_type="memory_reflection",
                description=description,
                status="success",
                trigger_condition=format_trigger_condition(
                    scan_mode=self.config.get("scan_mode", "both"),
                    llm_available=stats["llm_available"],
                ),
                tokens_used=tracker.tokens_used,
                duration_ms=elapsed_ms(_started),
                metrics={**stats, **tracker.metrics()},
            )
            logger.info(description)
        except EvolutionTaskCancelled:
            logger.info("记忆反思任务已被取消")
            raise
        except Exception as exc:  # noqa: BLE001 — 定时任务兜底
            logger.warning(f"记忆反思任务失败: {exc}")
            record_evolution_log(
                self.db,
                evolution_type="memory_reflection",
                description=f"记忆反思失败: {exc}",
                status="failed",
                error_message=str(exc),
                trigger_condition=format_trigger_condition(scan_mode=self.config.get("scan_mode", "both")),
                tokens_used=tracker.tokens_used,
                duration_ms=elapsed_ms(_started),
                metrics={**stats, **tracker.metrics()},
            )
        return stats


# ---------------------------------------------------------------------------
# EvolutionTaskRegistry — 任务注册表
# ---------------------------------------------------------------------------

_default_registry: Optional[EvolutionTaskRegistry] = None


def get_registry() -> EvolutionTaskRegistry:
<<<<<<< HEAD
    """返回全局 EvolutionTaskRegistry 单例（首次调用时构造并注册默认任务）。"""
    global _default_registry  # noqa: PLW0603
    if _default_registry is None:
        reg = EvolutionTaskRegistry()
        reg.register("daily_summary", DailySummaryTask, ("0", "3", "*"))
        reg.register("memory_pruning", MemoryPruningTask, ("30", "3", "*"))
        reg.register("preference_learning", PreferenceLearningTask, ("0", "2", "*"))
        reg.register("importance_reevaluation", ImportanceReevaluationTask, ("0", "4", "0"))
        reg.register("skill_consolidation", SkillConsolidationTask, ("30", "5", "6"))
        reg.register(
            "memory_consolidation", MemoryConsolidationTask,
            ("30", "4", "0"), needs_memory_manager=True,
        )
        reg.register(
            "memory_reflection", MemoryReflectionTask,
            ("0", "5", "1"), needs_memory_manager=True, takes_hooks=False,
=======
    """返回全局 EvolutionTaskRegistry 单例（首次调用时构造并注册默认任务）。

    main 分支的任务类不接受 ``hooks`` 参数（win7 的 HookRegistry 不在
    main 上），因此全部以 ``takes_hooks=False`` 注册。
    """
    global _default_registry  # noqa: PLW0603
    if _default_registry is None:
        reg = EvolutionTaskRegistry()
        reg.register("daily_summary", DailySummaryTask, ("0", "3", "*"), takes_hooks=False)
        reg.register("memory_pruning", MemoryPruningTask, ("30", "3", "*"), takes_hooks=False)
        reg.register("preference_learning", PreferenceLearningTask, ("0", "2", "*"), takes_hooks=False)
        reg.register("importance_reevaluation", ImportanceReevaluationTask, ("0", "4", "0"), takes_hooks=False)
        reg.register("skill_consolidation", SkillConsolidationTask, ("30", "5", "6"), takes_hooks=False)
        reg.register(
            "memory_consolidation",
            MemoryConsolidationTask,
            ("30", "4", "0"),
            needs_memory_manager=True,
            takes_hooks=False,
        )
        reg.register(
            "memory_reflection",
            MemoryReflectionTask,
            ("0", "5", "1"),
            needs_memory_manager=True,
            takes_hooks=False,
>>>>>>> origin/main
        )
        _default_registry = reg
    return _default_registry


<<<<<<< HEAD
def create_evolution_tasks(
    config: dict = None, hooks: Any = None
) -> Dict[str, BaseEvolutionTask]:
=======
def create_evolution_tasks(config: dict = None) -> Dict[str, BaseEvolutionTask]:
>>>>>>> origin/main
    """创建所有进化任务（委托给 EvolutionTaskRegistry）。

    Args:
        config: 配置字典
        hooks: 可选 HookRegistry — 透传给每个任务，
            任务成功后发 ``evolution_completed`` 事件

    Returns:
        任务名称到任务的映射
    """
<<<<<<< HEAD
    return get_registry().create_all(config, hooks)
=======
    return get_registry().create_all(config)
>>>>>>> origin/main


def get_evolution_logs(db, limit: int = 50, offset: int = 0) -> List[dict]:
    """
    获取进化日志

    Args:
        db: 数据库实例
        limit: 返回数量限制
        offset: 偏移量

    Returns:
        进化日志列表
    """
    conn = db.get_connection()
    cursor = conn.cursor()

    cursor.execute(
        """
        SELECT id, evolution_type, description, before_state, after_state,
               trigger_type, trigger_condition, status, error_message,
               tokens_used, duration_ms, metrics_json,
               created_at, completed_at
        FROM evolution_log
        ORDER BY created_at DESC
        LIMIT ? OFFSET ?
    """,
        [limit, offset],
    )

    rows = cursor.fetchall()
    return [dict(row) for row in rows]
