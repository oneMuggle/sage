"""HTTP 出网前的站点策略闸门（spec §5.5）。

现状缺陷（C1）：``web_fetch`` / ``http_download`` 完全绕过
``browser_safety`` 的站点策略 —— 浏览器路径要用户确认，HTTP 路径却裸奔。
本模块把两条路径的约束对齐：同样的 ``check_site`` 判定、同样的
``ConfirmationRegistry`` 确认单、同样的 ``needs_confirmation: <id>`` 错误形态，
用户在**同一个**右栏面板裁决。
<<<<<<< HEAD
=======

2026-12-25（agent 会话优化 M1）：

- **会话归属**：``session_id`` 缺省回落 ``current_tool_context().session_id``
  —— 修复「会话键为空串 → 会话级授权变成进程级全局放行」；
- **等待窗口**：待确认后最多等待 ``SAGE_HTTP_GATE_WAIT_SECONDS``（默认 45s；
  0 关闭），用户在窗口内放行则**本次调用直接继续**（对标 hermes
  ``_await_gateway_decision`` 的阻塞等待）；超时维持原 ``needs_confirmation``
  行为且 pending 保留，用户稍后裁决仍生效；
- **coalesce**：同对话同域的并行调用复用同一张确认单（只弹一次）；
- **子代理无人值守**：子代理内（depth > 0）不建挂起确认单（没人能裁决），
  直接返回可操作错误 ``subagent_confirm_required``。
>>>>>>> origin/main
"""

from __future__ import annotations

import logging
<<<<<<< HEAD
=======
import os
>>>>>>> origin/main
from dataclasses import dataclass

from backend.services import browser_safety
from backend.tools.context import current_tool_context

logger = logging.getLogger(__name__)

<<<<<<< HEAD
=======
#: 等待用户裁决的时间窗（秒）。0/负数 = 不等待（同步返回 needs_confirmation）。
ENV_WAIT_SECONDS = "SAGE_HTTP_GATE_WAIT_SECONDS"
DEFAULT_WAIT_SECONDS = 45.0

>>>>>>> origin/main

@dataclass(frozen=True)
class SiteGateVerdict:
    """站点策略判定结果。"""

    allowed: bool
    reason: str
    confirmation_id: str = ""
    domain: str = ""


def _current_conversation() -> str:
    """当前工具调用所属的聊天会话 id；无上下文返回空串。"""
    ctx = current_tool_context()
    return (ctx.session_id or "") if ctx is not None else ""


<<<<<<< HEAD
def gate_http_url(url: str, session_id: str = "") -> SiteGateVerdict:
=======
def _in_subagent() -> bool:
    """当前是否处于无人值守的子代理上下文（编排/agent 工具子代理）。"""
    try:
        from backend.orchestration.depth import current_subagent_depth

        return current_subagent_depth() > 0
    except Exception:  # noqa: BLE001 — 无法判定按主代理处理（保守放行到确认流）
        return False


def _resolve_wait_seconds() -> float:
    """等待窗口：env 覆盖 > 默认 45s；非法值回落默认；≤0 关闭。"""
    raw = os.environ.get(ENV_WAIT_SECONDS, "").strip()
    if not raw:
        return DEFAULT_WAIT_SECONDS
    try:
        value = float(raw)
    except ValueError:
        logger.warning(
            "%s 非法值 %r，回落默认 %.0fs", ENV_WAIT_SECONDS, raw, DEFAULT_WAIT_SECONDS
        )
        return DEFAULT_WAIT_SECONDS
    return value if value > 0 else 0.0


def gate_http_url(url: str, session_id: str = "") -> SiteGateVerdict:  # noqa: PLR0911 — 各判定分支直读早返回
>>>>>>> origin/main
    """判定一次 HTTP 出网是否被允许。

    Args:
        url: 目标 URL。
<<<<<<< HEAD
        session_id: 会话 id（决定会话级授权与确认单归属）。
=======
        session_id: 会话 id（决定会话级授权与确认单归属）；空串回落当前
            工具上下文绑定的聊天会话 id。
>>>>>>> origin/main

    Returns:
        ``SiteGateVerdict``；``allowed=True`` 表示放行。
    """
    domain = browser_safety.domain_of(url)
    if not domain:
        return SiteGateVerdict(allowed=True, reason="allow", domain="")

<<<<<<< HEAD
    verdict = browser_safety.check_site(session_id, url)
=======
    conversation = _current_conversation()
    effective_session = session_id or conversation
    verdict = browser_safety.check_site(effective_session, url)
>>>>>>> origin/main
    if verdict == "allow":
        return SiteGateVerdict(allowed=True, reason="allow", domain=domain)

    if verdict == "block":
        return SiteGateVerdict(
            allowed=False,
            reason="block",
            domain=domain,
        )

<<<<<<< HEAD
    registry = browser_safety.get_confirmation_registry()
    pending = registry.create(
        session_id,
        "site_access",
        code="site_access",
        domain=domain,
        description=f"访问站点 {domain}：{url}",
        options=list(browser_safety.SITE_ACCESS_OPTIONS),
        fingerprint=f"http:{domain}",
        conversation_id=_current_conversation(),
    )
    logger.info("HTTP 出网待确认 domain=%s confirmation=%s", domain, pending.id)
=======
    # 子代理无人值守：不建挂起确认单 —— 子代理没有人类可确认，
    # 建了只会被静默丢弃或拖到超时（300s 空转的根因之一）。
    if _in_subagent():
        logger.info(
            "HTTP 出网子代理无法确认 domain=%s（返回 subagent_confirm_required）",
            domain,
        )
        return SiteGateVerdict(
            allowed=False,
            reason="subagent_confirm_required",
            domain=domain,
        )

    registry = browser_safety.get_confirmation_registry()
    pending = registry.find_pending(
        kind="site_access",
        domain=domain,
        conversation_id=conversation,
        session_id=effective_session,
    )
    if pending is None:
        pending = registry.create(
            effective_session,
            "site_access",
            code="site_access",
            domain=domain,
            description=f"访问站点 {domain}：{url}",
            options=list(browser_safety.SITE_ACCESS_OPTIONS),
            fingerprint=f"http:{domain}",
            conversation_id=conversation,
        )
        logger.info("HTTP 出网待确认 domain=%s confirmation=%s", domain, pending.id)

    # 等待窗口：仅在有对话上下文（右栏面板可裁决）时启用。
    decision = None
    wait_seconds = _resolve_wait_seconds() if conversation else 0.0
    if wait_seconds > 0:
        decision = registry.wait_for_decision(pending.id, wait_seconds)
    if decision in ("session", "always"):
        logger.info(
            "HTTP 出网确认单已放行 domain=%s decision=%s", domain, decision
        )
        return SiteGateVerdict(allowed=True, reason="allow", domain=domain)
    if decision == "deny":
        logger.info("HTTP 出网确认单被拒绝 domain=%s", domain)
        return SiteGateVerdict(allowed=False, reason="denied", domain=domain)

>>>>>>> origin/main
    return SiteGateVerdict(
        allowed=False,
        reason="confirm",
        confirmation_id=pending.id,
        domain=domain,
    )


def gate_error_message(verdict: SiteGateVerdict) -> str:
    """把判定渲染成与浏览器路径同构的错误文案。"""
    if verdict.reason == "block":
        return f"site_blocked: 用户已禁止该站点 {verdict.domain}"
<<<<<<< HEAD
=======
    if verdict.reason == "denied":
        return f"site_denied: 用户已拒绝访问该站点 {verdict.domain}"
    if verdict.reason == "subagent_confirm_required":
        return (
            f"subagent_confirm_required: 子代理无法向用户确认访问站点 "
            f"{verdict.domain}；若确需访问，请在主对话（主代理）中用 "
            "web_fetch / browser 重新发起（可弹出确认），或先由主代理把该站点"
            "放行后再把结果交给子代理。"
        )
>>>>>>> origin/main
    return (
        f"needs_confirmation: {verdict.confirmation_id} "
        f"访问站点 {verdict.domain}（请在右栏浏览器面板确认）"
    )
