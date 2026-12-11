"""压缩摘要 LLM 客户端装配（P2-D：自 chat_session_lifecycle 抽出，行为不变）。

从持久化的 app_settings 装配压缩摘要用的 LLM ``complete`` 回调。抽出为
独立模块，让 ``chat_session_lifecycle`` 保持在 800 行架构棘轮以内；调用方
仍经 ``chat_session_lifecycle._build_compaction_llm_callable`` 名称访问
（测试 patch 目标不变）。
"""

from __future__ import annotations

import logging
from typing import Any, Callable, Optional

from backend.utils.log_safe import safe_log_field

logger = logging.getLogger(__name__)

__all__ = ["build_compaction_llm_callable"]


def build_compaction_llm_callable(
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
                safe_log_field(fallback.get("id")),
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
