"""legacy /chat/stream 与记忆子系统的接线（2026-12-10 P0）。

从 ``chat_session_lifecycle.py`` 抽出，避免该文件突破 800 行架构红线：
- ``record_legacy_working_memory``：一轮对话写入 WorkingMemory，超阈值压缩；
- ``record_session_summary``：聊天压缩摘要写入 session_summaries。

两函数均为 best-effort：异常只 warning，不影响聊天/压缩主流程。
"""
from __future__ import annotations

import logging
from typing import Optional

from backend.data.session_repo import MessageRepository
from backend.memory import get_memory_manager
from backend.memory.summary import READY as _SUMMARY_READY

logger = logging.getLogger(__name__)

#: 工作记忆压缩阈值（token）—— 与 MemoryAdapter.compress 的 3000 口径一致。
WORKING_COMPRESS_THRESHOLD_TOKENS = 3000


def _safe_field(value: object, max_length: int = 64) -> str:
    """日志字段消毒（换行/控制字符截断）—— 与 lifecycle 的同名工具同口径。"""
    s = str(value)
    s = "".join(c for c in s if c.isprintable() or c == " ")
    return s[:max_length]


async def record_legacy_working_memory(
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
        # 重新生成/重试：尾部已是同一 user+assistant 对时跳过，避免重复写入
        # 挤占工作记忆容量（WorkingMemory.add 本身不做去重）。
        try:
            tail = mm.working.get_context(session_id, limit=2) or []
        except Exception:  # noqa: BLE001 — 去重探测失败按未命中处理
            tail = []
        if (
            len(tail) >= 2
            and tail[-2].get("role") == "user"
            and tail[-1].get("role") == "assistant"
            and tail[-2].get("content") == user_text
            and tail[-1].get("content") == assistant_text
        ):
            return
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
        if (
            mm.working.total_tokens_for(session_id)
            > WORKING_COMPRESS_THRESHOLD_TOKENS
        ):
            await mm.consolidate(session_id)
    except Exception as exc:  # noqa: BLE001 — 记忆写入不得影响聊天
        logger.warning(f"[REQ {request_id}] legacy 工作记忆写入失败(忽略): {exc}")


def record_session_summary(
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
            _safe_field(session_id),
            exc,
        )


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
        await record_legacy_working_memory(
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
