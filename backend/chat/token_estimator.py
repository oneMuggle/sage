"""统一 token 估算入口 (M3，上下文管理优化方案)。

替代此前分散在各模块的内联启发式（``backend.memory.working.estimate_tokens``、
``backend.core.legacy.context_first_aid._estimate_text_tokens`` 等），
提供校准后的中英混合估算，误差从 ±30% 降到 ±10%。

校准依据：
- 中文：实测 OpenAI cl100k_base 约 0.6–0.8 tok/汉字，取 0.7
- 英文：实测约 3.5 字符/tok（含空格/标点），取 1/3.5

当 ``precise=True`` 时委托给 tiktoken（若可用），精度 ±2%；
tiktoken 未安装时 graceful fallback 到启发式，不抛错。
"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)

#: 中文每字 token 系数（cl100k_base 校准）
_CJK_TOKENS_PER_CHAR = 0.7
#: 非中文每 token 字符数（cl100k_base 校准）
_CHARS_PER_TOKEN = 3.5

#: 单张图片/视频块的固定 token 估算。各系模型实际在 765~1600 之间，
#: 取中位粗估 —— 与 ``context_breakdown._IMAGE_PART_TOKENS`` 口径一致。
#: 媒体块的 base64 文本不计入启发式估算（否则会严重高估）。
MEDIA_PART_TOKENS = 1000

#: 媒体块类型白名单（OpenAI image_url / Anthropic image / 通用 video）
_MEDIA_PART_TYPES = frozenset(("image", "image_url", "input_image", "video"))

_encoder = None
_encoder_tried = False


def _get_encoder():
    """惰性加载 tiktoken encoder，首次失败后不再重试。"""
    global _encoder, _encoder_tried
    if _encoder is not None:
        return _encoder
    if _encoder_tried:
        return None
    _encoder_tried = True
    try:
        import tiktoken

        _encoder = tiktoken.get_encoding("cl100k_base")
        logger.info("tiktoken cl100k_base encoder loaded for precise token estimation")
    except ImportError:
        logger.debug("tiktoken not installed, precise estimation unavailable")
    except Exception as exc:
        logger.warning("tiktoken encoder load failed: %s", exc)
    return _encoder


def estimate_tokens(text: str, *, precise: bool = False) -> int:
    """估算文本 token 数（全系统唯一入口）。

    Args:
        text: 输入文本
        precise: True 时用 tiktoken（±2%，需安装），否则用校准启发式（±10%）

    Returns:
        估算 token 数（非负整数）
    """
    if not text:
        return 0
    if precise:
        enc = _get_encoder()
        if enc is not None:
            return len(enc.encode(text))
        # tiktoken 不可用，降级到启发式
    return _calibrated_heuristic(text)


def _calibrated_heuristic(text: str) -> int:
    """校准后的中英混合启发式（±10%）。

    中文按 0.7 tok/字，英文按 3.5 字符/tok。
    """
    cjk = sum(1 for c in text if "一" <= c <= "鿿")
    other = len(text) - cjk
    return max(1, int(cjk * _CJK_TOKENS_PER_CHAR + other / _CHARS_PER_TOKEN))


def _extract_reasoning(msg) -> str:
    """提取 reasoning / thinking 内容。

    支持两种格式：
    - Claude: msg.content 是 list，其中 type="thinking" 或 type="reasoning" 块
    - OpenAI: msg.reasoning 字段

    Args:
        msg: 消息（dict 或对象）

    Returns:
        reasoning 文本，若无则返回空字符串
    """
    content = msg.get("content") if isinstance(msg, dict) else getattr(msg, "content", None)
    # Claude: content 是 list，其中 thinking/reasoning 块
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict):
                block_type = block.get("type", "")
                if block_type in ("thinking", "reasoning"):
                    text = block.get("thinking", "") or block.get("text", "")
                    if text:
                        parts.append(str(text))
        return "\n".join(parts)
    # OpenAI: reasoning 字段
    reasoning = msg.get("reasoning") if isinstance(msg, dict) else getattr(msg, "reasoning", None)
    if reasoning:
        return str(reasoning)
    return ""


def _content_text(msg, *, exclude_reasoning: bool = False) -> str:
    """提取 content 文本。

    Args:
        msg: 消息（dict 或对象）
        exclude_reasoning: 是否排除 reasoning 块（当 reasoning 单独估算时）

    Returns:
        content 文本
    """
    content = msg.get("content") if isinstance(msg, dict) else getattr(msg, "content", None)
    if not content:
        return ""
    # content 是 list（多模态或带 reasoning）
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict):
                block_type = block.get("type", "")
                # 排除 reasoning 块（当需要单独估算时）
                if exclude_reasoning and block_type in ("thinking", "reasoning"):
                    continue
                # 文本块
                if block_type == "text" or "text" in block:
                    text = block.get("text", "")
                    if text:
                        parts.append(str(text))
            elif isinstance(block, str):
                parts.append(block)
        return "\n".join(parts)
    # content 是字符串
    return str(content)


def _tool_calls_text(tool_calls) -> str:
    """把 tool_calls 归一成可估算的文本。

    dict 消息里 tool_calls 通常是 list[dict]；``session_repo.Message``
    对象里是已序列化好的 JSON 字符串。
    """
    if not tool_calls:
        return ""
    if isinstance(tool_calls, str):
        return tool_calls
    import json

    return json.dumps(tool_calls, ensure_ascii=False, default=str)


def _media_tokens(msg) -> int:
    """统计消息内媒体块（图片/视频）的固定 token 开销。

    启发式把 ``content`` 列表里的文本块拼接后按字符估算 —— 媒体块的
    base64 负载既不是自然语言、体积又巨大，必须按块数固定计价，否则
    含图消息会被严重低估（v7 P0-3）。
    """
    content = msg.get("content") if isinstance(msg, dict) else getattr(msg, "content", None)
    if not isinstance(content, list):
        return 0
    count = 0
    for part in content:
        if isinstance(part, dict) and part.get("type") in _MEDIA_PART_TYPES:
            count += 1
    return count * MEDIA_PART_TOKENS


def estimate_tools_tokens(tools) -> int:
    """估算工具 schema 列表进入请求的 token 成本。

    工具定义（名字/描述/JSON Schema）随每个请求发送，但此前没有任何
    预算计入——工具越多（尤其 MCP），压缩触发越偏晚。整包 JSON 序列化
    后按统一启发式估算（v7 P0-3）。
    """
    if not tools:
        return 0
    import json

    return estimate_tokens(json.dumps(list(tools), ensure_ascii=False, default=str))


def estimate_agent_tools_tokens(agent) -> int:
    """估算 agent 工具 schema 开销；失败降级为 0，不阻塞聊天主链。

    ``agent.get_available_tools()`` 可能触发 MCP/插件侧延迟初始化，
    生产路径上任何异常都不应让整轮聊天失败——预算按无工具处理即可。
    """
    try:
        return estimate_tools_tokens(agent.get_available_tools())
    except Exception:  # noqa: BLE001 — 估算失败不应影响请求
        logger.warning("工具 schema token 估算失败，按 0 处理", exc_info=True)
        return 0


def estimate_messages_tokens(messages, *, precise: bool = False, include_reasoning: bool = True) -> int:
    """估算消息列表总 token 数（role + content + tool_calls + reasoning）。

    替代 ``backend.chat.compaction.estimate_messages_tokens`` 和
    ``backend.core.legacy.context_first_aid.estimate_messages_tokens``，
    统一口径。dict 与对象（``session_repo.Message``）两种形态都支持。

    Args:
        messages: 消息列表
        precise: True 时用 tiktoken（±2%，需安装），否则用校准启发式（±10%）
        include_reasoning: 是否单独计入 reasoning blocks（默认 True）

    Returns:
        估算 token 数
    """
    total = 0
    for msg in messages:
        if isinstance(msg, dict):
            role = str(msg.get("role") or "")
        else:
            role = str(getattr(msg, "role", "") or "")
        # content（排除 reasoning 块，当需要单独估算时）
        content = _content_text(msg, exclude_reasoning=include_reasoning)
        # role + content 合并估算（保持与原口径一致，避免舍入漂移）
        total += estimate_tokens(role + content, precise=precise)
        # reasoning（单独桶）
        if include_reasoning:
            reasoning = _extract_reasoning(msg)
            if reasoning:
                total += estimate_tokens(reasoning, precise=precise)
        # tool_calls
        tool_calls = msg.get("tool_calls") if isinstance(msg, dict) else getattr(msg, "tool_calls", None)
        raw = _tool_calls_text(tool_calls)
        if raw:
            total += estimate_tokens(raw, precise=precise)
        # 媒体块（图片/视频）按块数固定计价，正文不含其 base64 负载
        total += _media_tokens(msg)
    return total


__all__ = [
    "MEDIA_PART_TOKENS",
    "estimate_messages_tokens",
    "estimate_tools_tokens",
    "estimate_tokens",
]
