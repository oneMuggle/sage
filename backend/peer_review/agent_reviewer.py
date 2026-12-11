# ruff: noqa: UP006, UP007, UP035, UP045
"""审稿人 agent 化（可选模式）。

复用共享窄只读证据循环（``backend.services.readonly_loop``）：审稿人可
按需读取工作区文件或检索网络核对事实；失败/超时返回 ``None``，
``run_reviewer`` 自动回落单发互盲审稿。

- 开关：``SAGE_AGENTIC_REVIEW``（默认关）；迭代上限
  ``SAGE_AGENTIC_REVIEW_MAX_ITERATIONS``（默认 6）；整轮超时
  ``SAGE_AGENTIC_REVIEW_TIMEOUT``（默认 90s）。
- 互盲语义不变：每个审稿人独立循环、独立输出；仅共享既有证据摘录
  （渲染在 prompt 内）。
"""
from __future__ import annotations

import logging
import os
from typing import Any, Callable, Optional

from backend.services.readonly_loop import run_evidence_loop

logger = logging.getLogger(__name__)

DEFAULT_MAX_ITERATIONS = 6
DEFAULT_TIMEOUT_S = 90.0

#: 工具循环审稿的通用 system 提示（角色细则来自渲染后的评审 prompt）。
AGENT_REVIEWER_SYSTEM = (
    "你是一位严谨的学术审稿人，正在使用只读工具核对论文中的事实与引用。"
    "可用工具：read_file / list_dir（工作区文件）、web_search / web_fetch"
    "（网络检索，受网络模式门禁）。核对完成后，严格按用户消息中的输出格式"
    "给出审稿意见；不要输出工具调用记录或额外解释。"
)


def _env_flag(name: str) -> bool:
    value = os.environ.get(name, "").strip().lower()
    return value not in ("", "0", "false", "off", "no")


def agentic_enabled() -> bool:
    return _env_flag("SAGE_AGENTIC_REVIEW")


def max_iterations() -> int:
    raw = os.environ.get("SAGE_AGENTIC_REVIEW_MAX_ITERATIONS", "")
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return DEFAULT_MAX_ITERATIONS
    return value if value > 0 else DEFAULT_MAX_ITERATIONS


def timeout_seconds() -> float:
    raw = os.environ.get("SAGE_AGENTIC_REVIEW_TIMEOUT", "")
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return DEFAULT_TIMEOUT_S
    return value if value > 0 else DEFAULT_TIMEOUT_S


async def review_with_tools(
    role: Any,
    prompt: str,
    *,
    workspace_path: str,
    llm_client: Any = None,
    agent_factory: Optional[Callable[[Any], Any]] = None,
    max_iterations_override: Optional[int] = None,
    timeout_override: Optional[float] = None,
) -> Optional[str]:
    """工具循环审稿：返回评审原文；任何失败返回 None（调用方回落单发）。"""
    if not (workspace_path or "").strip():
        logger.warning(
            "agentic reviewer(%s) 需要 workspace_path，跳过",
            getattr(role, "value", role),
        )
        return None

    messages = [
        {"role": "system", "content": AGENT_REVIEWER_SYSTEM},
        {"role": "user", "content": prompt},
    ]
    iterations = (
        int(max_iterations_override)
        if max_iterations_override is not None
        else max_iterations()
    )
    timeout = (
        float(timeout_override)
        if timeout_override is not None
        else timeout_seconds()
    )
    return await run_evidence_loop(
        messages,
        workspace_path=workspace_path,
        max_iterations=iterations,
        timeout=timeout,
        llm_client=llm_client,
        agent_factory=agent_factory,
    )


__all__ = [
    "AGENT_REVIEWER_SYSTEM",
    "DEFAULT_MAX_ITERATIONS",
    "DEFAULT_TIMEOUT_S",
    "agentic_enabled",
    "max_iterations",
    "review_with_tools",
    "timeout_seconds",
]
