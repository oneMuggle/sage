# ruff: noqa: UP006, UP007, UP035 — release/win7 Python 3.8 兼容
"""G15：goal mutation 幂等回执（operation receipts）。

对标 openclaw receipts：mutation 请求可携带 ``X-Operation-Id``，服务端按
``operation_id + request_fingerprint`` 判定：

- **首次出现**：预占（INSERT OR IGNORE）→ 执行 → 回填 response。24h 发放
  窗口内重放同一 operationId（同指纹）→ 直接回放已存回执（幂等）。
- **同 operationId 绑定另一目标** → ``goal-rebound``（409）。
- **同 operationId 但请求指纹不同** → ``operation-conflict``（409）。
- **并发同 operationId（预占中、response 未回填）** →
  ``operation-in-progress``（409，客户端稍后重试即可拿到回执）。

不带 ``X-Operation-Id`` 的请求保持历史行为（无幂等），不改变任何现有调用。
"""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import timedelta
from typing import Any, Callable, Optional

from backend.data.goal_repository import GoalRepository
from backend.utils.timezones import utc_now

logger = logging.getLogger(__name__)

#: 回执发放窗口：窗口外的 operationId 视为失效（可重新使用）。
RECEIPT_TTL_HOURS = 24

#: operationId 长度上限（防御异常请求体）。
MAX_OPERATION_ID_LENGTH = 128


class GoalOperationError(Exception):
    """幂等回执拒绝；路由层映射为 HTTP 409。"""

    def __init__(self, code: str, detail: str) -> None:
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}")

    def to_detail(self) -> dict:
        return {"code": self.code, "detail": self.detail}


def operation_fingerprint(
    action: str, goal_id: Optional[str], payload: Any
) -> str:
    """请求指纹：action + goal_id + body 的 canonical JSON sha256。

    包含 action 与 goal_id，防止同一 operationId 被复用到不同操作上时
    错误命中幂等回放（同目标不同 body 由指纹差异捕获）。
    """
    canonical = json.dumps(
        {"action": action, "goal_id": goal_id, "payload": payload},
        ensure_ascii=False,
        sort_keys=True,
        default=str,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


#: 无 operationId 时 _begin 的哨兵返回值。
_PASSTHROUGH = object()


def _begin(
    repo: GoalRepository,
    operation_id: Optional[str],
    goal_id: Optional[str],
    action: str,
    payload: Any,
) -> Any:
    """预占回执或判定回放。

    返回三元组 ``(state, operation_id, replay_result)``：

    - ``state is _PASSTHROUGH``：无 operationId，调用方直接执行；
    - ``state == "replay"``：命中已有回执，``replay_result`` 为响应 dict；
    - ``state is None``：新预占成功，执行后须 :func:`_finish`，
      失败须删除预占（:func:`_abort`）。
    """
    if operation_id is None or not operation_id.strip():
        return _PASSTHROUGH, None, None

    operation_id = operation_id.strip()
    if len(operation_id) > MAX_OPERATION_ID_LENGTH:
        raise GoalOperationError(
            "operation-invalid",
            f"operationId 长度不得超过 {MAX_OPERATION_ID_LENGTH}",
        )

    fingerprint = operation_fingerprint(action, goal_id, payload)
    now = utc_now()

    # 惰性清理窗口外回执（表极小，随 mutation 顺带维护即可）。
    try:
        repo.prune_operation_receipts(
            (now - timedelta(hours=RECEIPT_TTL_HOURS)).isoformat()
        )
    except Exception:  # noqa: BLE001 — 清理失败不阻断 mutation
        logger.debug("prune_operation_receipts failed", exc_info=True)

    existing = repo.claim_operation_receipt(
        operation_id, goal_id, action, fingerprint, now.isoformat()
    )
    if existing is not None:
        if goal_id is not None and existing.get("goal_id") not in (None, goal_id):
            raise GoalOperationError(
                "goal-rebound",
                "该 operationId 已绑定到另一个目标",
            )
        if existing.get("fingerprint") != fingerprint:
            raise GoalOperationError(
                "operation-conflict",
                "同一 operationId 携带了不同的请求内容",
            )
        response_json = existing.get("response")
        if not response_json:
            raise GoalOperationError(
                "operation-in-progress",
                "同一 operationId 正在执行，请稍后重试",
            )
        try:
            return "replay", operation_id, json.loads(response_json)
        except (TypeError, json.JSONDecodeError):
            logger.warning(
                "operation receipt %s response unparsable", operation_id
            )
            raise GoalOperationError(
                "operation-in-progress", "回执尚未就绪，请稍后重试"
            )
    return None, operation_id, None


def _finish(
    repo: GoalRepository,
    operation_id: str,
    goal_id: Optional[str],
    result: Any,
) -> None:
    """回填执行结果（create 场景可顺带回填新目标的 goal_id）。"""
    try:
        repo.complete_operation_receipt(
            operation_id,
            goal_id,
            json.dumps(result, ensure_ascii=False, default=str),
        )
    except Exception:  # noqa: BLE001 — 回填失败不影响本次 mutation 结果
        logger.warning(
            "complete_operation_receipt failed for %s",
            operation_id,
            exc_info=True,
        )


def _abort(repo: GoalRepository, operation_id: str) -> None:
    """执行失败时删除预占，允许同一 operationId 重试。"""
    try:
        repo.delete_operation_receipt(operation_id)
    except Exception:  # noqa: BLE001 — 删除失败仅留待 TTL 清理
        logger.warning(
            "delete_operation_receipt failed for %s",
            operation_id,
            exc_info=True,
        )


def execute_with_receipt(
    repo: GoalRepository,
    operation_id: Optional[str],
    goal_id: Optional[str],
    action: str,
    payload: Any,
    executor: Callable[[], Any],
) -> Any:
    """带幂等回执执行 mutation（同步 executor 版）。

    ``operation_id`` 为空/空白 → 直接执行 executor（历史行为）。
    幂等命中时返回已存回执的 response（dict）；否则返回 executor 的结果。
    executor 抛异常时删除预占，允许同一 operationId 重试。
    """
    state, op_id, replay = _begin(repo, operation_id, goal_id, action, payload)
    if state is _PASSTHROUGH:
        return executor()
    if state == "replay":
        return replay
    try:
        result = executor()
    except Exception:
        _abort(repo, op_id)
        raise
    _finish(repo, op_id, goal_id, result)
    return result


async def execute_with_receipt_async(
    repo: GoalRepository,
    operation_id: Optional[str],
    goal_id: Optional[str],
    action: str,
    payload: Any,
    executor: Callable[[], Any],
) -> Any:
    """带幂等回执执行 mutation（async executor 版，路由层使用）。

    ``executor`` 为 async callable；语义与 :func:`execute_with_receipt`
    完全一致（预占 / 回放 / 失败删除预占）。
    """
    state, op_id, replay = _begin(repo, operation_id, goal_id, action, payload)
    if state is _PASSTHROUGH:
        return await executor()
    if state == "replay":
        return replay
    try:
        result = await executor()
    except Exception:
        _abort(repo, op_id)
        raise
    _finish(repo, op_id, goal_id, result)
    return result
