"""P0: 压缩落盘前的凭证脱敏。

用户可能把 API key / 访问令牌粘进对话；压缩摘要与确定性 floor 会把这些
逐字持久化并在后续每轮重放。这里只做保守掩码：匹配高置信度凭证形状，
不碰普通文本。
"""

from __future__ import annotations

from backend.chat.credential_redaction import redact_secrets


def test_openai_style_key_redacted():
    text = "key=sk-abcdefghijklmnopqrstuvwx1234"
    out = redact_secrets(text)
    assert "abcdefghijklmnop" not in out
    assert "已脱敏" in out


def test_short_sk_prefix_word_not_redacted():
    """``sk-request`` 这类短值不是凭证，不能被误伤。"""
    assert redact_secrets("api_key=sk-request") == "api_key=sk-request"


def test_github_tokens_redacted():
    assert "ghp_" not in redact_secrets("token ghp_" + "a" * 30)
    assert "github_pat_" not in redact_secrets("x github_pat_" + "a" * 30)


def test_aws_access_key_redacted():
    text = "AKIAABCDEFGHIJKLMNOP"
    assert text not in redact_secrets(text)


def test_bearer_token_redacted():
    text = "Authorization: Bearer abcdefghijklmnopqrstuvwxyz123456"
    out = redact_secrets(text)
    assert "abcdefghijklmnopqrstuvwxyz" not in out
    assert "Bearer [已脱敏]" in out


def test_api_key_assignment_redacted():
    text = 'api_key = "abcdefghijklmnop1234"'
    out = redact_secrets(text)
    assert "abcdefghijklmnop1234" not in out


def test_private_key_block_redacted():
    text = (
        "-----BEGIN RSA PRIVATE KEY-----\n"
        "MIIEabcdefghijklmnop\n"
        "-----END RSA PRIVATE KEY-----"
    )
    out = redact_secrets(text)
    assert "MIIEabcdefghijklmnop" not in out
    assert "PRIVATE KEY" not in out


def test_url_password_redacted():
    text = "postgres://user:secretpassword@db.example.com/x"
    out = redact_secrets(text)
    assert "secretpassword" not in out
    assert "user:" in out


def test_slack_token_redacted():
    assert "xoxb-" not in redact_secrets("xoxb-1234567890-abcdefghij")


def test_plain_text_untouched():
    assert redact_secrets("普通文本，没有凭证。") == "普通文本，没有凭证。"
    assert redact_secrets("") == ""
