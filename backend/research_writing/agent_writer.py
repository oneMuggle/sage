# ruff: noqa: UP006, UP007, UP035, UP045
"""工具循环写作（agentic section writer，可选模式）。

复用子代理基础设施：``SageAgent(bare=True)`` + 只读工具注册表 +
``run_loop`` 事件收口（与 ``backend/tools/agent_tool.py`` 同一范式）。

- 开关：``SAGE_AGENTIC_WRITING``（默认关）；迭代上限
  ``SAGE_AGENTIC_WRITING_MAX_ITERATIONS``（默认 6）；整轮超时
  ``SAGE_AGENTIC_WRITING_TIMEOUT``（默认 180s，``asyncio.wait_for`` 可取消）。
- 工具集：``build_readonly_tool_registry``（read_file/list_dir/web_search/
  web_fetch 等只读工具，按网络模式门禁），``ToolPolicy.workspace_root`` 为
  会话工作区边界。
- 失败语义：无 LLM / 无工作区 / 超时 / 循环失败 / 无 done / 空答案 →
  返回 ``None``，调用方回退现有单发 ``SectionWriter``。
- 成功时复用与单发 writer 相同的引用核验（``verify_section_citations``）。
"""
from __future__ import annotations

import asyncio
import logging
import os
from typing import Any, Callable, Optional

from backend.domain.tool_policy import ToolPolicy
from backend.research_writing.prompts import build_section_writing_messages
from backend.research_writing.section_writer import (
    SectionDraft,
    count_words,
    verify_section_citations,
)

logger = logging.getLogger(__name__)

DEFAULT_MAX_ITERATIONS = 6
DEFAULT_TIMEOUT_S = 180.0

#: 追加在分节写作 user 提示词末尾的工具循环指引。
AGENT_TOOL_GUIDANCE = (
    "\n\n## 工具使用（可选）\n"
    "你可以在本次写作中调用只读工具补充证据：read_file / list_dir（工作区内文件）、"
    "web_search / web_fetch（网络检索，受网络模式门禁）。\n"
    "- 引用只能来自上文「可引用文献」白名单中的 paper_key；"
    "检索到的新证据必须能归因到白名单 key，无法归因时不要编造引用。\n"
    "- 工具探索完成后，最终回复只输出该章节正文（Markdown），"
    "不要输出工具调用记录、解释或致谢。"
)


def _env_flag(name: str) -> bool:
    value = os.environ.get(name, "").strip().lower()
    return value not in ("", "0", "false", "off", "no")


def agentic_enabled() -> bool:
    return _env_flag("SAGE_AGENTIC_WRITING")


def max_iterations() -> int:
    raw = os.environ.get("SAGE_AGENTIC_WRITING_MAX_ITERATIONS", "")
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return DEFAULT_MAX_ITERATIONS
    return value if value > 0 else DEFAULT_MAX_ITERATIONS


def timeout_seconds() -> float:
    raw = os.environ.get("SAGE_AGENTIC_WRITING_TIMEOUT", "")
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return DEFAULT_TIMEOUT_S
    return value if value > 0 else DEFAULT_TIMEOUT_S


def _readonly_registry(workspace_path: str, policy: Optional[ToolPolicy] = None):
    from backend.tools.agent_tool import build_readonly_tool_registry

    base = policy or ToolPolicy(workspace_root=workspace_path)
    return build_readonly_tool_registry(base)


async def write_section_with_tools(  # noqa: PLR0911 — 失败路径各自早退，语义清晰
    brief,
    plan,
    template_section=None,
    papers=(),
    claims=None,
    fulltext_hits=(),
    *,
    workspace_path: str,
    llm_client: Any = None,
    agent_factory: Optional[Callable[[Any], Any]] = None,
    policy: Optional[ToolPolicy] = None,
    max_iterations_override: Optional[int] = None,
    timeout_override: Optional[float] = None,
) -> Optional[SectionDraft]:
    """运行工具循环生成单个章节；任何失败返回 None（调用方回退单发）。"""
    if not (workspace_path or "").strip():
        logger.warning("agentic writer 需要 workspace_path，跳过")
        return None

    messages = build_section_writing_messages(
        brief,
        plan,
        template_section=template_section,
        papers=papers,
        claims=claims,
        fulltext_hits=fulltext_hits,
    )
    messages[-1]["content"] += AGENT_TOOL_GUIDANCE

    registry = _readonly_registry(workspace_path, policy)
    if agent_factory is not None:
        agent = agent_factory(registry)
    else:
        from backend.core.legacy.agent import SageAgent
        from backend.orchestration.llm_factory import build_llm_client_from_settings

        client = llm_client or build_llm_client_from_settings()
        if client is None:
            logger.warning("agentic writer 未配置 LLM，跳过")
            return None
        agent = SageAgent(bare=True)
        agent.tool_registry = registry
        agent.llm_client = client

    iterations = int(max_iterations_override or max_iterations())
    timeout = float(timeout_override or timeout_seconds())

    answer = ""
    error: Optional[str] = None

    async def _consume() -> None:
        nonlocal answer, error
        async for event in agent.run_loop(messages, max_iterations=iterations):
            state = getattr(event, "state", None)
            value = getattr(state, "value", state)
            if value == "done":
                answer = event.content or ""
            elif value == "failed":
                error = getattr(event, "error", None) or "agentic_writing_failed"

    try:
        await asyncio.wait_for(_consume(), timeout=timeout)
    except asyncio.TimeoutError:  # noqa: UP041 — py3.10 下 wait_for 抛 asyncio.TimeoutError
        logger.warning("agentic writer 超时（>%.0fs），回退单发", timeout)
        return None
    except Exception as exc:  # noqa: BLE001 — 循环失败一律回退单发
        logger.warning("agentic writer 失败，回退单发: %s", exc)
        return None

    if error is not None:
        logger.warning("agentic writer 循环失败，回退单发: %s", error)
        return None
    content = (answer or "").strip()
    if not content:
        return None

    requires = (
        template_section.requires_citations if template_section is not None else True
    )
    min_sources = (
        template_section.min_sources if template_section is not None else 1
    )
    verification = verify_section_citations(
        content, plan.source_keys, requires, min_sources
    )
    return SectionDraft(
        content=content,
        word_count=count_words(content),
        verification=verification,
    )


__all__ = [
    "AGENT_TOOL_GUIDANCE",
    "DEFAULT_MAX_ITERATIONS",
    "DEFAULT_TIMEOUT_S",
    "agentic_enabled",
    "max_iterations",
    "timeout_seconds",
    "write_section_with_tools",
]
