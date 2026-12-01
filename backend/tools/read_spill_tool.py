"""
read_spill 工具：分页读回溢出到磁盘的大工具结果。

当 MicroCompact 把超大工具结果溢出到 SpillStore 后，模型通过此工具
按需读回完整内容（分页，每次最多 4000 chars）。

locator 格式：``spill://<session_hash>/<filename>``
"""

from __future__ import annotations

import logging
from typing import Any, Dict

from backend.domain.risk import RiskClass

from .base import BaseTool, ToolResult, ToolSchema

logger = logging.getLogger(__name__)


class ReadSpillTool(BaseTool):
    """分页读取 spill 文件内容。"""

    risk = RiskClass.READ
    concurrency_safe = True
    is_blocking = False

    def _build_schema(self) -> ToolSchema:
        return ToolSchema(
            name="read_spill",
            description=(
                "分页读回因体积过大而被溢出存储的工具结果完整内容。"
                "当工具结果末尾显示 [完整内容已存储: spill://...] 时，"
                "用此工具按需读回。每次返回最多 limit 个字符，"
                "用 offset 翻页直到 has_more=false。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "locator": {
                        "type": "string",
                        "description": "spill locator，形如 spill://<hash>/<filename>",
                    },
                    "offset": {
                        "type": "integer",
                        "description": "起始字符偏移（默认 0）",
                        "default": 0,
                    },
                    "limit": {
                        "type": "integer",
                        "description": "本次返回的最大字符数（默认 4000）",
                        "default": 4000,
                    },
                },
                "required": ["locator"],
            },
        )

    async def execute(self, arguments: Dict[str, Any]) -> ToolResult:
        locator = arguments.get("locator", "")
        offset = max(0, int(arguments.get("offset", 0)))
        limit = min(16000, max(1, int(arguments.get("limit", 4000))))

        if not locator or not locator.startswith("spill://"):
            return ToolResult(
                success=False,
                error=f"无效的 spill locator: {locator!r}",
            )

        try:
            from backend.chat.spill import SpillStore

            store = SpillStore()
            page = store.load(locator, offset=offset, limit=limit)
            return ToolResult(
                success=True,
                content={
                    "content": page.content,
                    "has_more": page.has_more,
                    "total_bytes": page.total_bytes,
                    "offset": page.offset,
                    "returned_chars": len(page.content),
                },
            )
        except FileNotFoundError:
            return ToolResult(
                success=False,
                error=f"spill 文件不存在或已被清理: {locator}",
            )
        except ValueError as exc:
            return ToolResult(success=False, error=str(exc))
        except OSError as exc:
            logger.warning("read_spill 磁盘读取失败: %s", exc)
            return ToolResult(success=False, error=f"磁盘读取失败: {exc}")


__all__ = ["ReadSpillTool"]
