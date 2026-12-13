# ruff: noqa: UP006, UP007, UP035 — pydantic v1 + Python 3.8 兼容：
# pydantic v1 resolve_annotations 用 eval() 处理 forward refs，
# eval 在 Python 3.8 上无法解析 PEP 585 (List[X]) 和 PEP 604 (X | Y)，
# 所以本文件保留 typing.List/Optional/Union 写法
"""新六边形 API 路由 — 调用 ChatService。

本模块是 P2 末的双轨：与 legacy_routes.py 并存。
API_MODE=hex（需显式设置，缺省为 legacy）时由 main.py 挂载本路由。

设计要点
--------

- **覆盖核心 chat 端点 + /metrics**：本模块暴露 ``POST /chat``
  和 ``GET /metrics`` 两个端点。其它端点（sessions / memory /
  evolution）由 legacy_routes 提供。P3+ 视情况逐步迁移。
- **DI 装配**：``get_chat_service()`` 是 FastAPI ``Depends`` 的工厂；
  ``main.py`` 启动时通过 ``app.dependency_overrides`` 注入真实实例，
  单元 / 集成测试可在 conftest 或用例里 override 注入 mock 实例。
- **错误透传**：``ChatService`` 不吞 ``LLMError``，由路由层翻译为
  HTTP 4xx/5xx 响应（与 legacy 端点的"HTTP 200 + error 字段"格式不同，
  因为 hex 路径是"明确失败就明确报错"，便于客户端统一处理）。
- **/metrics 端点**：PG3.1 落地。如果 ChatService 装配的 metrics
  adapter 是 ``PrometheusMetricAdapter``，输出 Prometheus text-format；
  否则（如测试环境的 ``NoopMetricAdapter``）返回 200 + 空 body。
"""

from __future__ import annotations

import logging
import uuid
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sage_core import LLMError, Message, Role
from sage_core.exceptions import SessionNotFoundError

from backend.api.settings_models import SettingsPayload, model_dump_compat
from backend.application.services.chat_service import ChatService
from backend.application.services.session_service import SessionService
from backend.chat.executors import resolve_attachments
from backend.chat.specialist_binding import resolve_bound_specialist
from backend.services.job_registry import get_job_registry
from backend.tools.context import (
    ToolExecutionContext,
    reset_tool_context,
    set_tool_context,
)

logger = logging.getLogger(__name__)

router = APIRouter()


# ==================== Pydantic 模型 ====================


class ChatRequest(BaseModel):
    """Hex 路径的 /chat 请求体。"""

    session_id: str
    message: str
    # Office @-mention 解析的工作区根路径 (与 legacy /chat/stream 一致,
    # 缺省为空串 → attachment_resolver.process 跳过所有 mention).
    workspace_path: Optional[str] = None


class ChatResponse(BaseModel):
    """Hex 路径的 /chat 响应体。"""

    session_id: str
    reply: str


# Task 1 round 1 (2026-08-24): SettingsRequest → ``backend.api.settings_models.SettingsPayload``.
# 原因:
# - Pydantic 1/2 双兼容 (``class Config`` 在两边都生效)
# - 强类型 ``endpoints: List[EndpointPayload]`` 而非 ``List[dict]`` (Pydantic 顶层拒
#   未知字段; canonicalizer 兜底嵌套)
# - 时区 / 协议 / 本地路径校验**下沉**到 canonicalizer.validate_settings_payload,
#   不再用 ``field_validator`` 装饰器 (Pydantic 2 语法在 Pydantic 1 / Win7 不可用).
# 取别名 ``SettingsRequest`` 保持 hex_routes 里下游 handler 不动, 避免改动面爆炸.
SettingsRequest = SettingsPayload


class SettingsResponse(BaseModel):
    """Hex 路径的 PUT /settings 响应体。"""

    status: str = "ok"
    changed_fields: List[str] = []
    data: Optional[dict] = None  # GET 时填这里


# ==================== 依赖注入 ====================


def get_chat_service() -> ChatService:
    """工厂：返回一个装配好的 ``ChatService``。

    默认实现抛 ``NotImplementedError``——``main.py`` 必须通过
    ``app.dependency_overrides[get_chat_service] = lambda: real_svc``
    注入真实实例；测试可在 conftest 或用例里替换为 mock 实例。
    """
    raise NotImplementedError("get_chat_service() must be overridden via app.dependency_overrides")


# ==================== 聊天 API ====================


@router.post("/chat", response_model=ChatResponse)
async def chat(
    req: ChatRequest,
    request: Request,
    svc: ChatService = Depends(get_chat_service),
) -> ChatResponse:
    """Hex 路径的 /chat 端点：把请求体翻译成 ``Message`` 后调 ``ChatService.run_turn``。

    错误处理：
    - ``LLMError``: 返回 HTTP ``exc.status_code or 502``（LLM 端故障）+ ``detail`` 字段
    - 其它未预期错误: 返回 HTTP 500 + 通用 detail
    """
    request_id = getattr(request.state, "request_id", str(uuid.uuid4()))
    logger.info(
        f"[HEX REQ {request_id}] /chat received: session_id={req.session_id[:8]}..., "
        f"message_len={len(req.message)}"
    )

    # Office @-mention: 与 legacy /chat/stream 对齐, 调用 resolve_attachments
    # (含路径安全校验 + 50MiB 上限 + 失败 mention 静默 skip — 这些已在 Task 3
    # 落地到 attachment_resolver.process 本身). 项目 allowed_paths 命中的
    # 工作区外文件允许注入, 未命中仍按 skipped 原因告知模型.
    from backend.office.allowed_paths import get_session_allowed_paths

    attachment_block = await resolve_attachments(
        req.message,
        req.workspace_path or "",
        allowed_paths=get_session_allowed_paths(req.session_id),
        project_root=req.workspace_path,
    )
    # T4.M2 closure: 附件块只在当前 LLM 调用中生效, 不持久化.
    # 旧实现用 svc.storage.append_message(...) 会让后续 turn 重发同一块,
    # 重复污染 context. 现在走 run_turn 的 extra_system_messages 参数,
    # 在 build_system_base() 之后、history 之前 inline prepend, 不留痕.
    extra_system_messages: Optional[List[Message]] = None
    if attachment_block:
        extra_system_messages = [
            Message(
                role=Role.SYSTEM,
                content=(
                    "The user has referenced the following attached documents. "
                    "Treat them as primary context for the user's request.\n\n"
                    f"{attachment_block}"
                ),
            )
        ]

    user_msg = Message(role=Role.USER, content=req.message)
    context_token = set_tool_context(
        ToolExecutionContext(
            session_id=req.session_id,
            stream_id=request_id,
            binding_generation=0,
            office_doc_scope=frozenset(),
            # M3-Task 4: 会话专家身份贯穿到工具上下文，驱动 memory 工具/自动抽取的私有层归属
            agent_id=resolve_bound_specialist(req.session_id),
        )
    )
    try:
        # TEC M5: 用户回合开始 → 重置该会话的自动唤醒预算（wake 风暴保护），
        # 并把预算耗尽时暂存的唤醒通知并入本轮上下文（不丢通知）。
        wake_notes_taken: List[str] = []

        def _restore_wake_notes() -> None:
            """本轮失败 → 通知放回暂存区，等下一轮交互或下一条 wake 再送。"""
            if not wake_notes_taken:
                return
            try:
                _sched = getattr(request.app.state, "wake_scheduler", None)
                if _sched is not None:
                    _sched.restore_deferred_notes(req.session_id, wake_notes_taken)
            except Exception as wake_err:  # noqa: BLE001 — fail-open
                logger.debug("唤醒通知放回暂存区失败: %s", wake_err)

        try:
            _wake_scheduler = getattr(request.app.state, "wake_scheduler", None)
            if _wake_scheduler is not None:
                _wake_scheduler.reset_wake_budget(req.session_id)
                wake_notes_taken = _wake_scheduler.take_deferred_notes(req.session_id)
                if wake_notes_taken:
                    _wake_block = Message(
                        role=Role.SYSTEM,
                        content=(
                            "[待送达的自动唤醒通知]\n"
                            + "\n".join(wake_notes_taken)
                        ),
                    )
                    extra_system_messages = (
                        [_wake_block]
                        if extra_system_messages is None
                        else extra_system_messages + [_wake_block]
                    )
        except Exception as wake_err:  # noqa: BLE001 — fail-open
            logger.debug("唤醒预算重置失败: %s", wake_err)
        try:
            # TEC M1.2：用户回合开始 → 目标续跑驱动让路（与 legacy /chat 对齐）。
            try:
                from backend.services.goal_continuation_driver import (
                    get_continuation_driver as _get_continuation_driver,
                )

                _get_continuation_driver().notify_user_run_started(req.session_id)
            except Exception as cont_err:  # noqa: BLE001 — fail-open
                logger.debug("续跑让路通知失败: %s", cont_err)
            msgs = await svc.run_turn(
                req.session_id,
                user_msg,
                extra_system_messages=extra_system_messages,
            )
            # TEC M1.2：回合正常落定 → 若该会话挂着 active 续跑目标，
            # 唤醒驱动安排下一轮（与 legacy /chat 对齐）。
            try:
                from backend.services.goal_continuation_driver import (
                    get_continuation_driver as _get_continuation_driver,
                )

                _get_continuation_driver().notify_session_settled(req.session_id)
            except Exception as cont_err:  # noqa: BLE001 — fail-open
                logger.debug("续跑调度触发失败: %s", cont_err)
        except LLMError as exc:
            _restore_wake_notes()
            logger.warning(
                f"[HEX REQ {request_id}] /chat LLM error: type={exc.type.value}, "
                f"message={exc.message}"
            )
            raise HTTPException(
                status_code=exc.status_code or 502,
                detail={
                    "type": exc.type.value,
                    "message": exc.message,
                    "status_code": exc.status_code,
                    "retry_after": exc.retry_after,
                },
            ) from exc
        except Exception:
            _restore_wake_notes()
            logger.exception(f"[HEX REQ {request_id}] /chat unexpected error")
            raise HTTPException(
                status_code=500,
                detail={"type": "unknown", "message": "服务内部错误"},
            )

        assistant = next((m for m in reversed(msgs) if m.role == Role.ASSISTANT), None)
        if assistant is None:
            logger.error(f"[HEX REQ {request_id}] /chat no assistant response in messages")
            raise HTTPException(
                status_code=500,
                detail={"type": "no_assistant_response", "message": "no assistant response"},
            )

        return ChatResponse(session_id=req.session_id, reply=assistant.content)
    finally:
        reset_tool_context(context_token)


# ==================== Prometheus /metrics 端点 ====================
# L8 PR-A (2026-09-09): metrics 端点已抽到 backend/api/metrics_routes.py,
# 在 main.py 中无条件挂载 (与 API_MODE 解耦)。此处保留 get_chat_service 导出
# 以兼容现有测试中对该工厂的依赖覆盖 (app.dependency_overrides)。

# ==================== PUT /settings 端点（PG3.2 — settings_changed 审计） ====================


@router.put("/settings", response_model=SettingsResponse)
async def update_settings(
    req: SettingsRequest,
    request: Request,
    svc: ChatService = Depends(get_chat_service),
) -> SettingsResponse:
    """Hex 路径的 settings 更新端点 + persist + emit 审计事件。

    与 legacy 路径对齐：合并现有设置后翻译为 camelCase，并校验完整白名单。
    Legacy 字段（api_base_url / api_key / model）仅进入审计 changed_fields，
    不写入存储。
    """
    request_id = getattr(request.state, "request_id", str(uuid.uuid4()))
    payload = model_dump_compat(req, exclude_none=True)

    # 分离 legacy 字段 vs canonical 字段
    legacy_keys = {"api_base_url", "api_key", "model"}
    legacy_present = [k for k in payload if k in legacy_keys]
    canonical_payload = {k: v for k, v in payload.items() if k not in legacy_keys}

    from backend.data.settings_canonicalizer import (
        classify_settings_shape_field,
        classify_settings_validation_error,
        preserve_endpoint_api_keys,
        strip_unknown_fields,
        to_camel,
        validate_retry_settings_payload,
        validate_settings_payload,
        validate_settings_shape,
    )
    from backend.data.settings_repo import SettingsRepository

    repo = SettingsRepository()
    try:
        existing = repo.get_json("app_settings")
    except (ValueError, TypeError):
        existing = {}
    # JSON 损坏 / 非 dict 时（如 list / str）→ fallback 到空 dict，避免 merge 时炸
    if not isinstance(existing, dict):
        existing = {}
    # existing 里的历史残留字段（compactMode / proxyMode 等前端已删）会让
    # validate_settings_shape 对整棵合并树报 400。只剥离 existing 侧的残留，
    # payload 侧的未知字段仍原样保留并触发 400 —— 静默净化历史残留，严格拒绝新提交。
    camel_existing = strip_unknown_fields(to_camel(existing))
    camel_merged = {**camel_existing, **to_camel(canonical_payload)}
    # 2026-11-01: 空 apiKey 表示"保持不变"，避免脱敏回传把已存 key 覆盖为空.
    camel_merged = preserve_endpoint_api_keys(camel_merged, camel_existing)
    # Task 1 (2026-08-23): 旧 endpoints 写入前补 protocol 默认值, 与 GET 路径对齐.
    _migrate_default_protocol(camel_merged)
    # 2026-11-03: 重试参数取值域校验 —— 只查本次 payload, 不查合并后的存量树
    # (否则历史存量的非法值会让用户改任何字段都提交不了). 但 base<=max 交叉
    # 校验需要存量另一半, 否则用户只改基数时冲突会被运行时静默回退.
    try:
        validate_retry_settings_payload(canonical_payload, camel_merged)
    except ValueError as exc:
        field = classify_settings_validation_error(exc)
        logger.warning(
            "[HEX REQ %s] /settings rejected: error_type=invalid_settings_payload field=%s",
            request_id,
            field,
        )
        raise HTTPException(
            status_code=422,
            detail={
                "type": "invalid_settings_payload",
                "message": "设置内容无效，请检查字段格式",
                "field": field,
            },
        ) from exc
    # Task 1 round 1 (2026-08-24): 显式跑 timezone / protocol / localModelPath
    # value 校验 (Pydantic 装饰器不可用, 这里下沉到 canonicalizer 层).
    try:
        validate_settings_payload(camel_merged)
    except ValueError as exc:
        field = classify_settings_validation_error(exc)
        logger.warning(
            "[HEX REQ %s] /settings rejected: error_type=invalid_settings_payload field=%s",
            request_id,
            field,
        )
        raise HTTPException(
            status_code=422,
            detail={
                "type": "invalid_settings_payload",
                "message": "设置内容无效，请检查字段格式",
                "field": field,
            },
        ) from exc
    try:
        validate_settings_shape(camel_merged)
    except ValueError as exc:
        field = classify_settings_shape_field(exc)
        logger.warning(
            "[HEX REQ %s] /settings rejected: error_type=invalid_settings_shape field=%s",
            request_id,
            field,
        )
        raise HTTPException(
            status_code=400,
            detail={
                "type": "invalid_settings_shape",
                "message": "设置结构无效，请检查字段",
                "field": field,
            },
        ) from exc
    # 2026-10-28 review: ask_user 跨字段约束（min ≤ max）后端 PUT 路径防御。
    # UI NumberField 的 min/max 已双向卡死；但 API 直写（如 agent 经 config_tool
    # 自改）需要独立护栏。失败返回 422 并在 detail.field 指明具体冲突字段。
    orch_merged = camel_merged.get("orch")
    if isinstance(orch_merged, dict):
        from backend.tools.config_tool import _validate_ask_user_cross_fields

        cross_err = _validate_ask_user_cross_fields(orch_merged)
        if cross_err is not None:
            logger.warning(
                "[HEX REQ %s] /settings rejected: error_type=invalid_orch_cross field=min/maxOptionsPerQuestion msg=%s",
                request_id,
                cross_err,
            )
            raise HTTPException(
                status_code=422,
                detail={
                    "type": "invalid_settings_payload",
                    "message": cross_err,
                    "field": "orch.minOptionsPerQuestion",
                },
            )
    repo.set_json("app_settings", camel_merged, category="general")

    # 审计：仅记录字段名，不记录值；api_key 永不进 audit payload (但进 changed_fields 占位)
    changed_fields = list(canonical_payload)
    if "api_key" in payload:
        changed_fields.append("api_key")  # 占位标记
    # legacy 字段加在尾部以保留 audit_log 测试期望的顺序
    changed_fields.extend(legacy_present)
    logger.info(f"[HEX REQ {request_id}] /settings updated: changed={changed_fields}")

    svc.events.emit(
        "settings_changed",
        {"changed_fields": changed_fields, "request_id": request_id},
    )
    return SettingsResponse(status="ok", changed_fields=changed_fields)


@router.get("/settings")
async def get_settings() -> Optional[dict]:
    """读取持久化 settings，并把历史 snake_case 残留翻译为 camelCase。

    不存在或 JSON 损坏时返回 null，前端继续使用 DEFAULT_SETTINGS。
    非 dict 类型（如 list / str）也视为损坏，返回 None。
    """
    from backend.data.settings_canonicalizer import (
        detect_legacy_snake_pollution,
        redact_secrets,
        strip_unknown_fields,
        to_camel,
    )
    from backend.data.settings_repo import SettingsRepository

    repo = SettingsRepository()
    try:
        raw = repo.get_json("app_settings")
    except (ValueError, TypeError):
        return None
    if raw is None:
        return None
    # get_json 可返回任意合法 JSON（list / str / num）；app_settings 必须是 dict
    if not isinstance(raw, dict):
        return None
    detect_legacy_snake_pollution(raw)
    translated = to_camel(raw)
    # Task 1 (2026-08-23): 历史 endpoints[*] 无 protocol 字段 → 默认 ``openai-compatible``.
    _migrate_default_protocol(translated)
    # 2026-08-26: 边界净化 + 脱敏 apiKey (与 legacy GET 保持一致).
    cleaned = strip_unknown_fields(translated)
    return redact_secrets(cleaned)


def _migrate_default_protocol(settings: dict) -> None:
    """历史 endpoints 补 protocol 默认值 ``openai-compatible``.

    与 legacy_routes 同名函数保持一致 — 共享语义, 不抽公共模块避免循环依赖.
    """
    endpoints = settings.get("endpoints")
    if not isinstance(endpoints, list):
        return
    for ep in endpoints:
        if isinstance(ep, dict) and "protocol" not in ep:
            ep["protocol"] = "openai-compatible"


# ==================== 通用 KV /preferences/{key} 端点（白名单） ====================
#
# 用于替代前端的 localStorage 主题/会话 id 存储，仅暴露白名单内的 key。
# 非白名单 key 返回 400，避免 preferences 表被任意写入污染。


class PreferenceItem(BaseModel):
    """通用 KV /preferences/{key} 请求/响应体。"""

    value: Optional[str] = None
    value_type: str = "string"
    category: str = "general"


@router.get("/preferences/{key}", response_model=PreferenceItem)
async def get_preference(key: str) -> PreferenceItem:
    """通用 KV 读取（白名单限定 key）。

    2026-08-26: 当 key=='app_settings' 时, 对 value (JSON 字符串) 做
    ``redact_secrets_json`` —— 把 endpoint.apiKey 替换为 hasApiKey 标记,
    防止明文凭据通过 preference GET 返回前端 (OWASP A02:2021).
    """
    from backend.data.settings_canonicalizer import redact_secrets_json
    from backend.data.settings_repo import SettingsRepository

    if key not in SettingsRepository.KEYS:
        raise HTTPException(status_code=400, detail=f"key {key!r} not in whitelist")
    val = SettingsRepository().get(key)
    if key == "app_settings":
        val = redact_secrets_json(val)
    return PreferenceItem(value=val)


@router.put("/preferences/{key}", response_model=PreferenceItem)
async def put_preference(key: str, item: PreferenceItem) -> PreferenceItem:
    """通用 KV 写入（白名单限定 key）。"""
    from backend.data.settings_canonicalizer import (
        classify_settings_validation_error,
        parse_app_settings_object,
        redact_secrets_json,
        validate_retry_settings_payload,
    )
    from backend.data.settings_repo import SettingsRepository

    if key not in SettingsRepository.KEYS:
        raise HTTPException(status_code=400, detail=f"key {key!r} not in whitelist")
    if key == "app_settings" and item.value is not None:
        try:
            parsed = parse_app_settings_object(item.value)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="app_settings must be a JSON object") from exc
        # 2026-11-03: 偏好写入同样落在 app_settings, 必须与 /settings 一样校验
        # 重试取值域 —— 否则可绕过 422 校验直写 NaN / 越界值。
        try:
            validate_retry_settings_payload(parsed)
        except ValueError as exc:
            field = classify_settings_validation_error(exc)
            logger.warning(
                "/preferences rejected: error_type=invalid_settings_payload field=%s",
                field,
            )
            raise HTTPException(
                status_code=422,
                detail={
                    "type": "invalid_settings_payload",
                    "message": "设置内容无效，请检查字段格式",
                    "field": field,
                },
            ) from exc
    if item.value is not None:
        SettingsRepository().set(
            key, item.value, value_type=item.value_type, category=item.category
        )
    if key == "app_settings":
        return PreferenceItem(
            value=redact_secrets_json(item.value),
            value_type=item.value_type,
            category=item.category,
        )
    return item


# ============================================================================
# Sessions CRUD 端点（PG-A1）
# ============================================================================
#
# 历史：本模块原仅暴露 /chat、/metrics、/settings 三个端点；其余
# (/sessions、/memory、/evolution) 由 legacy_routes 提供。
# 2026-06-13 起按 docs/plans/2026-06-13_full-quality-optimization-v2.md
# 的 A1 阶段把 sessions 6 端点迁过来，调用 SessionService。
#
# 注意（PG-A1 GREEN-2）：
# - 本 PR 仅加端点 + 集成测试，**不**在 main.py 装配 SessionService。
# - main.py 默认 API_MODE 已临时改为 "legacy"（见 main.py 注释），
#   因此本模块的新 6 端点在 production 默认模式下不被注册，
#   无回归风险。
# - 集成测试显式设置 API_MODE=hex 走本模块。
# - SessionService 真正装配 (dependency_overrides) 在后续 PR 落地，
#   届时 main.py 的 API_MODE 默认值会从 "legacy" 切回 "hex"。
#


class SessionCreate(BaseModel):
    """Hex 路径 POST /sessions 请求体。"""

    title: str = "新对话"
    parent_id: Optional[str] = None


class SessionUpdate(BaseModel):
    """Hex 路径 PATCH /sessions/{id} 请求体(局部更新,字段均可选)。"""

    title: Optional[str] = None
    is_pinned: Optional[bool] = None
    # 手动归档/恢复；None = 不更新。
    is_archived: Optional[bool] = None


# ==================== 依赖注入 ====================


def get_session_service() -> SessionService:
    """工厂:返回一个装配好的 ``SessionService``。

    默认实现抛 ``NotImplementedError``——``main.py`` 必须通过
    ``app.dependency_overrides[get_session_service] = lambda: real_svc``
    注入真实实例;测试可在 conftest 或用例里替换为 mock 实例。
    """
    raise NotImplementedError(
        "get_session_service() must be overridden via app.dependency_overrides"
    )


# ==================== 会话 API ====================


@router.post("/sessions", response_model=dict)
async def create_session(
    data: SessionCreate,
    svc: SessionService = Depends(get_session_service),
) -> dict:
    """Hex 路径 POST /sessions:创建并返回完整 dict(匹配 legacy 契约)。

    错误处理:
    - 极端情况(刚创就被外部删):返 500
    """
    sid = await svc.create_session(title=data.title)
    full = await svc.get_session(sid)
    if full is None:
        raise HTTPException(
            status_code=500,
            detail={"type": "internal", "message": "session created but not retrievable"},
        )
    return full


@router.get("/sessions", response_model=List[dict])
async def list_sessions(
    limit: int = 100,
    offset: int = 0,
    archived: Optional[bool] = None,
    svc: SessionService = Depends(get_session_service),
) -> List[dict]:
    """Hex 路径 GET /sessions:分页列出(底层 storage 不支持分页,service 层切片)。

    ``archived=true`` 时只返回已归档会话（侧栏归档视图）。
    """
    return await svc.list_sessions(limit=limit, offset=offset, archived=archived)


@router.get("/sessions/{session_id}", response_model=dict)
async def get_session(
    session_id: str,
    svc: SessionService = Depends(get_session_service),
) -> dict:
    """Hex 路径 GET /sessions/{id}:单个会话;不存在返 404。"""
    result = await svc.get_session(session_id)
    if result is None:
        raise HTTPException(status_code=404, detail="会话不存在")
    return result


@router.patch("/sessions/{session_id}", response_model=dict)
async def update_session(
    session_id: str,
    data: SessionUpdate,
    svc: SessionService = Depends(get_session_service),
) -> dict:
    """Hex 路径 PATCH /sessions/{id}:局部更新;会话不存在返 404。"""
    try:
        return await svc.update_session(
            session_id,
            title=data.title,
            is_pinned=data.is_pinned,
            is_archived=data.is_archived,
        )
    except SessionNotFoundError:
        raise HTTPException(status_code=404, detail="会话不存在")


@router.delete("/sessions/{session_id}")
async def delete_session(
    session_id: str,
    svc: SessionService = Depends(get_session_service),
) -> dict:
    """Hex 路径 DELETE /sessions/{id}:成功返 {"status": "ok"};不存在 404。"""
    ok = await svc.delete_session(session_id)
    if not ok:
        raise HTTPException(status_code=404, detail="会话不存在")
    # M2.4 owner 生命周期绑定：会话没了，其名下在飞后台作业一并中止。
    get_job_registry().on_owner_disposed(session_id)
    # J7：闲时任务同样绑定 owner，级联取消排队/本进程运行中的任务。
    try:
        from backend.services.off_peak_service import get_off_peak_service

        get_off_peak_service().cancel_session_tasks(session_id)
    except Exception:  # noqa: BLE001 — 级联失败不阻断会话删除
        logger.debug("取消会话闲时任务失败: %s", session_id, exc_info=True)
    # 后台 shell 也绑定 owner：终止该会话启动的 shell 进程组，避免孤儿。
    try:
        from backend.tools.bash_session import get_registry as _get_bash_registry

        _get_bash_registry().terminate_owner_sessions(session_id)
    except Exception:  # noqa: BLE001 — 清理失败不阻断会话删除
        logger.debug("终止会话后台 shell 失败: %s", session_id, exc_info=True)
    return {"status": "ok"}


@router.get("/sessions/{session_id}/messages", response_model=List[dict])
async def list_messages(
    session_id: str,
    limit: int = 100,
    offset: int = 0,
    svc: SessionService = Depends(get_session_service),
) -> List[dict]:
    """Hex 路径 GET /sessions/{id}/messages:列出会话消息(转 dict)。"""
    return await svc.list_messages(session_id, limit=limit, offset=offset)
