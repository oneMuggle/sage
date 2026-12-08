"""Anthropic Messages API Provider 适配器（A2）。

实现 ``ProviderClient`` ABC，直连 Anthropic 原生 ``/v1/messages`` 端点。

设计要点

- **零 SDK 依赖**：只用 ``httpx``，不引入 ``anthropic`` Python 包。
- **消息格式转换**：Anthropic 的 system 消息是顶层 ``system`` 字段，
  工具调用用 content block 而非 tool_calls 数组。
- **Prompt caching（P1-4）**：``system`` 用 content block 数组形态，
  第 1 段（稳定前缀）末尾挂 ``cache_control: {"type": "ephemeral"}``
  显式声明缓存断点；易变段（附件 / 记忆 / 环境快照）不挂断点。
- **认证**：``x-api-key`` + ``anthropic-version`` 头。
- **Usage**：Anthropic 不报告 cache 分片时保持 0；cache_creation_input_tokens
  和 cache_read_input_tokens 存在时映射到 ``cache_write`` / ``cache_read``。
- **流式**：SSE 事件流，事件类型 ``message_start`` / ``content_block_delta``
  / ``message_delta`` / ``message_stop``。
"""

from __future__ import annotations

import json
import logging
from typing import Any, AsyncIterator, Dict, List, Optional, Union

import httpx
from sage_core import Message, Role, ToolCall

from backend.ports.llm import (
    AssistantTurn,
    ModelCapabilities,
    ProviderClient,
    StreamChunk,
    TokenUsage,
)

logger = logging.getLogger(__name__)

# Anthropic stop_reason → 统一词汇
_STOP_REASON_MAP = {
    "end_turn": "stop",
    "max_tokens": "length",
    "tool_use": "tool_calls",
    "stop_sequence": "stop",
}

# Anthropic API 版本（固定到支持 tool use + streaming 的稳定版本）
_ANTHROPIC_VERSION = "2023-06-01"

# Claude 2 只支持纯文本；Claude 3 及之后（含 ``claude-sonnet-4-5`` 这类
# 品牌化别名）全部原生支持 image input。故按「不是 2」判定，而不是枚举
# ``claude-3`` / ``claude-4`` 子串——后者会漏掉别名形态。
_ANTHROPIC_LEGACY_NON_VISION_MARKERS = ("claude-2", "claude-instant")

#: 不支持 prompt caching 的模型标记。Anthropic 的 prompt caching 自
#: claude-3-5-sonnet 起才提供；Claude 3 与 Claude 2 收到 ``cache_control``
#: 会被服务端忽略，故按"命中即跳过"处理。
#: 注意 ``claude-3-5-sonnet`` **不含** ``claude-3-sonnet`` 子串，两者不冲突；
#: 品牌化别名（``claude-sonnet-4-5`` 等）也不命中，缓存保持开启。
_ANTHROPIC_NO_CACHE_MARKERS = (
    "claude-2",
    "claude-instant",
    "claude-3-opus",
    "claude-3-sonnet",
    "claude-3-haiku",
)

#: Anthropic 单请求最多允许 4 个 ``cache_control`` 断点。
_ANTHROPIC_MAX_CACHE_BREAKPOINTS = 4
#: system 稳定段之外的滚动消息断点数。system 1 + messages 2 ≤ 4，
#: 留 1 个余量给 provider 未来的限制变化。
_MAX_MESSAGE_CACHE_BREAKPOINTS = 2


def _supports_prompt_cache(model: str) -> bool:
    """判断该 model 是否支持 Anthropic prompt caching。

    Args:
        model: 模型 id，如 ``"claude-sonnet-4-5"`` / ``"claude-3-5-sonnet"``。

    Returns:
        True: 支持缓存断点；False: 命中旧模型标记，应跳过 ``cache_control``。
    """
    name = (model or "").lower()
    if not name:
        # 模型 id 缺失 → 无法判断能力，保守关闭缓存
        return False
    return not any(marker in name for marker in _ANTHROPIC_NO_CACHE_MARKERS)


def _build_system_prompt(
    system_parts: List[str],
    *,
    enable_cache: bool = True,
) -> Union[str, List[Dict[str, Any]]]:
    """构建 Anthropic ``system`` 字段：稳定前缀挂显式 cache 断点。

    Anthropic 的 ``system`` 支持两种形态——字符串（单段）或 content block
    数组（多段）。多段形态下每段可挂 ``cache_control``，显式声明缓存断点：
    Anthropic 的缓存按**前缀**命中，断点之前的内容逐字节相同即可复用 KV。

    分段约定与 ``backend.chat.history_context`` 的装配顺序一一对应：

    - 第 1 段 = 头部 system（基础系统提示词 + 技能），跨轮稳定 → **挂断点**
    - 后续段 = 易变块（附件上下文 / 记忆 / 环境快照），每轮变化 → 不挂

    易变内容混进断点之前会让整段缓存失效，所以断点只挂在第 1 段末尾。

    Args:
        system_parts: 按消息顺序排列的 system 消息内容
        enable_cache: 是否挂 ``cache_control`` 断点（默认 True）

    Returns:
        无内容 → 空字符串；关闭缓存 → 拼接后的字符串（与旧请求体一致）；
        否则返回 content block 数组。
    """
    parts = [str(part) for part in system_parts if part]
    if not parts:
        return ""
    if not enable_cache:
        return "\n\n".join(parts)

    blocks: List[Dict[str, Any]] = []
    for index, part in enumerate(parts):
        block: Dict[str, Any] = {"type": "text", "text": part}
        if index == 0:
            # 稳定前缀末尾挂断点：Anthropic 按前缀命中，此处之后的内容
            # （易变块）不会污染这一段缓存。
            block["cache_control"] = {"type": "ephemeral"}
        blocks.append(block)
    return blocks


def _attach_cache_control(message: Dict[str, Any]) -> bool:
    """把 ``cache_control`` 挂到消息最后一个 content block（原地修改）。

    字符串 content 先转成单 block 数组——Anthropic 只认 block 上的断点。
    没有可标记内容时返回 False（调用方不计入断点预算）。
    """
    content = message.get("content")
    if isinstance(content, str):
        if not content:
            return False
        message["content"] = [
            {"type": "text", "text": content, "cache_control": {"type": "ephemeral"}}
        ]
        return True
    if isinstance(content, list) and content:
        last = content[-1]
        if not isinstance(last, dict):
            return False
        marked = dict(last)
        marked["cache_control"] = {"type": "ephemeral"}
        message["content"] = content[:-1] + [marked]
        return True
    return False


def _mark_message_cache_breakpoints(
    api_messages: List[Dict[str, Any]],
    *,
    max_breakpoints: int = _MAX_MESSAGE_CACHE_BREAKPOINTS,
) -> None:
    """给最近若干条 user 角色消息挂 ``cache_control``（原地修改）。

    Anthropic 只缓存显式断点之前的前缀；system 断点之后的对话历史若不
    标记，长会话每轮都要重新编码全部 messages。这里从尾部向前找 user 轮
    （tool 结果在 Anthropic wire 上也是 user 角色），把断点挂在其最后一个
    content block 上——下一次请求新增的 assistant/tool 消息即可复用这段
    前缀缓存。

    只标记 user 角色：assistant 消息（尤其带 thinking 的）在不同请求间的
    重放形状更易漂移，不适合作为跨请求前缀锚点。
    """
    marked = 0
    for index in range(len(api_messages) - 1, -1, -1):
        if marked >= max_breakpoints:
            break
        message = api_messages[index]
        if message.get("role") != "user":
            continue
        if _attach_cache_control(message):
            marked += 1


def model_capabilities(model: str) -> ModelCapabilities:
    """推断 Anthropic 模型的能力（纯函数，不构造 HTTP 客户端）。

    Args:
        model: 模型 id，如 ``"claude-sonnet-4-5"`` / ``"claude-3-5-sonnet"``。

    Returns:
        ModelCapabilities：``vision`` 为启发式判定，非厂商权威声明。
    """
    lower = (model or "").lower()
    is_claude = "claude" in lower
    is_legacy = any(marker in lower for marker in _ANTHROPIC_LEGACY_NON_VISION_MARKERS)
    vision = is_claude and not is_legacy
    reasoning = "claude-3-7" in lower or "claude-4" in lower
    return ModelCapabilities(
        tools=True,
        vision=vision,
        vision_known=is_claude,
        streaming=True,
        parallel_tool_calls=True,
        reasoning=reasoning,
    )


class AnthropicProvider(ProviderClient):
    """Anthropic Messages API provider。

    Args:
        base_url: API 基础 URL（默认 ``https://api.anthropic.com``）。
        api_key:  API key（x-api-key 头）。
        timeout:  请求超时秒数（默认 120）。
    """

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        timeout: float = 120.0,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._client = httpx.AsyncClient(
            base_url=self._base_url,
            headers=self._build_headers(api_key),
            timeout=timeout,
        )

    @staticmethod
    def _build_headers(api_key: str) -> Dict[str, str]:
        return {
            "Content-Type": "application/json",
            "x-api-key": api_key,
            "anthropic-version": _ANTHROPIC_VERSION,
        }

    # ------------------------------------------------------------------ #
    # ProviderClient 抽象方法实现
    # ------------------------------------------------------------------ #

    async def complete(
        self,
        *,
        model: str,
        messages: List[Message],
        tools: Optional[List[Dict[str, Any]]] = None,
        tool_choice: Optional[Union[str, Dict[str, Any]]] = None,
        **settings: Any,
    ) -> AssistantTurn:
        body = self._build_body(
            model=model, messages=messages, tools=tools, tool_choice=tool_choice, **settings
        )
        response = await self._client.post("/v1/messages", json=body)
        response.raise_for_status()
        data = response.json()
        return self._parse_response(data)

    async def stream(
        self,
        *,
        model: str,
        messages: List[Message],
        tools: Optional[List[Dict[str, Any]]] = None,
        tool_choice: Optional[Union[str, Dict[str, Any]]] = None,
        **settings: Any,
    ) -> AsyncIterator[StreamChunk]:
        body = self._build_body(
            model=model, messages=messages, tools=tools, tool_choice=tool_choice, **settings
        )
        async with self._client.stream("POST", "/v1/messages", json=body) as response:
            response.raise_for_status()
            async for chunk in self._iter_sse(response):
                yield chunk

    def capabilities(self, model: str) -> ModelCapabilities:
        return model_capabilities(model)

    async def aclose(self) -> None:
        await self._client.aclose()

    # ------------------------------------------------------------------ #
    # 内部辅助
    # ------------------------------------------------------------------ #

    def _build_body(
        self,
        *,
        model: str,
        messages: List[Message],
        tools: Optional[List[Dict[str, Any]]],
        tool_choice: Optional[Union[str, Dict[str, Any]]],
        **settings: Any,
    ) -> Dict[str, Any]:
        # 分离 system 消息（Anthropic 用顶层字段）
        # P1-4: 收集**全部** system 消息而非只留最后一条——标准装配会依次
        # 产出「头部 system（稳定）+ 附件 system + trailing_system（易变）」，
        # 只留最后一条会把基础系统提示词整段丢掉。
        system_parts: List[str] = []
        api_messages: List[Dict[str, Any]] = []
        for msg in messages:
            role = msg.role.value if isinstance(msg.role, Role) else str(msg.role)
            if role == "system":
                if msg.content:
                    system_parts.append(str(msg.content))
                continue
            api_messages.append(_serialize_message(msg))

        body: Dict[str, Any] = {
            "model": model,
            "max_tokens": settings.get("max_tokens", 4096),
            "messages": api_messages,
        }
        # P1-4: 稳定前缀挂显式 cache 断点。设置项 ``cache_system_prompt``
        # 可显式关闭（False）或强制开启（True）；缺省按模型能力自动判定。
        cache_override = settings.get("cache_system_prompt")
        if cache_override is None:
            enable_cache = _supports_prompt_cache(model)
        else:
            enable_cache = bool(cache_override)
        system_field = _build_system_prompt(system_parts, enable_cache=enable_cache)
        if system_field:
            body["system"] = system_field
        # P0: system 断点之外的滚动消息断点。只缓存 system 会让长会话的
        # messages 前缀每轮重写；给最近 1–2 个 user 轮挂断点即可复用历史。
        if enable_cache:
            _mark_message_cache_breakpoints(api_messages)
        if "temperature" in settings:
            body["temperature"] = settings["temperature"]
        if "top_p" in settings:
            body["top_p"] = settings["top_p"]
        # 推理参数（extended thinking）
        if "thinking_budget" in settings:
            body["thinking"] = {
                "type": "enabled",
                "budget_tokens": settings["thinking_budget"],
            }
        # 工具
        if tools:
            body["tools"] = [_convert_tool_schema(t) for t in tools]
            if tool_choice is not None:
                body["tool_choice"] = _convert_tool_choice(tool_choice)
        return body

    def _parse_response(self, data: Dict[str, Any]) -> AssistantTurn:
        text_parts: List[str] = []
        tool_calls: List[ToolCall] = []
        reasoning_parts: List[str] = []

        for block in data.get("content", []):
            block_type = block.get("type")
            if block_type == "text":
                text_parts.append(block.get("text", ""))
            elif block_type == "tool_use":
                tool_calls.append(
                    ToolCall(
                        name=block.get("name", ""),
                        args=block.get("input", {}),
                        id=block.get("id"),
                    )
                )
            elif block_type == "thinking":
                reasoning_parts.append(block.get("thinking", ""))

        text = "".join(text_parts) or None
        reasoning = "".join(reasoning_parts) or None
        raw_reason = data.get("stop_reason", "")
        finish_reason = _STOP_REASON_MAP.get(raw_reason, raw_reason or None)
        usage = _parse_usage(data.get("usage"))

        return AssistantTurn(
            text=text,
            tool_calls=tool_calls,
            finish_reason=finish_reason,
            reasoning=reasoning,
            model=data.get("model", ""),
            usage=usage,
            raw=data,
        )

    async def _iter_sse(self, response: httpx.Response) -> AsyncIterator[StreamChunk]:
        """解析 Anthropic 风格 SSE 事件流。"""
        buf = b""
        usage_data: Optional[Dict[str, Any]] = None
        model_name: str = ""
        stop_reason: Optional[str] = None

        async for raw_chunk in response.aiter_bytes():
            buf += raw_chunk
            while b"\n\n" in buf:
                event_bytes, buf = buf.split(b"\n\n", 1)
                event_text = event_bytes.decode("utf-8", errors="replace")
                event_type: Optional[str] = None
                data_payload: Optional[str] = None
                for line in event_text.splitlines():
                    if line.startswith("event:"):
                        event_type = line[len("event:"):].strip()
                    elif line.startswith("data:"):
                        data_payload = line[len("data:"):].strip()
                if event_type is None or data_payload is None:
                    continue
                try:
                    data_obj = json.loads(data_payload)
                except json.JSONDecodeError:
                    continue

                if event_type == "message_start":
                    msg = data_obj.get("message", {})
                    model_name = msg.get("model", "")
                    usage_data = msg.get("usage")
                elif event_type == "content_block_delta":
                    delta = data_obj.get("delta", {})
                    delta_type = delta.get("type")
                    if delta_type == "text_delta":
                        yield StreamChunk(text_delta=delta.get("text"))
                    elif delta_type == "thinking_delta":
                        yield StreamChunk(reasoning_delta=delta.get("thinking"))
                elif event_type == "message_delta":
                    delta = data_obj.get("delta", {})
                    stop_reason = delta.get("stop_reason")
                    final_usage = data_obj.get("usage")
                    if final_usage and usage_data:
                        usage_data = {**usage_data, **final_usage}
                elif event_type == "message_stop":
                    usage = _parse_usage(usage_data)
                    yield StreamChunk(
                        turn=AssistantTurn(
                            finish_reason=_STOP_REASON_MAP.get(
                                stop_reason or "", stop_reason
                            ),
                            model=model_name,
                            usage=usage,
                            raw=data_obj,
                        )
                    )


# ============================================================================
# 模块级辅助
# ============================================================================


def _serialize_message(msg: Message) -> Dict[str, Any]:
    """``domain.Message`` → Anthropic 风格 dict。

    Anthropic 与 OpenAI 的关键差异：

    - tool call 结果：role 为 ``user``，content 为 tool_result block 数组
    - assistant tool_calls：content 为 tool_use block 数组
    """
    role = msg.role.value if isinstance(msg.role, Role) else str(msg.role)

    # 工具结果消息（tool_call_id 存在）
    if role == "tool" or msg.tool_call_id is not None:
        return {
            "role": "user",
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": msg.tool_call_id or "",
                    "content": msg.content,
                }
            ],
        }

    # assistant 带工具调用
    if role == "assistant" and msg.tool_calls:
        content_blocks: List[Dict[str, Any]] = []
        if msg.content:
            content_blocks.append({"type": "text", "text": msg.content})
        for tc in msg.tool_calls:
            content_blocks.append(
                {
                    "type": "tool_use",
                    "id": tc.id or "",
                    "name": tc.name,
                    "input": tc.args,
                }
            )
        return {"role": "assistant", "content": content_blocks}

    # 普通消息
    return {"role": role, "content": msg.content}


def _convert_tool_schema(tool: Dict[str, Any]) -> Dict[str, Any]:
    """OpenAI 风格 tool schema → Anthropic 风格。

    OpenAI: ``{"type": "function", "function": {"name": ..., "parameters": ...}}``
    Anthropic: ``{"name": ..., "description": ..., "input_schema": ...}``
    """
    fn = tool.get("function", tool)
    return {
        "name": fn.get("name", ""),
        "description": fn.get("description", ""),
        "input_schema": fn.get("parameters", {"type": "object", "properties": {}}),
    }


def _convert_tool_choice(choice: Union[str, Dict[str, Any]]) -> Dict[str, Any]:
    """OpenAI tool_choice → Anthropic tool_choice。"""
    if isinstance(choice, str):
        if choice == "auto":
            return {"type": "auto"}
        if choice == "required":
            return {"type": "any"}
        if choice == "none":
            return {"type": "none"}
        return {"type": "auto"}
    if isinstance(choice, dict) and "name" in choice:
        return {"type": "tool", "name": choice["name"]}
    return {"type": "auto"}


def _parse_usage(raw: Optional[Dict[str, Any]]) -> Optional[TokenUsage]:
    """Anthropic usage → TokenUsage。

    Anthropic 字段：input_tokens / output_tokens /
    cache_creation_input_tokens（→ cache_write）/
    cache_read_input_tokens（→ cache_read）。
    """
    if not raw:
        return None
    return TokenUsage(
        input=raw.get("input_tokens", 0),
        output=raw.get("output_tokens", 0),
        cache_write=raw.get("cache_creation_input_tokens", 0),
        cache_read=raw.get("cache_read_input_tokens", 0),
    )
