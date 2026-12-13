"""深调研任务持久化 + 断点续跑（P2-5，2026-12-12）。

对标 opencode durable execution claim（session 级 claim + lease +
``resume_attempts`` 预算 + job outbox）：

- ``wiki_research_jobs``（v46 迁移）记录任务状态与阶段检查点；
- SQL 级**单飞认领**：``claim_running`` + ``lease_expires_at`` 原子更新，
  崩溃遗留 running 任务在 lease 过期后由下一次调用接管（标记
  ``interrupted``，检查点保留）；
- **resume 预算**：``resume_attempts`` 每次认领 +1，达到上限不再续跑
  （防毒任务无限重试烧 token），改起新任务；
- **断点续跑**：检查点保存 queries / web_results / synthesis /
  saved_path，``deep_research`` 检测到已完成阶段产物时直接跳过对应阶段。

全部 fail-open：仓储/调度异常由调用方降级为「无 job 直接跑」，绝不
阻塞深调研本身。
"""

from __future__ import annotations

import json
import logging
import os
import time
import uuid
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from backend.data.database import _SQLITE_LOCK, get_database

logger = logging.getLogger(__name__)

#: 续跑预算：认领次数上限（含首次）。0→1 首次，1→2 续跑一次；耗尽起新任务。
MAX_RESEARCH_RESUME_ATTEMPTS = 2

#: 认领租约（秒）—— 远大于单次深调研时长；崩溃后到期即可接管。
DEFAULT_LEASE_SECONDS = 600

#: 检查点容量上限（防库膨胀；检索阶段截断只影响续跑粒度）。
#: 综合报告超限时打 ``synthesis_truncated`` 标记，续跑时不再跳过综合阶段，
#: 保证返回给用户的是完整文本而非截断稿。
CHECKPOINT_MAX_RESULTS = 50
CHECKPOINT_SNIPPET_CHARS = 160
CHECKPOINT_TEXT_MAX_CHARS = 64 * 1024

_RESUMABLE_STATUSES = ("queued", "running", "interrupted")


class ResearchJobBusyError(Exception):
    """同主题任务正被另一执行方持有（lease 未过期）——调用方应跳过本次。

    ``prepare_research_run`` 只在**已有可续跑任务但认领失败**（并发执行中）
    时抛出；仓储异常等其他失败仍走 fail-open 返回 None。
    """


def _normalize_root(project_root: str) -> str:
    """项目根归一化（软链/尾斜杠），保证两处入口可跨入口命中同一任务。"""
    try:
        return os.path.realpath(str(project_root))
    except (OSError, ValueError):
        return str(project_root)

_ISO_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def _now_ms() -> int:
    return int(time.time() * 1000)


def _now_iso() -> str:
    return time.strftime(_ISO_FORMAT, time.gmtime())


def _iso_after(seconds: int) -> str:
    return time.strftime(_ISO_FORMAT, time.gmtime(time.time() + int(seconds)))


@dataclass(frozen=True)
class ResearchJob:
    """一条深调研任务记录。"""

    job_id: str
    topic: str
    project_root: str
    status: str
    checkpoint_json: Optional[str]
    resume_attempts: int
    claim_running: int
    claimed_at: Optional[str]
    lease_expires_at: Optional[str]
    error_json: Optional[str]
    created_at: int
    updated_at: int


def _row_to_job(row: Any) -> ResearchJob:
    return ResearchJob(
        job_id=row["job_id"],
        topic=row["topic"],
        project_root=row["project_root"],
        status=row["status"],
        checkpoint_json=row["checkpoint_json"],
        resume_attempts=int(row["resume_attempts"] or 0),
        claim_running=int(row["claim_running"] or 0),
        claimed_at=row["claimed_at"],
        lease_expires_at=row["lease_expires_at"],
        error_json=row["error_json"],
        created_at=int(row["created_at"]),
        updated_at=int(row["updated_at"]),
    )


class ResearchJobRepository:
    """``wiki_research_jobs`` 的 CRUD + 原子认领。异常向上抛，调用方降级。"""

    def __init__(self) -> None:
        self.db = get_database()

    def create(self, topic: str, project_root: str) -> str:
        job_id = f"wrj-{uuid.uuid4().hex[:16]}"
        now = _now_ms()
        with _SQLITE_LOCK:
            conn = self.db.get_connection()
            conn.execute(
                """
                INSERT INTO wiki_research_jobs (
                    job_id, topic, project_root, status, checkpoint_json,
                    resume_attempts, claim_running, claimed_at,
                    lease_expires_at, error_json, created_at, updated_at
                ) VALUES (?, ?, ?, 'queued', NULL, 0, 0, NULL, NULL, NULL, ?, ?)
                """,
                (job_id, topic, _normalize_root(project_root), now, now),
            )
            conn.commit()
        return job_id

    def get(self, job_id: str) -> Optional[ResearchJob]:
        with _SQLITE_LOCK:
            conn = self.db.get_connection()
            row = conn.execute(
                "SELECT * FROM wiki_research_jobs WHERE job_id = ?", (job_id,)
            ).fetchone()
        return _row_to_job(row) if row is not None else None

    def find_resumable(
        self, topic: str, project_root: str, max_attempts: int
    ) -> Optional[ResearchJob]:
        """最近的「可续跑」任务（预算未耗尽；含 lease 已过期的 running）。"""
        placeholders = ",".join("?" for _ in _RESUMABLE_STATUSES)
        with _SQLITE_LOCK:
            conn = self.db.get_connection()
            row = conn.execute(
                "SELECT * FROM wiki_research_jobs "
                "WHERE topic = ? AND project_root = ? "
                f"AND status IN ({placeholders}) AND resume_attempts < ? "
                "ORDER BY updated_at DESC LIMIT 1",
                (topic, _normalize_root(project_root), *_RESUMABLE_STATUSES, max_attempts),
            ).fetchone()
        return _row_to_job(row) if row is not None else None

    def claim(
        self,
        job_id: str,
        *,
        lease_seconds: int = DEFAULT_LEASE_SECONDS,
        max_attempts: int = MAX_RESEARCH_RESUME_ATTEMPTS,
    ) -> bool:
        """原子认领：空闲或 lease 过期才成功；成功时 resume_attempts +1。"""
        now_ms = _now_ms()
        now_iso = _now_iso()
        lease_iso = _iso_after(lease_seconds)
        with _SQLITE_LOCK:
            conn = self.db.get_connection()
            cursor = conn.execute(
                "UPDATE wiki_research_jobs SET "
                "claim_running = 1, claimed_at = ?, lease_expires_at = ?, "
                "resume_attempts = resume_attempts + 1, "
                "status = 'running', updated_at = ? "
                "WHERE job_id = ? AND status NOT IN ('done', 'error') "
                "AND resume_attempts < ? "
                "AND (claim_running = 0 OR lease_expires_at IS NULL "
                "OR lease_expires_at < ?)",
                (now_iso, lease_iso, now_ms, job_id, max_attempts, now_iso),
            )
            conn.commit()
            return cursor.rowcount == 1

    def save_checkpoint(self, job_id: str, checkpoint_json: str) -> None:
        with _SQLITE_LOCK:
            conn = self.db.get_connection()
            conn.execute(
                "UPDATE wiki_research_jobs SET checkpoint_json = ?, updated_at = ? "
                "WHERE job_id = ?",
                (checkpoint_json, _now_ms(), job_id),
            )
            conn.commit()

    def mark_done(self, job_id: str, checkpoint_json: Optional[str] = None) -> None:
        now = _now_ms()
        with _SQLITE_LOCK:
            conn = self.db.get_connection()
            conn.execute(
                "UPDATE wiki_research_jobs SET status = 'done', "
                "claim_running = 0, claimed_at = NULL, lease_expires_at = NULL, "
                "error_json = NULL, updated_at = ?, "
                "checkpoint_json = COALESCE(?, checkpoint_json) "
                "WHERE job_id = ?",
                (now, checkpoint_json, job_id),
            )
            conn.commit()

    def mark_error(self, job_id: str, error_json: Optional[str]) -> None:
        now = _now_ms()
        with _SQLITE_LOCK:
            conn = self.db.get_connection()
            conn.execute(
                "UPDATE wiki_research_jobs SET status = 'error', "
                "claim_running = 0, claimed_at = NULL, lease_expires_at = NULL, "
                "error_json = ?, updated_at = ? WHERE job_id = ?",
                (error_json, now, job_id),
            )
            conn.commit()

    def mark_interrupted(self, job_id: str) -> None:
        now = _now_ms()
        with _SQLITE_LOCK:
            conn = self.db.get_connection()
            conn.execute(
                "UPDATE wiki_research_jobs SET status = 'interrupted', "
                "claim_running = 0, claimed_at = NULL, lease_expires_at = NULL, "
                "updated_at = ? WHERE job_id = ? AND status NOT IN ('done', 'error')",
                (now, job_id),
            )
            conn.commit()

    def sweep_stale_running(self, now_iso: Optional[str] = None) -> int:
        """lease 过期的 running → interrupted（重启接管；返回迁移行数）。"""
        now = now_iso or _now_iso()
        with _SQLITE_LOCK:
            conn = self.db.get_connection()
            cursor = conn.execute(
                "UPDATE wiki_research_jobs SET status = 'interrupted', "
                "claim_running = 0, claimed_at = NULL, lease_expires_at = NULL, "
                "updated_at = ? WHERE status = 'running' AND claim_running = 1 "
                "AND lease_expires_at IS NOT NULL AND lease_expires_at < ?",
                (_now_ms(), now),
            )
            conn.commit()
            return cursor.rowcount


def prepare_research_run(
    topic: str,
    project_root: str,
    *,
    max_attempts: int = MAX_RESEARCH_RESUME_ATTEMPTS,
    lease_seconds: int = DEFAULT_LEASE_SECONDS,
) -> Optional[Tuple[ResearchJob, Optional[Dict[str, Any]]]]:
    """找可续跑任务并认领（无则建新并认领）。

    Returns:
        ``(job, checkpoint)``：checkpoint 为恢复用的阶段快照 dict（可能 None）；
        None 表示降级为**无 job 直跑**（仓储异常/迁移未就绪）——
        调用方仍执行调研，只是不享受持久化与续跑（fail-open）。

    Raises:
        ResearchJobBusyError: 同主题已有任务正被并发认领持有（lease 未过期）。
        调用方应**跳过本次执行**（不再跑完整调研，避免重复消耗 token）。
    """
    try:
        repo = ResearchJobRepository()
        try:
            repo.sweep_stale_running()
        except Exception as exc:  # noqa: BLE001 — 接管清扫失败不阻塞
            logger.debug("research job sweep failed: %s", exc)
        candidate = repo.find_resumable(topic, project_root, max_attempts)
        if candidate is not None:
            if not repo.claim(
                candidate.job_id,
                lease_seconds=lease_seconds,
                max_attempts=max_attempts,
            ):
                raise ResearchJobBusyError(
                    f"同主题任务 {candidate.job_id} 正被并发持有（lease 未过期）"
                )
            job = repo.get(candidate.job_id) or candidate
        else:
            job_id = repo.create(topic, project_root)
            if not repo.claim(
                job_id,
                lease_seconds=lease_seconds,
                max_attempts=max_attempts,
            ):
                return None
            job = repo.get(job_id)
        if job is None:
            return None
        checkpoint: Optional[Dict[str, Any]] = None
        if job.checkpoint_json:
            try:
                loaded = json.loads(job.checkpoint_json)
                if isinstance(loaded, dict):
                    checkpoint = loaded
            except (TypeError, ValueError):
                checkpoint = None
        return job, checkpoint
    except ResearchJobBusyError:
        raise
    except Exception as exc:  # noqa: BLE001 — fail-open：退回无 job 直跑
        logger.warning("research job prepare failed (fail-open): %s", exc)
        return None


def _coerce_score(value: Any) -> float:
    """相关度分数归一（None/非法 → 1.0；0.0 是合法值，不得被 or 抬成 1）。"""
    if value is None:
        return 1.0
    try:
        return float(value)
    except (TypeError, ValueError):
        return 1.0


def task_to_checkpoint(task: Any) -> str:
    """ResearchTask → 检查点 JSON（容量封顶；截断只影响续跑粒度）。"""
    results: List[Dict[str, Any]] = []
    for item in list(getattr(task, "web_results", None) or [])[:CHECKPOINT_MAX_RESULTS]:
        results.append(
            {
                "title": str(getattr(item, "title", "") or "")[:200],
                "url": str(getattr(item, "url", "") or "")[:1000],
                "snippet": str(getattr(item, "snippet", "") or "")[
                    :CHECKPOINT_SNIPPET_CHARS
                ],
                "score": _coerce_score(getattr(item, "score", None)),
            }
        )
    queries = [
        str(q)[:200]
        for q in list(getattr(task, "queries", None) or [])[:10]
        if isinstance(q, str)
    ]
    synthesis_raw = str(getattr(task, "synthesis", "") or "")
    synthesis_truncated = len(synthesis_raw) > CHECKPOINT_TEXT_MAX_CHARS
    payload = {
        "queries": queries,
        "web_results": results,
        "synthesis": synthesis_raw[:CHECKPOINT_TEXT_MAX_CHARS],
        # 超过上限时恢复端不跳过综合阶段（避免把截断稿当全文返回）。
        "synthesis_truncated": synthesis_truncated,
        "saved_path": str(getattr(task, "saved_path", "") or "")[:500],
    }
    return json.dumps(payload, ensure_ascii=False)


def restore_task_state(task: Any, checkpoint: Optional[Dict[str, Any]]) -> None:
    """检查点 → ResearchTask（已有阶段产物，deep_research 会跳过对应阶段）。"""
    if not isinstance(checkpoint, dict):
        return
    try:
        from backend.wiki.web_search import WebSearchResult
    except Exception:  # noqa: BLE001 — 导入失败放弃恢复（fail-open）
        return
    queries = checkpoint.get("queries")
    if isinstance(queries, list):
        task.queries = [q for q in queries if isinstance(q, str)]
    results = checkpoint.get("web_results")
    if isinstance(results, list):
        restored: List[Any] = []
        for item in results:
            if not isinstance(item, dict):
                continue
            try:
                restored.append(
                    WebSearchResult(
                        title=str(item.get("title") or ""),
                        url=str(item.get("url") or ""),
                        snippet=str(item.get("snippet") or ""),
                        score=_coerce_score(item.get("score")),
                    )
                )
            except (TypeError, ValueError):
                continue
        task.web_results = restored
    synthesis = checkpoint.get("synthesis")
    if isinstance(synthesis, str) and not checkpoint.get("synthesis_truncated"):
        task.synthesis = synthesis
    saved_path = checkpoint.get("saved_path")
    if isinstance(saved_path, str):
        task.saved_path = saved_path


def finish_research_run(job_id: Optional[str], task: Any) -> None:
    """任务收口：done → mark_done（含终态检查点）；error → mark_error。

    其他未知状态（理论不可达——``deep_research`` 只以 done/error 返回）
    按 interrupted 收口：检查点保留、可续跑，不会留下自相矛盾的
    running + 未持有租约状态。
    """
    if not job_id:
        return
    try:
        repo = ResearchJobRepository()
        status = str(getattr(task, "status", "") or "")
        if status == "done":
            repo.mark_done(job_id, task_to_checkpoint(task))
        elif status == "error":
            error = getattr(task, "error", None) or {}
            repo.mark_error(job_id, json.dumps(error, ensure_ascii=False)[:4000])
        else:
            repo.mark_interrupted(job_id)
    except Exception as exc:  # noqa: BLE001 — 收口失败不阻塞调用方
        logger.debug("research job finish failed: %s", exc)


def mark_research_interrupted(job_id: Optional[str]) -> None:
    """超时/取消 → interrupted（检查点保留，下一次调用续跑）。"""
    if not job_id:
        return
    try:
        ResearchJobRepository().mark_interrupted(job_id)
    except Exception as exc:  # noqa: BLE001 — 标记失败不阻塞
        logger.debug("research job interrupt mark failed: %s", exc)
