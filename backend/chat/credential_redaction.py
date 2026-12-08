# ruff: noqa: UP006, UP007, UP035, UP045 — release/win7 Python 3.8 兼容，保留 typing 注解
"""压缩落盘前的凭证脱敏（P0）。

用户可能把 API key / 访问令牌粘贴进对话；压缩摘要与确定性 floor 会把这些
逐字持久化并在后续每轮重放。落盘前做保守掩码：只匹配高置信度的凭证形状
（前缀 + 足够长度 + 词边界），不碰普通文本。
"""

from __future__ import annotations

import re

_MASK = "[已脱敏]"

#: 私钥块（PEM 形态）：整段掩码，避免正文泄漏。
_PRIVATE_KEY_RE = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----",
    re.DOTALL,
)
#: URL 内嵌密码：scheme://user:password@host
_URL_CRED_RE = re.compile(
    r"([A-Za-z][A-Za-z0-9+.-]*://[^/\s:@]+:)([^@\s/]+)@"
)
#: OpenAI 风格 key（长度 ≥12，避免误伤 sk-request 这类短值）
_SK_RE = re.compile(r"\bsk-[A-Za-z0-9_-]{12,}")
#: GitHub token
_GITHUB_RE = re.compile(r"\b(?:ghp|gho|ghu|ghs)_[A-Za-z0-9]{20,}")
_GITHUB_PAT_RE = re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}")
#: AWS access key id
_AWS_RE = re.compile(r"\bAKIA[0-9A-Z]{16}\b")
#: Slack token
_SLACK_RE = re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}")
#: Authorization: Bearer <token>
_BEARER_RE = re.compile(r"\bBearer\s+[A-Za-z0-9._~+/=-]{20,}")
#: api_key / access_token / secret_key 赋值
_ASSIGN_RE = re.compile(
    r"(?i)((?:api[_-]?key|access[_-]?token|secret[_-]?key)\s*[:=]\s*)"
    r"[\"']?[A-Za-z0-9._~+/=-]{16,}[\"']?"
)


def redact_secrets(text: str) -> str:
    """对文本做保守凭证掩码（幂等：掩码标记不会再次命中）。"""
    if not text:
        return text
    redacted = _PRIVATE_KEY_RE.sub("[已脱敏私钥]", text)
    redacted = _URL_CRED_RE.sub(r"\1" + _MASK + "@", redacted)
    redacted = _SK_RE.sub("sk-" + _MASK, redacted)
    redacted = _GITHUB_RE.sub(_MASK, redacted)
    redacted = _GITHUB_PAT_RE.sub(_MASK, redacted)
    redacted = _AWS_RE.sub(_MASK, redacted)
    redacted = _SLACK_RE.sub(_MASK, redacted)
    redacted = _BEARER_RE.sub("Bearer " + _MASK, redacted)
    redacted = _ASSIGN_RE.sub(r"\1" + _MASK, redacted)
    return redacted


__all__ = ["redact_secrets"]
