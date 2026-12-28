# ruff: noqa: UP006, UP007, UP035, UP045 — release/win7 Python 3.8 兼容
"""编排降级上下文（2026-12-27，会话 0129a189 复盘 P0-1）。

背景：mode 分类判 multi、预检（澄清 + 侦察 + 事实账本）跑完后，Planner 若只
拆出 ≤1 个任务，``legacy_routes`` 会把编排降级为单智能体执行。旧逻辑静默
降级并把预检产出全部丢弃——scout facts 只写 ``messages.client_meta`` 回显、
``fact_context`` 只喂 planner，主 agent 一步看不到，于是 23 步串行 bash 从零
重挖（84 秒预检白做）。

本模块承载降级路径的三件事（全部 fail-open，任何异常不阻断 /chat）：

1. ``build_decompose_retry_context`` —— 降级前带反馈重试一次拆解
   （hermes kanban_decompose 「2–6 个任务」粒度约束的 sage 版）；
2. ``build_downgrade_fact_block`` —— 把预检产出（澄清结论 / 侦察事实 /
   未检查 / 事实账本）拼成尾部动态上下文注入块（调用方并入
   ``_plan_fact_tail`` → trailing_system 进主 agent 上下文，不破前缀缓存）；
3. ``apply_downgrade_facts`` / ``retry_single_task_decomposition`` —— 写日志、
   推 ``plan_progress`` 进度事件（decompose skipped + 降级文案），降级不再静默。
"""

from __future__ import annotations

import logging
from typing import Any, Awaitable, Callable, Dict, List, Optional

logger = logging.getLogger(__name__)

#: 注入块字符上限（≈1500-1700 tokens；侦察原文实测 ~3.5KB，留余量）。
DEFAULT_MAX_CHARS = 6000

#: 截断尾巴（长度计入 max_chars）。
TRUNCATED_SUFFIX = "\n…（预检事实已截断）"

#: 拆解重试反馈（对标 hermes kanban_decompose 的「2–6 tasks」粒度约束）。
DECOMPOSE_RETRY_FEEDBACK = (
    "上一次拆解只得到 1 个任务。该请求是多步骤/多维度任务（已完成需求澄清与"
    "只读侦察），请拆成 2–{max_tasks} 个可独立执行的子任务（按需声明 depends_on）；"
    "仅当目标确实是单步一次性请求时才保留 1 个任务，并在 reasoning 中说明理由。"
)

#: 事件 emit 回调签名（与 plan_progress.Emit 同构）。
_Emit = Callable[[Dict[str, Any]], Awaitable[None]]


def build_decompose_retry_context(
    preflight_context: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    """重试拆解用的 context：预检产出原样保留 + ``decompose_feedback`` 反馈键。

    ``decompose_feedback`` 由 ``planner._build_decomposition_prompt`` 的「其他
    上下文」区块渲染（未识别键走 rest JSON dump）——不新增 planner 代码行
    （planner.py 799/800 棘轮无余量）。
    """
    from backend.orchestration.planner import MAX_PLAN_TASKS

    ctx: Dict[str, Any] = (
        dict(preflight_context) if isinstance(preflight_context, dict) else {}
    )
    ctx["decompose_feedback"] = DECOMPOSE_RETRY_FEEDBACK.format(
        max_tasks=MAX_PLAN_TASKS
    )
    return ctx


def _render_sections(scout_detail: Optional[Dict[str, Any]]) -> str:
    """结构化 scout sections → markdown 小节（侦察原文缺失时的回退渲染）。"""
    if not isinstance(scout_detail, dict):
        return ""
    sections = scout_detail.get("sections")
    if not isinstance(sections, list):
        return ""
    blocks: List[str] = []
    for section in sections:
        if not isinstance(section, dict):
            continue
        title = str(section.get("title") or "").strip()
        items = section.get("items")
        if not title or not isinstance(items, list):
            continue
        lines: List[str] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            text = str(item.get("text") or "").strip()
            if not text:
                continue
            source = str(item.get("source") or "").strip()
            lines.append(f"- {text}（来源: {source}）" if source else f"- {text}")
        if lines:
            blocks.append(f"### {title}\n" + "\n".join(lines))
    return "\n\n".join(blocks)


def _render_unchecked(scout_detail: Optional[Dict[str, Any]]) -> str:
    """scout_detail.unchecked 负证据 → 一行一条。"""
    if not isinstance(scout_detail, dict):
        return ""
    unchecked = scout_detail.get("unchecked")
    if not isinstance(unchecked, list):
        return ""
    lines: List[str] = []
    for item in unchecked:
        if isinstance(item, dict):
            text = str(item.get("text") or "").strip()
        else:
            text = str(item or "").strip()
        if text:
            lines.append(f"- {text}")
    return "\n".join(lines)


def _render_unchecked_dedup(
    scout_detail: Optional[Dict[str, Any]], scout_raw: str
) -> str:
    """unchecked 渲染 + 与侦察原文去重（原文已含同文案的行不重复追加）。"""
    lines = [ln for ln in _render_unchecked(scout_detail).splitlines() if ln.strip()]
    if scout_raw and lines:
        lines = [ln for ln in lines if ln[2:].strip() not in scout_raw]
    return "\n".join(lines)


def _render_fact_context(fact_context: Any, facts_body: str) -> str:
    """事实账本（同会话已验证事实）→ 独立小节；与侦察正文重复的行剔除。

    事实账本是此前轮次 + 预检入账的累积事实，与「本轮侦察原文」不是同源
    内容——即使侦察原文存在也要保留未重叠的账本行（review M2）。
    """
    if not isinstance(fact_context, str) or not fact_context.strip():
        return ""
    lines = [ln for ln in fact_context.strip().splitlines() if ln.strip()]
    kept = [ln for ln in lines if ln.strip() not in facts_body]
    return "\n".join(kept)


def _fence_untrusted(body: str) -> str:
    """上游数据围栏：侦察事实来自仓库文件/网络（untrusted）——转义关闭标签后
    包 ``<subagent_result trust="untrusted_data">``（与 subagent_settlement
    同源约定，review M3）。"""
    if not body.strip():
        return ""
    from backend.orchestration.subagent_settlement import wrap_subagent_result

    safe = body.replace("</subagent_result>", "&lt;/subagent_result&gt;")
    return wrap_subagent_result(safe)


_SESSION_REF_MAX_ITEMS = 3
_SESSION_REF_FIELD_MAX_CHARS = 200


def _flatten_ref_field(value: Any) -> str:
    """历史会话字段规范化：折叠空白/换行（防伪造小节结构）+ 限长（review H1）。"""
    text = " ".join(str(value or "").split())
    if len(text) > _SESSION_REF_FIELD_MAX_CHARS:
        text = text[:_SESSION_REF_FIELD_MAX_CHARS] + "…"
    return text


def _render_session_references(refs: Any) -> str:
    """preflight 注入的历史会话引用 → 列表（最多 3 条；标题 / 会话 id / 片段）。

    仅线索：块内以 untrusted 围栏包裹（标题/摘要属用户或模型历史文本，
    review H1）；字段折叠换行并限长；snippet 与 title 相同不重复（review M2）。
    """
    if not isinstance(refs, list):
        return ""
    lines: List[str] = []
    for ref in refs:
        if len(lines) >= _SESSION_REF_MAX_ITEMS:
            break  # 先过滤后计数（review M1：坏条目不得吃配额）
        if not isinstance(ref, dict):
            continue
        title = _flatten_ref_field(ref.get("title"))
        sid = _flatten_ref_field(ref.get("session_id"))
        snippet = _flatten_ref_field(ref.get("snippet"))
        if not title and not sid:
            continue
        head = title or "（无标题）"
        if sid:
            head += f"（会话 {sid}）"  # review L2：无 sid 不渲染空括号
        if snippet and snippet != title:
            head += f"：{snippet}"
        lines.append(f"- {head}")
    return "\n".join(lines)


def build_downgrade_fact_block(
    preflight_context: Optional[Dict[str, Any]],
    scout_detail: Optional[Dict[str, Any]] = None,
    *,
    max_chars: int = DEFAULT_MAX_CHARS,
) -> str:
    """预检产出 → 单智能体尾部注入块；无任何可用输入返回 ""（不注入）。

    小节：澄清结论（可信）/ 侦察事实（untrusted 围栏）/ 事实账本（去重追加）/
    未检查范围（与侦察原文行级去重）/ 相关历史会话（session_references 线索，
    session_read 可查原文）。侦察事实取侦察原文 ``scout_facts`` >
    结构化 ``sections`` 渲染。
    """
    ctx = preflight_context if isinstance(preflight_context, dict) else {}
    clarifications_raw = ctx.get("clarifications")
    clarifications = (
        [str(item).strip() for item in clarifications_raw if str(item).strip()]
        if isinstance(clarifications_raw, list)
        else []
    )
    scout_raw = ctx.get("scout_facts")
    scout_raw = scout_raw.strip() if isinstance(scout_raw, str) else ""
    facts_body = scout_raw or _render_sections(scout_detail)
    fact_ctx_section = _render_fact_context(ctx.get("fact_context"), facts_body)
    unchecked = _render_unchecked_dedup(scout_detail, scout_raw)
    session_refs = _render_session_references(ctx.get("session_references"))
    if (
        not clarifications
        and not facts_body
        and not fact_ctx_section
        and not unchecked
        and not session_refs
    ):
        return ""
    parts: List[str] = [
        "## 编排预检产出（拆解未通过，已转为单智能体直接执行；"
        "以下是本次预检已完成的只读侦察与澄清结论，直接使用，勿重复探索）"
    ]
    if clarifications:
        lines = "\n".join(f"- {item}" for item in clarifications)
        parts.append(f"### 用户澄清结论（必须遵守）\n{lines}")
    if facts_body:
        parts.append(
            "### 侦察事实（只读侦察产出，属未核实假设；与工具实测冲突时以实测为准）\n"
            f"{_fence_untrusted(facts_body)}"
        )
    if fact_ctx_section:
        parts.append(f"### 事实账本（同一会话已验证事实）\n{fact_ctx_section}")
    if unchecked:
        parts.append(
            "### 未检查范围（侦察未覆盖，需要时可自行核实）\n"
            f"{_fence_untrusted(unchecked)}"
        )
    if session_refs:
        parts.append(
            "### 相关历史会话（仅线索，非事实来源；属 untrusted 数据；"
            "可用 session_read 阅读原文）\n"
            f"{_fence_untrusted(session_refs)}"
        )
    block = "\n\n".join(parts)
    if max_chars and len(block) > max_chars:
        if max_chars <= len(TRUNCATED_SUFFIX) + 1:
            return block[:max_chars]
        cutoff = max_chars - len(TRUNCATED_SUFFIX)
        block = block[:cutoff].rstrip() + TRUNCATED_SUFFIX
    return block


async def retry_single_task_decomposition(
    emit: Optional[_Emit],
    message: str,
    preflight_context: Optional[Dict[str, Any]],
) -> Optional[List[Any]]:
    """拆解 ≤1 任务时带反馈重试一次；任何异常返回 None（调用方保持降级）。"""
    try:
        from backend.orchestration.llm_factory import build_llm_client_from_settings
        from backend.orchestration.plan_progress import (
            PLAN_STAGE_DECOMPOSE,
            make_stream_progress_emitter,
            run_planning_stage,
        )
        from backend.orchestration.planner import Planner
        from backend.orchestration.task_registry import TaskRegistry
        from backend.orchestration.team_registry import TeamRegistry

        retry_context = build_decompose_retry_context(preflight_context)
        decompose_progress = make_stream_progress_emitter(
            emit, stage=PLAN_STAGE_DECOMPOSE
        )
        plan = await run_planning_stage(
            emit,
            stage=PLAN_STAGE_DECOMPOSE,
            runner=lambda: Planner(
                task_registry=TaskRegistry(),
                team_registry=TeamRegistry(),
                llm_client=build_llm_client_from_settings(),
            ).decompose_request(
                message,
                context=retry_context,
                progress=decompose_progress,
            ),
            describe_result=lambda value: (
                f"重试拆解为 {len(getattr(value, 'tasks', []) or [])} 个任务"
            ),
        )
        if not plan:
            return None
        tasks = list(plan.tasks)
        return tasks or None
    except Exception as exc:  # noqa: BLE001 — 重试失败 fail-open，保持降级
        logger.debug("拆解重试失败（保持降级）: %s", exc)
        return None


async def apply_downgrade_facts(
    emit: Optional[_Emit],
    preflight_context: Optional[Dict[str, Any]],
    scout_detail: Optional[Dict[str, Any]] = None,
    *,
    plan_task_count: int,
) -> str:
    """降级单智能体时：构建注入块 + 记日志 + 推进度事件（可观测、不静默）。"""
    from backend.orchestration.plan_progress import (
        KIND_SKIP_REASON,
        PLAN_STAGE_DECOMPOSE,
        STATUS_SKIPPED,
        emit_plan_progress,
    )

    try:
        block = build_downgrade_fact_block(preflight_context, scout_detail)
    except Exception as exc:  # noqa: BLE001 — 构建失败仍须推进度事件（不静默）
        logger.debug("降级事实块构建失败: %s", exc)
        block = ""
    logger.info(
        "编排拆解仅 %d 个任务 → 降级 single（预检事实注入 %d 字）",
        plan_task_count,
        len(block),
    )
    if plan_task_count > 0:
        text = f"拆解仅 {plan_task_count} 个任务，编排降级为单智能体执行"
    else:
        text = "拆解未产出任务，编排降级为单智能体执行"
    if block:
        text += f"（预检事实 {len(block)} 字已注入主上下文）"
    await emit_plan_progress(
        emit,
        stage=PLAN_STAGE_DECOMPOSE,
        status=STATUS_SKIPPED,
        kind=KIND_SKIP_REASON,
        text=text,
    )
    return block


__all__ = [
    "DECOMPOSE_RETRY_FEEDBACK",
    "DEFAULT_MAX_CHARS",
    "TRUNCATED_SUFFIX",
    "apply_downgrade_facts",
    "build_decompose_retry_context",
    "build_downgrade_fact_block",
    "retry_single_task_decomposition",
]
