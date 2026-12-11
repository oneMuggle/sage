# ruff: noqa: UP006, UP007, UP035, UP045
"""共享的窄只读工具循环（写作 / 审稿 agentic 模式共用）。

- ``build_evidence_registry``：只注册证据检索所需的最小只读面
  （read_file / list_dir + 网络模式允许时的 web_search / web_fetch）；
  刻意不复用子代理全集（含浏览器写操作与下载工具）。
- ``run_evidence_loop``：``SageAgent(bare=True)`` + ``run_loop`` 事件收口；
  无工作区 / 无 LLM / 构造异常 / 超时 / failed / 无 done / 空内容 /
  空响应占位文案 → ``None``（调用方回退单发）。
- ``workspace_from_sage_path``：从 ``<ws>/.sage/...`` 反推工作区根。
"""
from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any, Callable, Optional

from backend.domain.tool_policy import ToolPolicy

logger = logging.getLogger(__name__)


def build_evidence_registry(
    workspace_path: str, policy: Optional[ToolPolicy] = None
):
    """写作/审稿路径的窄只读工具集（网络工具按网络模式门禁）。"""
    from backend.tools.file_tool import ListDirTool, ReadFileTool
    from backend.tools.network_config import load_network_policy
    from backend.tools.registry import ToolRegistry
    from backend.tools.web_tool import WebFetchTool, WebSearchTool

    base = policy or ToolPolicy(workspace_root=workspace_path)
    registry = ToolRegistry()
    registry.register(ReadFileTool(policy=base, enforce_workspace=True))
    registry.register(ListDirTool(policy=base, enforce_workspace=True))
    network_policy = load_network_policy()
    if network_policy.search_enabled():
        registry.register(WebSearchTool(policy=base))
    if network_policy.fetch_enabled():
        registry.register(WebFetchTool(policy=base, network_policy=network_policy))
    return registry


async def run_evidence_loop(  # noqa: PLR0911 — 失败路径各自早退，语义清晰
    messages,
    *,
    workspace_path: str,
    max_iterations: int,
    timeout: float,
    llm_client: Any = None,
    agent_factory: Optional[Callable[[Any], Any]] = None,
    policy: Optional[ToolPolicy] = None,
) -> Optional[str]:
    """运行只读证据循环并返回 done 正文；任何失败返回 None。"""
    if not (workspace_path or "").strip():
        logger.warning("evidence loop 需要 workspace_path，跳过")
        return None

    answer = ""
    error: Optional[str] = None

    async def _consume(agent) -> None:
        nonlocal answer, error
        async for event in agent.run_loop(messages, max_iterations=max_iterations):
            state = getattr(event, "state", None)
            value = getattr(state, "value", state)
            if value == "done":
                answer = event.content or ""
            elif value == "failed":
                error = getattr(event, "error", None) or "evidence_loop_failed"

    try:
        registry = build_evidence_registry(workspace_path, policy)
        if agent_factory is not None:
            agent = agent_factory(registry)
        else:
            from backend.core.legacy.agent import SageAgent
            from backend.orchestration.llm_factory import build_llm_client_from_settings

            client = llm_client or build_llm_client_from_settings()
            if client is None:
                logger.warning("evidence loop 未配置 LLM，跳过")
                return None
            agent = SageAgent(bare=True)
            agent.tool_registry = registry
            agent.llm_client = client

        await asyncio.wait_for(_consume(agent), timeout=timeout)
    except asyncio.TimeoutError:  # noqa: UP041 — py3.10 下 wait_for 抛 asyncio.TimeoutError
        logger.warning("evidence loop 超时（>%.0fs），回退单发", timeout)
        return None
    except Exception as exc:  # noqa: BLE001 — 构造/循环失败一律回退单发
        logger.warning("evidence loop 失败，回退单发: %s", exc)
        return None

    if error is not None:
        logger.warning("evidence loop 循环失败，回退单发: %s", error)
        return None
    content = (answer or "").strip()
    from backend.chat.empty_response_guard import EMPTY_RESPONSE_FALLBACK_TEXT

    if not content or content == EMPTY_RESPONSE_FALLBACK_TEXT.strip():
        # 空响应守卫耗尽后的占位文案不是正文，必须回退
        return None
    return content


def workspace_from_sage_path(path: Any) -> Optional[str]:
    """从 ``<workspace>/.sage/...`` 向上定位工作区根；找不到返回 None。"""
    try:
        current = Path(path).expanduser().resolve()
    except (OSError, TypeError, ValueError):
        return None
    for candidate in [current, *current.parents]:
        if candidate.name == ".sage":
            return str(candidate.parent)
    return None


__all__ = [
    "build_evidence_registry",
    "run_evidence_loop",
    "workspace_from_sage_path",
]
