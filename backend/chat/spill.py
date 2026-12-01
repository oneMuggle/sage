"""
大工具结果溢出存储（参考 deepseek-harness SpillStore）。

工具执行结果超过 inline 阈值（默认 8000 chars）时，完整内容写入磁盘
spill 文件，模型侧只看到 head+tail 预览 + spill locator。模型可调用
``read_spill`` 工具分页读回完整内容。

设计要点
--------

- 存储目录：``${SAGE_USER_DATA_DIR:-~/.sage}/spills/<session_hash>/``
- locator 格式：``spill://<session_hash>/<filename>``
- 会话清理：``cleanup_session()`` 删除该会话所有 spill 文件
- 过期清理：``cleanup_expired(max_age_days=7)`` 清理超龄文件
- 线程安全：每个 save/load 操作是原子的文件读/写，无共享状态
"""

from __future__ import annotations

import hashlib
import logging
import os
import shutil
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

# 单条工具结果触发 spill 的字符阈值（超过则溢出到磁盘）
DEFAULT_MAX_INLINE_CHARS = 8000

# spill 文件过期天数（cleanup_expired 使用）
DEFAULT_MAX_AGE_DAYS = 7

# read_spill 工具每次返回的字符上限
DEFAULT_PAGE_CHARS = 4000


@dataclass
class SpillRef:
    """spill 文件的引用指针，序列化为 locator 字符串传给模型。"""

    locator: str       # "spill://<session_hash>/<filename>"
    bytes_count: int   # 完整内容的字节数（UTF-8）
    retrieval_hint: str = "read_spill"

    def to_notice(self) -> str:
        """生成模型可见的提示文本，附加在截断内容末尾。"""
        return (
            f"\n\n[完整内容已存储 ({self.bytes_count} bytes): {self.locator}]\n"
            f"需要时调用 read_spill(locator=\"{self.locator}\") 分页读回。"
        )


@dataclass
class SpillPage:
    """read_spill 的分页返回。"""

    content: str
    has_more: bool
    total_bytes: int
    offset: int


class SpillStore:
    """大工具结果溢出存储。

    存储结构::

        ~/.sage/spills/
        └── <session_hash>/
            ├── <timestamp>_<sanitized_name>.txt
            └── ...

    locator 与文件路径的映射是确定性的：
    ``spill://<hash>/<filename>`` → ``base_dir / hash / filename``。
    """

    def __init__(self, base_dir: Optional[Path] = None) -> None:
        if base_dir is None:
            root = Path(os.environ.get("SAGE_USER_DATA_DIR", Path.home() / ".sage"))
            base_dir = root / "spills"
        self.base_dir = base_dir

    def save(
        self,
        session_id: str,
        content: str,
        suggested_name: str = "",
    ) -> SpillRef:
        """保存完整内容到 spill 文件，返回 SpillRef。

        Args:
            session_id: 会话 ID（用于目录隔离）
            content: 完整工具结果内容
            suggested_name: 建议文件名（如工具名/路径），用于人类可读性

        Returns:
            SpillRef，包含 locator 和字节数

        Raises:
            OSError: 磁盘写入失败（调用方应降级到内联截断，不阻塞主流程）
        """
        session_hash = hashlib.sha256(session_id.encode()).hexdigest()[:12]
        session_dir = self.base_dir / session_hash
        session_dir.mkdir(parents=True, exist_ok=True)

        safe_name = _sanitize_filename(suggested_name) if suggested_name else "result"
        timestamp = int(time.time() * 1000)
        filename = f"{timestamp}_{safe_name}.txt"
        file_path = session_dir / filename

        content_bytes = content.encode("utf-8")
        file_path.write_bytes(content_bytes)

        locator = f"spill://{session_hash}/{filename}"
        return SpillRef(
            locator=locator,
            bytes_count=len(content_bytes),
        )

    def load(
        self,
        locator: str,
        offset: int = 0,
        limit: int = DEFAULT_PAGE_CHARS,
    ) -> SpillPage:
        """分页读取 spill 文件内容。

        Args:
            locator: "spill://<hash>/<filename>" 格式
            offset: 起始字符偏移（UTF-8 字符，非字节）
            limit: 本次返回的最大字符数

        Returns:
            SpillPage

        Raises:
            ValueError: locator 格式无效
            FileNotFoundError: spill 文件不存在
        """
        file_path = self._resolve_locator(locator)
        if not file_path.exists():
            raise FileNotFoundError(f"spill 文件不存在: {locator}")

        full_text = file_path.read_text(encoding="utf-8")
        total_bytes = len(full_text.encode("utf-8"))
        page_text = full_text[offset:offset + limit]
        has_more = (offset + limit) < len(full_text)

        return SpillPage(
            content=page_text,
            has_more=has_more,
            total_bytes=total_bytes,
            offset=offset,
        )

    def cleanup_session(self, session_id: str) -> int:
        """删除某会话的所有 spill 文件，返回删除数量。"""
        session_hash = hashlib.sha256(session_id.encode()).hexdigest()[:12]
        session_dir = self.base_dir / session_hash
        if not session_dir.exists():
            return 0
        count = sum(1 for _ in session_dir.glob("*.txt"))
        shutil.rmtree(session_dir, ignore_errors=True)
        logger.debug("清理 session %s 的 %d 个 spill 文件", session_hash, count)
        return count

    def cleanup_expired(self, max_age_days: int = DEFAULT_MAX_AGE_DAYS) -> int:
        """删除超龄的 spill 目录，返回删除的目录数量。"""
        if not self.base_dir.exists():
            return 0
        cutoff = time.time() - max_age_days * 86400
        removed = 0
        for session_dir in self.base_dir.iterdir():
            if not session_dir.is_dir():
                continue
            try:
                mtime = session_dir.stat().st_mtime
                if mtime < cutoff:
                    shutil.rmtree(session_dir, ignore_errors=True)
                    removed += 1
            except OSError:
                pass
        return removed

    def _resolve_locator(self, locator: str) -> Path:
        """将 locator 解析为文件路径（含路径遍历防护）。"""
        prefix = "spill://"
        if not locator.startswith(prefix):
            raise ValueError(f"无效的 spill locator 格式: {locator!r}")
        rest = locator[len(prefix):]
        parts = rest.split("/", 1)
        if len(parts) != 2 or not parts[0] or not parts[1]:
            raise ValueError(f"无效的 spill locator 格式: {locator!r}")
        session_hash, filename = parts
        # 防护：hash 只允许十六进制，filename 不允许路径分隔符
        if not all(c in "0123456789abcdef" for c in session_hash):
            raise ValueError(f"无效的 session hash: {session_hash!r}")
        if "/" in filename or "\\" in filename or filename.startswith("."):
            raise ValueError(f"无效的 spill filename: {filename!r}")
        return self.base_dir / session_hash / filename


def _sanitize_filename(name: str) -> str:
    """将建议文件名转换为安全的磁盘文件名（只保留字母数字和短横线）。"""
    safe = []
    for ch in name:
        if ch.isalnum() or ch in "-_.":
            safe.append(ch)
        elif safe and safe[-1] != "_":
            safe.append("_")
    result = "".join(safe).strip("_").lower()
    return result[:60] if result else "result"


def should_spill(content: str, max_inline_chars: int = DEFAULT_MAX_INLINE_CHARS) -> bool:
    """判断工具结果是否需要溢出（超过 inline 阈值）。"""
    return len(content) > max_inline_chars


__all__ = [
    "DEFAULT_MAX_INLINE_CHARS",
    "DEFAULT_PAGE_CHARS",
    "SpillPage",
    "SpillRef",
    "SpillStore",
    "should_spill",
]
