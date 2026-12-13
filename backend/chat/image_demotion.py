# ruff: noqa: UP006, UP007, UP035, UP045 — release/win7 Python 3.8 兼容，保留 typing 注解
"""选择性图片卸载（P2-E）：压力升高时把较旧的图片 part 换成文本占位。

sage 本轮请求最多 4 张用户图片（单张估算上限 4784 tokens），工具截图
还会以临时 user 消息每轮重注入。历史上的消息不持久化图片（messages /
事件只存文本），所以本模块作用于**当前请求内的多图 + 临时截图**；
未来若图片持久化，本层自动覆盖。

语义（保结构，绝不改消息条数 / 角色 / 工具配对）：

- 保留**最新** ``keep_recent`` 张媒体 part，其余按出现顺序替换为文本
  占位（占位是 text part，幂等 —— 重复调用不会二次改写）；
- 非 dict 消息、非 list content、非 dict part 一律原样保留；
- 全部 part 都被降级的消息仍保有占位文本（避免空 content 被 provider
  拒绝）。

触发与开关由调用方（``ContextPipeline``）按压力 / 暖缓存决定；本模块
只负责确定性降级。
"""

from __future__ import annotations

import os
from typing import Dict, List, Tuple

#: 识别的媒体 part 类型（OpenAI / Anthropic / Responses 形态）
IMAGE_PART_TYPES = frozenset({"image", "image_url", "input_image"})
#: 默认保留最近图片数
DEFAULT_KEEP_RECENT_IMAGES = 2
#: 默认触发压力（窗口占比；低于压缩阈值 0.80，先做无损信息回收）
DEFAULT_TRIGGER_RATIO = 0.70
#: 占位文案（text part）
PLACEHOLDER_TMPL = (
    "[早期图片已省略以节省上下文（保留最近 {keep} 张）。如需查看，请重新发送图片]"
)

__all__ = [
    "DEFAULT_KEEP_RECENT_IMAGES",
    "DEFAULT_TRIGGER_RATIO",
    "IMAGE_PART_TYPES",
    "PLACEHOLDER_TMPL",
    "demote_stale_images",
    "resolve_image_demotion_config",
]


def _env_flag(name: str, default: bool = True) -> bool:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() not in ("0", "false", "off", "no")


def resolve_image_demotion_config() -> Tuple[bool, int, float]:
    """读取 env 配置：``(enabled, keep_recent, trigger_ratio)``。

    - ``SAGE_IMAGE_DEMOTION``（默认 1；0/false/off/no 关闭）
    - ``SAGE_IMAGE_DEMOTION_KEEP_RECENT``（默认 2；负数/非法回退默认）
    - ``SAGE_IMAGE_DEMOTION_THRESHOLD``（默认 0.70；需 0 < r <= 1）
    """
    enabled = _env_flag("SAGE_IMAGE_DEMOTION", True)
    keep_recent = DEFAULT_KEEP_RECENT_IMAGES
    raw_keep = os.environ.get("SAGE_IMAGE_DEMOTION_KEEP_RECENT")
    try:
        value = int(raw_keep) if raw_keep is not None and raw_keep.strip() else None
    except (TypeError, ValueError):
        value = None
    if value is not None and value >= 0:
        keep_recent = value
    trigger_ratio = DEFAULT_TRIGGER_RATIO
    raw_ratio = os.environ.get("SAGE_IMAGE_DEMOTION_THRESHOLD")
    try:
        ratio = float(raw_ratio) if raw_ratio is not None and raw_ratio.strip() else None
    except (TypeError, ValueError):
        ratio = None
    if ratio is not None and 0 < ratio <= 1:
        trigger_ratio = ratio
    return enabled, keep_recent, trigger_ratio


def _is_media_part(part: object) -> bool:
    return isinstance(part, dict) and str(part.get("type") or "") in IMAGE_PART_TYPES


def demote_stale_images(
    messages: List[Dict], keep_recent: int = DEFAULT_KEEP_RECENT_IMAGES
) -> int:
    """就地降级：保留最新 ``keep_recent`` 张媒体 part，其余换成文本占位。

    Returns:
        被降级的图片数（0 表示无变化）。
    """
    keep = max(0, int(keep_recent or 0))
    total = 0
    for msg in messages:
        content = msg.get("content") if isinstance(msg, dict) else None
        if isinstance(content, list):
            total += sum(1 for part in content if _is_media_part(part))
    if total <= keep:
        return 0

    to_demote = total - keep
    demoted = 0
    placeholder = PLACEHOLDER_TMPL.format(keep=keep)
    for msg in messages:
        if demoted >= to_demote:
            break
        content = msg.get("content") if isinstance(msg, dict) else None
        if not isinstance(content, list):
            continue
        for index, part in enumerate(content):
            if demoted >= to_demote:
                break
            if _is_media_part(part):
                content[index] = {"type": "text", "text": placeholder}
                demoted += 1
    return demoted
