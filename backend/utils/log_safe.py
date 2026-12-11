"""日志字段安全化（P2-D：自 chat_session_lifecycle 抽出，行为不变）。

``chat_session_lifecycle`` 与压缩 LLM 装配模块共用同一实现；抽出为叶子
模块避免二者互相导入。
"""

from __future__ import annotations

__all__ = ["safe_log_field"]


def safe_log_field(value: object, max_length: int = 64) -> str:
    """Sanitize a user-controlled field for safe logging.

    - Strip newlines and control chars to prevent log injection
    - Truncate to max_length to prevent log spam
    """
    s = str(value)
    s = "".join(c for c in s if c.isprintable() or c == " ")
    return s[:max_length]
