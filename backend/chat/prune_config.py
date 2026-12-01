"""
工具结果裁剪配置表（M3：MicroCompact 配置化）。

将 ``context_compactor.py`` 中按工具类型分发的硬编码截断策略
抽取为配置驱动，新增工具类型只加配置行，不改逻辑代码。

配置语义
--------

每条 ``PruneConfig`` 描述"保留什么、丢弃什么"，由
``prune_tool_result(tool_name, content)`` 统一执行。
``unit`` 决定 head/tail 的计量单位（chars / lines / entries）。

- ``head_ratio`` / ``tail_ratio``：保留总行数/条目数的比例（lines/entries 单位）
- ``head_chars`` / ``tail_chars``：保留的绝对字符数（chars 单位）
- ``head`` / ``tail``：保留的绝对数量（lines 或 entries 单位）
- ``error_aware``：启用错误感知截断（扫描错误模式行并保留诊断窗口）

配置表查找优先级：精确工具名 → ``_default``。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Dict, List, Optional

# 错误感知截断扫描的正则（与 context_compactor._ERROR_PATTERN 保持一致）
_ERROR_PATTERN = re.compile(
    r"(?i)(error|exception|traceback|fail|abort|denied|refused|"
    r"cannot|could not|unable|invalid|missing|not found|"
    r"syntaxerror|typeerror|valueerror|attributeerror|"
    r"importerror|modulenotfounderror|keyerror|indexerror|"
    r"runtimeerror|permissionerror|filenotfounderror|"
    r"segmentation fault|bus error|killed|out of memory)"
)

# 错误感知截断的头部区域字符上限
_ERROR_HEAD_CHARS = 1000

# 触发裁剪的字符阈值（低于此值不裁剪）
DEFAULT_MIN_CHARS_TO_PRUNE = 2000


@dataclass(frozen=True)
class PruneConfig:
    """单条工具类型的裁剪配置。

    字段含义见模块 docstring。所有字段可选，``prune_tool_result``
    根据 ``unit`` 选择对应字段执行。
    """

    unit: str = "chars"               # "chars" | "lines" | "entries"
    head_ratio: Optional[float] = None  # lines/entries: 保留前 N 比例
    tail_ratio: Optional[float] = None
    head: Optional[int] = None          # lines/entries: 保留前 N 个
    tail: Optional[int] = None
    head_chars: Optional[int] = None    # chars: 保留前 N 字符
    tail_chars: Optional[int] = None
    error_aware: bool = False           # 启用错误感知截断
    min_lines_for_unit: int = 30        # lines 单位：行数少于此退回 chars 截断


# 默认配置表：与 context_compactor.py 既有行为保持一致
PRUNE_CONFIG: Dict[str, PruneConfig] = {
    # 文件读取：按行保留头 1/3 + 尾 1/6（最少 20 head / 10 tail）
    "read_file": PruneConfig(
        unit="lines", head_ratio=1 / 3, tail_ratio=1 / 6,
        head=20, tail=10,  # 最低保底
    ),
    "view": PruneConfig(
        unit="lines", head_ratio=1 / 3, tail_ratio=1 / 6,
        head=20, tail=10,
    ),
    # Shell / 脚本执行：错误感知截断
    "run_shell": PruneConfig(unit="chars", head_chars=3000, tail_chars=1500, error_aware=True),
    "run_python": PruneConfig(unit="chars", head_chars=3000, tail_chars=1500, error_aware=True),
    "run_pytest": PruneConfig(unit="chars", head_chars=3000, tail_chars=1500, error_aware=True),
    "execute_command": PruneConfig(unit="chars", head_chars=3000, tail_chars=1500, error_aware=True),
    "shell": PruneConfig(unit="chars", head_chars=3000, tail_chars=1500, error_aware=True),
    "bash": PruneConfig(unit="chars", head_chars=3000, tail_chars=1500, error_aware=True),
    "terminal": PruneConfig(unit="chars", head_chars=3000, tail_chars=1500, error_aware=True),
    # 目录列表 / 搜索：保留头 50 + 尾 20 条目
    "list_directory": PruneConfig(unit="entries", head=50, tail=20),
    "check_directory": PruneConfig(unit="entries", head=50, tail=20),
    "search_files": PruneConfig(unit="entries", head=50, tail=20),
    "glob": PruneConfig(unit="entries", head=50, tail=20),
    # 兜底：通用头/尾字符截断（对称保留，与原 _truncate_generic 行为一致）
    "_default": PruneConfig(unit="chars", head_chars=1000, tail_chars=1000),
}


def prune_tool_result(
    tool_name: str,
    content: str,
    min_chars: int = DEFAULT_MIN_CHARS_TO_PRUNE,
    config: Optional[Dict[str, PruneConfig]] = None,
) -> str:
    """根据配置表裁剪工具结果内容。

    Args:
        tool_name: 工具名（精确匹配配置表，未命中则用 ``_default``）
        content: 原始工具结果文本
        min_chars: 低于此字符数不裁剪，原样返回
        config: 可选自定义配置表（测试用），缺省用模块级 ``PRUNE_CONFIG``

    Returns:
        裁剪后的文本；无需裁剪时原样返回
    """
    if len(content) <= min_chars:
        return content

    table = config or PRUNE_CONFIG
    cfg = table.get(tool_name) or table["_default"]

    if cfg.unit == "lines":
        return _prune_lines(content, cfg)
    if cfg.unit == "entries":
        return _prune_entries(content, cfg)
    if cfg.error_aware:
        return _prune_error_aware(content, cfg)
    return _prune_chars(content, cfg)


def _prune_chars(text: str, cfg: PruneConfig) -> str:
    head = cfg.head_chars or 0
    tail = cfg.tail_chars or 0
    total = head + tail
    if total <= 0 or len(text) <= total:
        return text
    skipped = len(text) - head - tail
    parts = [text[:head]]
    if tail > 0:
        parts.append(f"\n\n... ({skipped} characters truncated) ...\n\n")
        parts.append(text[-tail:])
    else:
        parts.append(f"\n\n... ({skipped} characters truncated)")
    return "".join(parts)


def _prune_lines(text: str, cfg: PruneConfig) -> str:
    lines = text.splitlines()
    # 行数少（如单行 minified 文件）→ 退回 chars 截断
    if len(lines) <= cfg.min_lines_for_unit:
        return _prune_chars(text, PruneConfig(
            unit="chars",
            head_chars=cfg.head_chars or 2000,
            tail_chars=cfg.tail_chars or 0,
        ))
    head = max(cfg.head or 0, int(len(lines) * (cfg.head_ratio or 0)))
    tail = max(cfg.tail or 0, int(len(lines) * (cfg.tail_ratio or 0)))
    if head + tail >= len(lines):
        return text
    skipped = len(lines) - head - tail
    kept: List[str] = list(lines[:head])
    kept.append(f"... ({skipped} lines truncated by micro-compaction) ...")
    if tail:
        kept.extend(lines[-tail:])
    return "\n".join(kept)


def _prune_entries(text: str, cfg: PruneConfig) -> str:
    lines = text.splitlines()
    head = cfg.head or 50
    tail = cfg.tail or 20
    if len(lines) <= head + tail + 5:
        return _prune_chars(text, PruneConfig(unit="chars", head_chars=2000, tail_chars=0))
    skipped = len(lines) - head - tail
    kept: List[str] = list(lines[:head])
    kept.append(f"... ({skipped} entries truncated) ...")
    if tail:
        kept.extend(lines[-tail:])
    return "\n".join(kept)


def _prune_error_aware(text: str, cfg: PruneConfig) -> str:
    lines = text.splitlines()
    if len(lines) <= cfg.min_lines_for_unit:
        return _prune_chars(text, PruneConfig(
            unit="chars",
            head_chars=cfg.head_chars or 2000,
            tail_chars=cfg.tail_chars or 0,
        ))
    head_chars_limit = _ERROR_HEAD_CHARS
    # 头部区域
    head_lines: List[str] = []
    head_len = 0
    for line in lines:
        head_lines.append(line)
        head_len += len(line) + 1
        if head_len >= head_chars_limit:
            break
    remaining = lines[len(head_lines):]
    # 扫描错误上下文窗口（错误行前 2 行 + 后 3 行）
    error_indices: set = set()
    for i, line in enumerate(remaining):
        if _ERROR_PATTERN.search(line):
            for j in range(max(0, i - 2), min(len(remaining), i + 4)):
                error_indices.add(j)
    if not error_indices:
        tail_lines = remaining[-10:]
        skipped = len(remaining) - len(tail_lines)
        kept: List[str] = list(head_lines)
        if skipped > 0:
            kept.append(f"... ({skipped} lines truncated) ...")
        kept.extend(tail_lines)
        return "\n".join(kept)
    # 头部 + 错误上下文行
    result: List[str] = list(head_lines)
    for i, line in enumerate(remaining):
        if i in error_indices:
            result.append(line)
    if len(result) < len(lines):
        result.append(
            f"... (total {len(lines)} lines, showing error-relevant sections) ..."
        )
        kept_set = set(range(len(head_lines)))
        kept_set.update(len(head_lines) + i for i in error_indices)
        for idx in range(max(0, len(lines) - 5), len(lines)):
            if idx not in kept_set:
                result.append(lines[idx])
    return "\n".join(result)


__all__ = [
    "DEFAULT_MIN_CHARS_TO_PRUNE",
    "PRUNE_CONFIG",
    "PruneConfig",
    "prune_tool_result",
]
