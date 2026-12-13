# ruff: noqa: UP006, UP007, UP035, UP045 — release/win7 Python 3.8 兼容
"""上下文窗口解析服务（从 chat_request_policy 抽出，避免 services→api 逆向依赖）。

``resolve_effective_window`` 原先嵌在 ``backend.api.chat_request_policy`` 中，
但 ``backend.services.usage_tracker`` 也需要复用它来推算会话末条请求的实际
上下文窗口。按六边形分层 ``backend.adapters`` 不得间接引用 ``backend.api``，
services→api 的链会点亮 lint-imports hexagonal-architecture 违规。

把解析逻辑下沉到 services 层后，api 层（chat_request_policy / legacy_routes）
与 services 层（usage_tracker）都从本模块取同一真相源。
"""

from __future__ import annotations

from typing import Optional

from backend.model_catalog.context import sanitize_manual_window


def resolve_effective_window(  # noqa: PLR0911 — Task 5 priority cascade, each branch is a distinct user-facing mode
    model_id: Optional[str] = None,
    max_context: Optional[int] = None,
    request_endpoint_id: Optional[str] = None,
    auto_context: Optional[bool] = None,
) -> Optional[int]:
    """Task 5: Resolve effective context window from model catalog.

    Priority for ``endpoint_id``: request > persisted settings > None.
    Behaviour by ``auto_context`` flag (after catalog resolve):

    - ``auto_context=True``  → resolve from catalog; ``max_context``, if
      set, is applied as a safety upper bound (``min(catalog, max)``).
      This is the path that lets the UI's ``autoContext`` switch actually
      turn on catalog-driven window sizing.
    - ``auto_context=False`` → fixed cap at ``max_context`` (user pinned
      a value). Catalog caps still apply via effective_window.
    - ``auto_context=None``  → resolve from catalog (the default for
      callers that do not yet pass the field); unknown models fall back to
      the 128K conservative default (env-overridable).

    Returns ``max_context`` if the catalog cannot be resolved, else
    ``None`` so callers can decide how to fall back. 手动钉值一律先经
    ``sanitize_manual_window`` 剔除脏数据（远超任何真实窗口的值会回落
    ``model_context_window``），否则一条脏值会让所有预算线同时失效。
    """
    try:
        from backend.data.database import get_database
        from backend.data.settings_canonicalizer import to_camel
        from backend.data.settings_repo import SettingsRepository
        from backend.model_catalog.context import effective_window
        from backend.model_catalog.repository import CatalogRepository
        from backend.model_catalog.schemas import EndpointKey

        raw = SettingsRepository().get_json("app_settings")
        if not isinstance(raw, dict):
            return sanitize_manual_window(max_context, model_id)
        settings = to_camel(raw)
        endpoints = settings.get("endpoints") or []
        if not isinstance(endpoints, list):
            return sanitize_manual_window(max_context, model_id)

        # Priority: request endpoint_id > persisted settings
        endpoint_id = None
        if request_endpoint_id:
            # Verify the request endpoint_id exists in the endpoints list
            ep = next(
                (e for e in endpoints if isinstance(e, dict) and e.get("id") == request_endpoint_id),
                None,
            )
            if ep is not None:
                endpoint_id = request_endpoint_id

        if not endpoint_id:
            # Fallback to persisted settings
            selections = settings.get("modelSelections") or {}
            chat_sel = selections.get("chatModel") if isinstance(selections, dict) else None
            if isinstance(chat_sel, dict) and chat_sel.get("endpointId"):
                ep_id = chat_sel["endpointId"]
                ep = next(
                    (e for e in endpoints if isinstance(e, dict) and e.get("id") == ep_id),
                    None,
                )
                if ep is not None:
                    endpoint_id = ep_id

        if not endpoint_id or not model_id:
            return sanitize_manual_window(max_context, model_id)

        repo = CatalogRepository(get_database())
        resolved = repo.resolve(EndpointKey(endpoint_id=endpoint_id, model_id=model_id))
        # auto_context=True (UI toggle on): catalog-driven window with
        # max_context as a safety upper bound. This is the only branch
        # where the UI's autoContext switch actually reaches catalog
        # resolution — without it, the previous logic made max_context
        # always win and the toggle was inert.
        if auto_context is True:
            # effective_window(automatic=True) ignores ``fixed`` per the
            # schema contract, so the natural catalog window is returned
            # first and only then clamped to max_context. 4096 here is a
            # positive-int placeholder — its value is discarded; unknown
            # models fall back to the 128K default inside effective_window.
            window = effective_window(
                resolved.limits, automatic=True, fixed=4096,
                model_id=model_id,
            )
            if max_context:
                window = min(window, max_context)
            return window
        # auto_context=False: user explicitly pinned a value, treat as cap.
        if auto_context is False and max_context:
            return effective_window(
                resolved.limits, automatic=False, fixed=max_context,
                model_id=model_id,
            )
        # auto_context=None (or False without max_context): resolve from
        # catalog; unknown models fall back to the 128K conservative
        # default (env-overridable via SAGE_UNKNOWN_CONTEXT_WINDOW).
        return effective_window(
            resolved.limits, automatic=True, fixed=4096,
            model_id=model_id,
        )
    except Exception:
        return sanitize_manual_window(max_context, model_id)


# 私有别名 —— 与旧 import 路径 ``from backend.api.chat_request_policy import
# _resolve_effective_window`` 保持命名一致，便于存量调用方无感切换。
_resolve_effective_window = resolve_effective_window
