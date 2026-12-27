"""用户提问闸口（M2 part B: AskUserQuestion）。

当 agent 循环遇到 ``ask_user_question`` 工具调用时，通过本模块挂起执行：

1. agent 侧调用 ``UserQuestionGate.request(req, timeout)`` —— 注册一个 Future
   并 await（agent 流在 await 之前先 yield ask_user_question 事件给前端）。
2. 前端收到事件渲染 QuestionDialog，用户选择/填写后
   POST /api/v1/questions/{id}/answer。
3. 路由调用 ``UserQuestionGate.answer(request_id, answers, custom)`` 解析
   Future，agent 循环被唤醒，把应答注入工具执行并继续。
4. 超时未应答 → ``QuestionAnswer(answers=(), custom=None, answered_by="timeout")``
   —— 与审批闸口的 fail-closed 不同，这里是 **fail-open-ish**：超时不阻塞
   agent，工具返回"用户未回答，请自行决定合理默认值"的软结果，循环继续。

单例装配与 ``backend.services.permission_gate`` 完全同构：
``init_question_gate()`` 在 ``main.py`` lifespan 中调用一次，
``get_question_gate()`` 供路由 / agent 取用；未初始化时返回 ``None``，
调用方按"无人应答"处理（同样不挂起）。

并发模型：sage 后端单事件循环，gate 的 dict 操作均在循环线程内，无需加锁。
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple

logger = logging.getLogger(__name__)

#: 未指定超时时的默认等待秒数（5 分钟，与审批闸口一致）
DEFAULT_QUESTION_TIMEOUT_S = 300.0

#: P2-X（2026-12-17）：定时提问超时后「迟到回答」可补答窗口（秒）。
#: 窗口内用户仍可提交答案（late 分支经 handler 送达）；过期自动清理。
LATE_ANSWER_TTL_S = 300.0
#: 迟到登记表容量上限（防长驻进程无界增长；超限按最早过期淘汰）。
MAX_LATE_ENTRIES = 64

#: 2026-12-27：snooze（用户首次有效操作 → 暂缓自动超时，ZCode 语义）后的
#: 总等待硬上限（秒）。防「点了一下就走开」导致 agent 永久挂起；到上限后
#: 仍按原超时语义收口（fail-open）。
SNOOZE_HARD_CAP_S = 1800.0


#: 迟到回答处理回调：接受返回 True（已送达/入账），拒绝返回 False。
LateAnswerHandler = Callable[["QuestionRequest", "QuestionAnswer"], bool]


class _LateEntry:
    """迟到回答登记条目（req + 过期时间 + handler）。"""

    __slots__ = ("request", "expires_at", "handler")

    def __init__(
        self,
        request: QuestionRequest,
        expires_at: float,
        handler: LateAnswerHandler,
    ) -> None:
        self.request = request
        self.expires_at = expires_at
        self.handler = handler


@dataclass(frozen=True)
class QuestionAnswer:
    """提问应答（不可变）。

    Attributes:
        answers:    用户选中的选项 label 元组（multi_select 时可多项）。
        custom:     "其他"自由文本（可单独提交，也可与选项并存）。
        answered_by: 应答来源——``"gui"`` / ``"timeout"`` / ``"timed_out"``
                     （P2-X 定时提问到期未答，agent 先继续）/ ``"late"``
                     （P2-X 迟到回答 handler 侧）。
    """

    answers: Tuple[str, ...]
    custom: Optional[str]
    answered_by: str


@dataclass(frozen=True)
class QuestionRequest:
    """一次待应答的用户提问（不可变）。

    Attributes:
        request_id:   UUID，前端应答时回传。
        question:     展示给用户的完整问题文本。
        header:       可选的短标签（UI chip，如"输出格式"）。
        options:      选项列表，每项 ``{"label": str, "description": str|None}``。
        multi_select: 是否允许多选。
        created_at:   创建时间（epoch 秒）。
    """

    request_id: str
    question: str
    header: Optional[str]
    options: Tuple[Dict[str, Any], ...]
    multi_select: bool
    created_at: float
    # P2-X（2026-12-17）：定时提问（默认 False 保持旧阻塞契约）。
    timed: bool = False
    timeout_secs: Optional[int] = None
    expires_at: Optional[float] = None
    # 批量澄清进度（plan_preflight，2026-12-26）：0-based 下标 / 总题数。
    batch_index: Optional[int] = None
    batch_total: Optional[int] = None

    def to_dict(self) -> Dict[str, Any]:
        """流事件 / REST 响应共用的 JSON 形态（前端契约，改动需同步前端 agent）。"""
        payload: Dict[str, Any] = {
            "request_id": self.request_id,
            "question": self.question,
            "header": self.header,
            "options": [dict(opt) for opt in self.options],
            "multi_select": self.multi_select,
            "created_at": self.created_at,
        }
        # P2-X：仅定时提问附加定时字段（旧契约逐字不变）。
        if self.timed:
            payload["timed"] = True
            if self.timeout_secs is not None:
                payload["timeout_secs"] = self.timeout_secs
            if self.expires_at is not None:
                payload["expires_at"] = self.expires_at
                # 迟到回答窗口截止（前端流结束后保留对话框 / 重连补判用）。
                payload["late_expires_at"] = (
                    self.expires_at + LATE_ANSWER_TTL_S
                )
        # 2026-12-26：批量澄清进度（可选附加；无批量上下文时载荷逐字不变）。
        if self.batch_index is not None and self.batch_total is not None:
            payload["batch_index"] = self.batch_index
            payload["batch_total"] = self.batch_total
        return payload

    @classmethod
    def create(
        cls,
        question: str,
        options: Sequence[Dict[str, Any]],
        header: Optional[str] = None,
        multi_select: bool = False,
        timed: bool = False,
        timeout_secs: Optional[int] = None,
        batch_index: Optional[int] = None,
        batch_total: Optional[int] = None,
    ) -> QuestionRequest:
        """工厂：生成 UUID + 时间戳，规范化选项。

        防御性规范化（校验层的二道防线）：非字符串 description / header
        一律落为 None——绝不让畸形载荷穿透到前端渲染层炸 UI。
        ``timed``/``timeout_secs``（P2-X）：定时提问；``expires_at`` 按
        ``created_at + timeout_secs`` 预计算供前端倒计时。
        """
        normalized: Tuple[Dict[str, Any], ...] = tuple(
            {
                "label": str(opt.get("label", "")),
                "description": (
                    opt["description"] if isinstance(opt.get("description"), str) else None
                ),
            }
            for opt in options
        )
        now = time.time()
        return cls(
            request_id=str(uuid.uuid4()),
            question=question,
            header=header if isinstance(header, str) else None,
            options=normalized,
            multi_select=bool(multi_select),
            created_at=now,
            timed=bool(timed),
            timeout_secs=(
                timeout_secs
                if isinstance(timeout_secs, int) and not isinstance(timeout_secs, bool)
                else None
            ),
            expires_at=(
                now + timeout_secs
                if timed
                and isinstance(timeout_secs, int)
                and not isinstance(timeout_secs, bool)
                else None
            ),
            batch_index=(
                batch_index
                if isinstance(batch_index, int)
                and not isinstance(batch_index, bool)
                else None
            ),
            batch_total=(
                batch_total
                if isinstance(batch_total, int)
                and not isinstance(batch_total, bool)
                else None
            ),
        )


class UserQuestionGate:
    """挂起 / 解析待应答提问的闸口（ApprovalGate 同构）。

    P2-X（2026-12-17）：定时提问超时后可在 ``LATE_ANSWER_TTL_S`` 窗口内
    补答 —— ``register_late`` 登记 handler，``answer`` 命中 late 表时以
    ``answered_by="late"`` 调用 handler（返回是否接受，单次消费）。
    """

    def __init__(self) -> None:
        self._pending: Dict[str, Tuple[QuestionRequest, asyncio.Future[QuestionAnswer]]] = {}
        # request_id → _LateEntry（req + expires_at 纪元秒 + handler）
        self._late: Dict[str, _LateEntry] = {}
        # 2026-12-27：已 snooze（暂缓自动超时）的挂起 request_id
        self._snoozed: Set[str] = set()

    def _prune_late(self) -> None:
        now = time.time()
        for request_id in [
            rid for rid, entry in self._late.items()
            if entry.expires_at < now
        ]:
            self._late.pop(request_id, None)

    def _register_late_entry(
        self,
        req: QuestionRequest,
        handler: LateAnswerHandler,
        ttl: float = LATE_ANSWER_TTL_S,
    ) -> None:
        """登记迟到回答 handler（内部原子入口；带过期清理 + 容量上限）。"""
        self._prune_late()
        if (
            req.request_id not in self._late
            and len(self._late) >= MAX_LATE_ENTRIES
        ):
            oldest = min(
                self._late.items(), key=lambda kv: kv[1].expires_at
            )[0]
            self._late.pop(oldest, None)
        self._late[req.request_id] = _LateEntry(
            req, time.time() + float(ttl), handler
        )

    def register_late(
        self,
        req: QuestionRequest,
        handler: LateAnswerHandler,
        ttl: float = LATE_ANSWER_TTL_S,
    ) -> None:
        """登记迟到回答 handler（P2-X）：定时提问超时后调用。"""
        self._register_late_entry(req, handler, ttl)

    def late_pending(self) -> List[QuestionRequest]:
        """仍在 TTL 内的迟到可答提问（断线重连补拉用）。"""
        self._prune_late()
        return [entry.request for entry in self._late.values()]

    async def request(
        self,
        req: QuestionRequest,
        timeout: float = DEFAULT_QUESTION_TIMEOUT_S,
        late_handler: Optional[LateAnswerHandler] = None,
    ) -> QuestionAnswer:
        """注册 req 并等待应答；超时返回空应答。

        旧阻塞语义：``answered_by="timeout"``；P2-X 定时提问（``req.timed``）
        超时返回 ``answered_by="timed_out"``（agent 先继续，迟到回答可补答）。
        提供 ``late_handler`` 时在该超时分支同步登记迟到表（与超时判定原子化，
        消除「超时到登记之间 answer 落空」竞态窗口）—— 2026-12-26 起对所有
        提问生效（非 timed 超时同样可迟到补答）。
        调用方（agent 循环）负责在 await 本方法**之前**把 ask_user_question
        事件推入流，否则前端无从知晓该请求。
        """
        loop = asyncio.get_running_loop()
        future: asyncio.Future[QuestionAnswer] = loop.create_future()
        self._pending[req.request_id] = (req, future)
        try:
            answered = await self._wait_for_answer(req.request_id, future, timeout)
            if answered is not None:
                return answered
            answered_by = "timed_out" if req.timed else "timeout"
            logger.info(
                "用户提问超时（%s），返回空应答: request_id=%s",
                answered_by,
                req.request_id,
            )
            if late_handler is not None:
                # 评审 M1：同同步块内登记 —— 用户恰在超时瞬间提交也能命中。
                self._register_late_entry(req, late_handler)
            return QuestionAnswer(
                answers=(), custom=None, answered_by=answered_by
            )
        finally:
            self._pending.pop(req.request_id, None)
            self._snoozed.discard(req.request_id)

    async def _wait_for_answer(
        self,
        request_id: str,
        future: asyncio.Future[QuestionAnswer],
        timeout: float,
    ) -> Optional[QuestionAnswer]:
        """等待应答或超时（2026-12-27 支持 snooze 暂缓超时）。

        - 正常路径：timeout 内 future 完成 → 返回 QuestionAnswer；否则 None（超时）。
        - snooze（ZCode 语义）：越过 timeout 后若已 snooze → 续等，直到应答或
          SNOOZE_HARD_CAP_S 硬上限（防「点了一下就走开」永久挂死）；到上限仍
          无人应答 → None 按原超时语义收口（fail-open）。
        用 asyncio.wait（不取消 future）而非 wait_for —— snooze 后需继续等同一
        future（py3.8 兼容：asyncio.wait 直接接受 future 集合）。
        """
        started = time.monotonic()
        deadline = started + float(timeout)
        hard_deadline = started + max(float(timeout), SNOOZE_HARD_CAP_S)
        while True:
            now = time.monotonic()
            if now < deadline:
                wait_seconds = deadline - now
            elif request_id in self._snoozed:
                wait_seconds = hard_deadline - now
                if wait_seconds <= 0:
                    return None
            else:
                return None
            done, _unfinished = await asyncio.wait({future}, timeout=wait_seconds)
            if future in done:
                return future.result()
            # 醒来仍是超时：循环重判（期间可能被 snooze → 续等；否则收口）

    def snooze(self, request_id: str) -> bool:
        """暂缓该提问的自动超时（2026-12-27，ZCode snooze 语义）。

        仅对仍在挂起等待的请求生效（True）；未知 / 已解析 / 已超时 → False。
        snooze 后 ``request()`` 跳过剩余超时继续等待（受 SNOOZE_HARD_CAP_S 硬上限约束）。
        """
        entry = self._pending.get(request_id)
        if entry is None or entry[1].done():
            return False
        self._snoozed.add(request_id)
        return True

    def answer(
        self,
        request_id: str,
        answers: Sequence[str],
        custom: Optional[str] = None,
    ) -> bool:
        """解析一个挂起的请求（或 TTL 内的迟到回答）。

        Returns:
            True 表示成功解析/迟到 handler 接受；False 表示 id 未知 / 已过期
            / 已解析 / 迟到 handler 拒绝。
        """
        entry = self._pending.get(request_id)
        if entry is not None:
            _req, future = entry
            if future.done():
                return False
            future.set_result(
                QuestionAnswer(
                    answers=tuple(str(a) for a in answers),
                    custom=custom,
                    answered_by="gui",
                )
            )
            return True
        self._prune_late()
        # P2-X：迟到回答分支（单次消费；过期返回 False；handler 瞬时失败
        # 且用户给出非空答案时回滚保留条目，允许重试）。
        late = self._late.pop(request_id, None)
        if late is None:
            return False
        if time.time() > late.expires_at:
            return False
        late_answer = QuestionAnswer(
            answers=tuple(str(a) for a in answers),
            custom=custom,
            answered_by="late",
        )
        try:
            accepted = bool(late.handler(late.request, late_answer))
        except Exception:  # noqa: BLE001 — handler 失败按未接受处理
            logger.debug(
                "迟到回答处理失败 request_id=%s", request_id, exc_info=True
            )
            accepted = False
        if accepted:
            return True
        has_content = any(str(a).strip() for a in answers) or bool(
            isinstance(custom, str) and custom.strip()
        )
        if has_content and time.time() <= late.expires_at:
            # 评审 L1：非空答案 + handler 瞬时失败 → 放回允许重试。
            self._late[request_id] = late
            logger.warning(
                "迟到回答未被接受（保留重试窗口）request_id=%s", request_id
            )
        return False

    def pending(self) -> List[QuestionRequest]:
        """当前所有挂起请求（快照，按注册顺序）。"""
        self._prune_late()
        return [req for req, future in self._pending.values() if not future.done()]

    def get_request(self, request_id: str) -> Optional[QuestionRequest]:
        """按 id 查挂起请求；未知返回 None。"""
        entry = self._pending.get(request_id)
        return entry[0] if entry is not None else None

    def clear(self) -> None:
        """清空所有挂起请求（测试 / 关闭时用）。"""
        self._pending.clear()
        self._late.clear()
        self._snoozed.clear()


# ---------------------------------------------------------------------------
# 单例装配（与 backend.services.permission_gate 相同模式）
# ---------------------------------------------------------------------------

_global_gate: Optional[UserQuestionGate] = None


def init_question_gate() -> UserQuestionGate:
    """初始化全局 gate（main.py lifespan 启动时调用一次）。"""
    global _global_gate
    _global_gate = UserQuestionGate()
    return _global_gate


def get_question_gate() -> Optional[UserQuestionGate]:
    """取全局 gate；未初始化返回 None（调用方按"无人应答"处理）。"""
    return _global_gate


def reset_question_gate() -> None:
    """重置全局 gate（仅供测试隔离使用）。"""
    global _global_gate
    _global_gate = None


__all__ = [
    "QuestionAnswer",
    "QuestionRequest",
    "UserQuestionGate",
    "LateAnswerHandler",
    "DEFAULT_QUESTION_TIMEOUT_S",
    "LATE_ANSWER_TTL_S",
    "MAX_LATE_ENTRIES",
    "SNOOZE_HARD_CAP_S",
    "init_question_gate",
    "get_question_gate",
    "reset_question_gate",
]
