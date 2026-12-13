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

import base64
import logging
import re
from typing import Any, Optional, Tuple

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

#: P0: 图片 token 计价的上/下限（厂商公式 w*h/750 的量级）。大截图原先按
#: 固定 1000 计会被低估数倍，直接导致压缩触发过晚与超窗。
IMAGE_TOKEN_CAP = 4784
IMAGE_TOKEN_FLOOR = 85
#: 解析图片尺寸时最多解码的 data URL base64 字符数（约 48KB 二进制）。
_MAX_DIMENSION_PARSE_CHARS = 65536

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


def _decode_data_url_prefix(url: str) -> Optional[bytes]:
    """解码 data URL 的前缀字节（只取尺寸解析需要的头部，内存有界）。"""
    if not isinstance(url, str) or not url.startswith("data:"):
        return None
    header, separator, payload = url.partition(",")
    if separator != "," or ";base64" not in header:
        return None
    chunk = payload[:_MAX_DIMENSION_PARSE_CHARS]
    chunk = chunk[: len(chunk) - (len(chunk) % 4)]
    if not chunk:
        return None
    try:
        return base64.b64decode(chunk, validate=False)
    except (ValueError, TypeError):
        return None


def _png_dimensions(data: bytes) -> Optional[Tuple[int, int]]:
    if len(data) < 24 or data[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    if data[12:16] != b"IHDR":
        return None
    width = int.from_bytes(data[16:20], "big")
    height = int.from_bytes(data[20:24], "big")
    return (width, height) if width > 0 and height > 0 else None


def _gif_dimensions(data: bytes) -> Optional[Tuple[int, int]]:
    if len(data) < 10 or data[:6] not in (b"GIF87a", b"GIF89a"):
        return None
    width = int.from_bytes(data[6:8], "little")
    height = int.from_bytes(data[8:10], "little")
    return (width, height) if width > 0 and height > 0 else None


def _jpeg_dimensions(data: bytes) -> Optional[Tuple[int, int]]:
    if len(data) < 4 or data[:2] != b"\xff\xd8":
        return None
    index = 2
    total = len(data)
    while index + 4 <= total:
        if data[index] != 0xFF:
            index += 1
            continue
        marker = data[index + 1]
        if marker == 0xFF:  # 填充字节
            index += 1
            continue
        if marker in (0xD8, 0xD9):  # SOI/EOI 无长度字段
            index += 2
            continue
        length = int.from_bytes(data[index + 2 : index + 4], "big")
        if length < 2:
            return None
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            if index + 9 > total:
                return None
            height = int.from_bytes(data[index + 5 : index + 7], "big")
            width = int.from_bytes(data[index + 7 : index + 9], "big")
            return (width, height) if width > 0 and height > 0 else None
        index += 2 + length
    return None


def _webp_dimensions(data: bytes) -> Optional[Tuple[int, int]]:  # noqa: PLR0911
    """WebP 三种子格式的尺寸解析（多返回点拆分反而不如单函数可读）。"""
    if len(data) < 30 or data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        return None
    chunk_type = data[12:16]
    if chunk_type == b"VP8X":
        width = 1 + int.from_bytes(data[24:27], "little")
        height = 1 + int.from_bytes(data[27:30], "little")
        return (width, height)
    if chunk_type == b"VP8 ":
        if data[23:26] != b"\x9d\x01\x2a":
            return None
        width = int.from_bytes(data[26:28], "little") & 0x3FFF
        height = int.from_bytes(data[28:30], "little") & 0x3FFF
        return (width, height) if width > 0 and height > 0 else None
    if chunk_type == b"VP8L":
        if len(data) < 25 or data[20] != 0x2F:
            return None
        bits = int.from_bytes(data[21:25], "little")
        width = (bits & 0x3FFF) + 1
        height = ((bits >> 14) & 0x3FFF) + 1
        return (width, height)
    return None


def image_dimensions_from_data_url(url: str) -> Optional[Tuple[int, int]]:
    """从 data URL 解析图片宽高；无法解析返回 ``None``。"""
    data = _decode_data_url_prefix(url)
    if not data:
        return None
    for parser in (
        _png_dimensions,
        _gif_dimensions,
        _jpeg_dimensions,
        _webp_dimensions,
    ):
        dimensions = parser(data)
        if dimensions is not None:
            return dimensions
    return None


def estimate_image_tokens(*, width: int, height: int) -> int:
    """按像素面积估算图片 token（``w*h/750``，带上/下限）。"""
    if width <= 0 or height <= 0:
        return MEDIA_PART_TOKENS
    tokens = (width * height + 749) // 750
    return max(IMAGE_TOKEN_FLOOR, min(IMAGE_TOKEN_CAP, tokens))


def estimate_image_tokens_from_data_url(url: str) -> int:
    """data URL 图片的 token 估算；无法解析尺寸时回退固定 1000。"""
    dimensions = image_dimensions_from_data_url(url)
    if dimensions is None:
        return MEDIA_PART_TOKENS
    return estimate_image_tokens(width=dimensions[0], height=dimensions[1])


def estimate_media_part_tokens(part: Any) -> int:
    """单个媒体 content part 的维度化 token 估算（P2-F 公共口径）。

    - 图片 part（OpenAI ``image_url`` / Anthropic ``image`` / Responses
      ``input_image``）：按 data URL 图片头解析宽高，``w*h/750`` 带上下限；
      解析失败回退固定 ``MEDIA_PART_TOKENS``；
    - 视频 part：固定 ``MEDIA_PART_TOKENS``；
    - 非媒体 part：``0``。

    ``_media_tokens``、``context_breakdown`` 与管线门控共用本入口，
    避免媒体计价口径漂移。
    """
    if not isinstance(part, dict) or part.get("type") not in _MEDIA_PART_TYPES:
        return 0
    if part.get("type") == "video":
        return MEDIA_PART_TOKENS
    url = _part_media_url(part)
    if url:
        return estimate_image_tokens_from_data_url(url)
    return MEDIA_PART_TOKENS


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


#: CJK 家族码点区间（P0）。基本区之外的扩展 A/假名/谚文/全角形式/补充
#: 平面此前落到"非中文"按 1/3.5 计，系统性低估；统一按 0.7 token/字，
#: 基本区口径保持不变（已有 EMA 校准在该口径上收敛）。
_CJK_RANGES: Tuple[Tuple[int, int], ...] = (
    (0x3000, 0x303F),  # CJK 符号与标点
    (0x3040, 0x30FF),  # 平假名 / 片假名
    (0x3400, 0x4DBF),  # CJK 扩展 A
    (0x4E00, 0x9FFF),  # CJK 基本区
    (0xAC00, 0xD7AF),  # 谚文音节
    (0xF900, 0xFAFF),  # CJK 兼容表意
    (0xFF00, 0xFFEF),  # 全角形式
    (0x20000, 0x2FA1F),  # CJK 扩展 B+
)

#: CJK 字符类正则 —— 由 ``_CJK_RANGES`` 程序化构建（区间单一事实源）。
#: P2-I：把逐字符 ``any()`` 计数改为 C 引擎正则计数（76KB 文本
#: 74ms → ~3ms，结果逐值一致）；端点均为非 ASCII CJK 码点，不含正则
#: 元字符，无需转义。
_CJK_CHAR_RE = re.compile(
    "["
    + "".join(f"{chr(start)}-{chr(end)}" for start, end in _CJK_RANGES)
    + "]"
)


def _is_cjk_char(char: str) -> bool:
    return _CJK_CHAR_RE.fullmatch(char) is not None


def _calibrated_heuristic(text: str) -> int:
    """校准后的中英混合启发式（±10%）。

    CJK 家族按 0.7 tok/字，其余按 3.5 字符/tok。CJK 计数走编译正则
    （C 引擎），避免逐字符 Python 循环。
    """
    cjk = len(_CJK_CHAR_RE.findall(text))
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


def _part_media_url(part) -> Optional[str]:
    """从媒体 content part 中取出 data URL（兼容 OpenAI/Anthropic 形态）。"""
    if not isinstance(part, dict):
        return None
    image_url = part.get("image_url")
    if isinstance(image_url, str):
        return image_url
    if isinstance(image_url, dict):
        url = image_url.get("url")
        if isinstance(url, str) and url:
            return url
    if part.get("type") == "input_image":
        url = part.get("url")
        if isinstance(url, str) and url:
            return url
    source = part.get("source")
    if isinstance(source, dict) and source.get("type") == "base64":
        media_type = source.get("media_type") or "image/png"
        data = source.get("data")
        if isinstance(data, str) and data:
            return f"data:{media_type};base64,{data}"
    return None


def _media_tokens(msg) -> int:
    """统计消息内媒体块的 token 开销（P0：图片按像素维度计价）。

    图片块的 base64 负载不计入字符启发式；改为解析图片头得到宽高后按
    ``w*h/750`` 估算（上限 4784）。解析失败回退固定 ``MEDIA_PART_TOKENS``
    （与旧口径一致）；视频仍按块固定计价。逐 part 逻辑收敛到
    :func:`estimate_media_part_tokens`。
    """
    content = msg.get("content") if isinstance(msg, dict) else getattr(msg, "content", None)
    if not isinstance(content, list):
        return 0
    total = 0
    for part in content:
        total += estimate_media_part_tokens(part)
    return total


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
    "IMAGE_TOKEN_CAP",
    "IMAGE_TOKEN_FLOOR",
    "MEDIA_PART_TOKENS",
    "estimate_image_tokens",
    "estimate_image_tokens_from_data_url",
    "estimate_media_part_tokens",
    "estimate_messages_tokens",
    "estimate_tools_tokens",
    "estimate_tokens",
    "image_dimensions_from_data_url",
]
