# ruff: noqa: UP006, UP007, UP035 — release/win7 Python 3.8 兼容
"""G15 目标收尾回合 —— tool-less 的交付收尾总结。

目标完成/待验收时，在确定性交付摘要（``_build_delivery_summary``）之上由
无工具的 LLM 调用生成一段人读的收尾总结，追加为 ``### 收尾总结（LLM）`` 节。

设计约束（与 ``goal_verifier`` 同风格）：

- **fail-open** —— 没有可用端点 / 调用失败 / 超时 / 输出为空时一律返回
  None，调用方保留纯确定性摘要；收尾总结绝不影响完成判定与状态迁移。
- **独立预算** —— 收尾总结用自己的 ``WRAPUP_MAX_TOKENS``，不吃目标执行预算。
"""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import replace
from typing import Any, Optional

from backend.domain.autonomous_goals import Goal
from backend.services.checkpoint_manager import CheckpointReport

logger = logging.getLogger(__name__)

#: 收尾总结独立 token 预算 —— 与目标执行预算、verifier 预算都解耦。
WRAPUP_MAX_TOKENS = 512

#: 收尾总结调用超时（秒）；超时按失败处理（fail-open）。
WRAPUP_TIMEOUT_SECONDS = 60.0

#: 收尾总结输出的字符上限。
WRAPUP_MAX_CHARS = 600

#: 交付摘要整体字符上限（与 ``_build_delivery_summary`` 的 ``[:4000]`` 一致）。
DELIVERY_SUMMARY_LIMIT = 4000

#: 收尾总结节的标题（``append_wrapup`` 生成）。
WRAPUP_SECTION_TITLE = "### 收尾总结（LLM）"

_FENCE_RE = re.compile(r"^```[a-zA-Z0-9]*\s*|\s*```$")


def _clip(value: Any, limit: int) -> str:
    """把文本压成单行、限长的一段。"""
    text = "" if value is None else str(value)
    text = text.strip().replace("\n", " ")
    if len(text) > limit:
        return text[:limit] + "…"
    return text


def _clean_wrapup(raw: Optional[str]) -> str:
    """清理 LLM 输出：去代码围栏、压空白、限长。"""
    text = (raw or "").strip()
    text = _FENCE_RE.sub("", text).strip()
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    if len(text) > WRAPUP_MAX_CHARS:
        text = text[:WRAPUP_MAX_CHARS].rstrip() + "…"
    return text


def build_wrapup_prompt(
    goal: Goal,
    checkpoint_report: CheckpointReport,
    base_summary: str,
) -> str:
    """构造收尾总结 prompt —— 只给目标信息与确定性证据摘要。"""
    checkpoints_lines = []
    for cp in goal.checkpoints[:20]:
        mark = "通过" if cp.verified else "未通过"
        checkpoints_lines.append(f"- [{mark}] {_clip(cp.description, 120)}")
    if not checkpoints_lines:
        checkpoints_lines.append("- （该目标没有配置检查点）")

    rounds_lines = []
    for record in goal.rounds[-3:]:
        rounds_lines.append(
            f"- 第 {record.round_number} 轮：任务成功 "
            f"{record.tasks_succeeded}/{record.tasks_executed}"
        )
    if not rounds_lines:
        rounds_lines.append("- （尚无历史轮次）")

    contract = getattr(goal, "contract", None)
    contract_line = ""
    if contract is not None:
        contract_line = (
            f"- 停止条件：{_clip(getattr(contract, 'stop_when', ''), 200)}\n"
            f"- 验收标准：{_clip(getattr(contract, 'verification', ''), 200)}\n"
        )

    return f"""你是一名执行助理。一个自主目标刚刚完成，请为验收人写一段简短的收尾总结。

## 目标
- 名称：{_clip(goal.name, 120)}
- 描述：{_clip(goal.description, 600)}
{contract_line}- 共执行 {goal.current_round} 轮，消耗 {goal.total_tokens_used} tokens
- 检查点完成度：{checkpoint_report.progress_percentage:.1f}%（通过 {checkpoint_report.passed}/{checkpoint_report.total}）

## 检查点
{chr(10).join(checkpoints_lines)}

## 最近轮次
{chr(10).join(rounds_lines)}

## 确定性交付摘要
{_clip(base_summary, 1500)}

## 要求
1. 用不超过 200 字的简体中文说明：目标达成了什么、关键产出是什么、验收时建议关注什么。
2. 只依据上面给出的证据，不要编造未出现的结果或文件。
3. 输出纯文本一段话，不要 markdown 标题、不要列表符号、不要代码块。"""


def append_wrapup(base_summary: str, narrative: Optional[str]) -> str:
    """把收尾总结追加进确定性交付摘要（整体不超过 ``DELIVERY_SUMMARY_LIMIT``）。

    ``narrative`` 为空时原样返回确定性摘要。超出上限时给收尾总结节预留
    空间（截掉确定性摘要尾部），保证 LLM 总结不会因截断被吞掉。
    """
    base = (base_summary or "").strip()
    text = (narrative or "").strip()
    if not text:
        return base[:DELIVERY_SUMMARY_LIMIT]
    section = f"{WRAPUP_SECTION_TITLE}\n{text}"
    if not base:
        return section[:DELIVERY_SUMMARY_LIMIT]
    room = DELIVERY_SUMMARY_LIMIT - len(section) - 2
    if room <= 0:
        return section[:DELIVERY_SUMMARY_LIMIT]
    base = base[:room].rstrip()
    return f"{base}\n\n{section}"[:DELIVERY_SUMMARY_LIMIT]


class GoalWrapup:
    """tool-less 收尾总结生成器（任何失败 fail-open 返回 None）。"""

    def __init__(
        self,
        llm_client: Optional[Any] = None,
        max_tokens: int = WRAPUP_MAX_TOKENS,
        timeout_seconds: float = WRAPUP_TIMEOUT_SECONDS,
    ) -> None:
        self._llm_client = llm_client
        self._max_tokens = max_tokens
        self._timeout_seconds = timeout_seconds

    async def summarize(
        self,
        goal: Goal,
        checkpoint_report: CheckpointReport,
        base_summary: str,
    ) -> Optional[str]:
        """生成收尾总结；无端点 / 失败 / 超时 / 空文本一律返回 None。"""
        client = (
            self._llm_client
            if self._llm_client is not None
            else self._build_client()
        )
        if client is None:
            logger.debug("GoalWrapup: 没有可用 LLM 端点，跳过收尾总结")
            return None
        prompt = build_wrapup_prompt(goal, checkpoint_report, base_summary)
        try:
            raw = await asyncio.wait_for(
                self._complete(prompt, client),
                timeout=self._timeout_seconds,
            )
        except Exception as exc:  # noqa: BLE001 — 收尾总结失败绝不影响收口
            logger.info("GoalWrapup: 收尾总结生成失败，保留确定性摘要: %s", exc)
            return None
        narrative = _clean_wrapup(raw)
        if not narrative:
            return None
        return narrative

    async def _complete(self, prompt: str, client: Any) -> Optional[str]:
        """调用 LLM；注入客户端失败返回 None；默认客户端失败退兜底一次。"""
        from backend.orchestration.llm_factory import complete_utility

        try:
            return await complete_utility(
                prompt,
                task_type="general",
                llm_client=client,
            )
        except Exception as exc:  # noqa: BLE001 — 失败退回普通客户端
            logger.info("GoalWrapup: 收尾总结调用失败: %s", exc)
            if self._llm_client is not None:
                return None

        try:
            return await complete_utility(prompt, task_type="general")
        except Exception as exc:  # noqa: BLE001 — 两次都失败就放弃
            logger.info("GoalWrapup: 收尾总结兜底调用也失败: %s", exc)
            return None

    def _build_client(self) -> Optional[Any]:
        """构建收尾总结专用客户端 —— 独立 max_tokens，不吃目标执行预算。"""
        from backend.orchestration.llm_factory import build_utility_llm_client

        client = build_utility_llm_client(task_type="general")
        if client is None:
            return None
        config = getattr(client, "config", None)
        if config is None:
            return client
        try:
            client.config = replace(config, max_tokens=self._max_tokens)
        except (TypeError, ValueError) as exc:
            logger.warning(
                "GoalWrapup: 无法覆盖 max_tokens，沿用默认预算: %s", exc
            )
        return client
