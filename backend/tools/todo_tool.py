"""
Todo 工具 - agent 内部任务清单（移植 claw-code execute_todo_write）

与 claw-code / Claude Code 的 TodoWrite 一致：**全量替换语义**——每次
调用用传入的 todos 列表整体替换当前会话的清单。状态保存在内存
（``todo_state`` 模块，按 session_id 隔离），不触碰用户数据，故能力
分级为 READ（见 permissions.py 注释）。

渲染输出为 markdown checklist + 计数，供前端直接展示进度。
"""

import logging
import re
from typing import Any, Dict, List, Optional

from .base import BaseTool, ToolResult, ToolSchema
from .todo_state import get_todo_store, resolve_session_id

logger = logging.getLogger(__name__)

#: claw-code 无条目数上限；sage 加 50 条守卫防止 LLM 灌爆上下文
MAX_TODO_ITEMS = 50

#: 合法状态枚举（与 Claude TodoWrite 一致）
VALID_TODO_STATUSES = ("pending", "in_progress", "completed")

#: 2026-12-06（claw-code verification_nudge 对标）：全部完成且无验证类条目时的提醒阈值。
VERIFICATION_NUDGE_MIN_ITEMS = 3

#: P2（2026-12-18）：可选依赖字段 depends_on 的条数 / 单条引用长度上限。
MAX_TODO_DEPENDS_ON = 10
MAX_TODO_DEP_REF_CHARS = 200

#: 验证类关键词 —— 命中任一即视为清单已包含验证环节，不再提醒。
#: 英文用词边界避免 latest/checkout/contest 之类子串误命中；中文补充常见同义词。
_VERIFICATION_HINT_RE = re.compile(
    r"验证|测试|复验|检查|校验|核对|审查|review"
    r"|\b(?:tests?|testing|verif\w*|checks?|checking|lint(?:ing)?|assert\w*)\b",
    re.IGNORECASE,
)

#: 模型可见的验证提醒文案。
VERIFICATION_NUDGE_TEXT = (
    "所有待办已完成，但清单中没有验证类条目；建议运行测试或复验后再收尾。"
)

#: 状态 → markdown checklist 前缀 / 后缀
_STATUS_PREFIX = {
    "pending": "- [ ] ",
    "in_progress": "- [ ] ",
    "completed": "- [x] ",
}


def validate_todos(todos: Any) -> List[str]:
    """校验 todos 参数，返回错误消息列表（空列表 = 通过）。"""
    if not isinstance(todos, list):
        return ["todos 必须是数组"]
    if not todos:
        return ["todos 不能为空"]
    if len(todos) > MAX_TODO_ITEMS:
        return [f"todos 条目数 {len(todos)} 超过上限 {MAX_TODO_ITEMS}"]

    errors: List[str] = []
    seen_content: Dict[str, int] = {}
    for index, item in enumerate(todos):
        label = f"todos[{index}]"
        if not isinstance(item, dict):
            errors.append(f"{label} 必须是对象")
            continue
        content = item.get("content")
        if not isinstance(content, str) or not content.strip():
            errors.append(f"{label}.content 必须是非空字符串")
        else:
            normalized_content = content.strip()
            if normalized_content in seen_content:
                errors.append(
                    f"{label}.content 与 todos[{seen_content[normalized_content]}] 重复"
                    "（depends_on 按 content 引用，content 必须唯一）"
                )
            else:
                seen_content[normalized_content] = index
        status = item.get("status")
        if status not in VALID_TODO_STATUSES:
            errors.append(f"{label}.status 必须是 {'/'.join(VALID_TODO_STATUSES)} 之一")
        active_form = item.get("activeForm")
        if active_form is not None and not isinstance(active_form, str):
            errors.append(f"{label}.activeForm 必须是字符串（可选字段）")
        depends_on = item.get("depends_on")
        if depends_on is not None:
            if not isinstance(depends_on, list):
                errors.append(f"{label}.depends_on 必须是字符串数组（可选字段）")
            else:
                if len(depends_on) > MAX_TODO_DEPENDS_ON:
                    errors.append(
                        f"{label}.depends_on 最多 {MAX_TODO_DEPENDS_ON} 项"
                    )
                for dep_index, dep in enumerate(depends_on):
                    if (
                        not isinstance(dep, str)
                        or not dep.strip()
                        or len(dep) > MAX_TODO_DEP_REF_CHARS
                    ):
                        errors.append(
                            f"{label}.depends_on[{dep_index}] 必须是非空字符串"
                            f"（≤{MAX_TODO_DEP_REF_CHARS} 字）"
                        )
    return errors


def unmet_dependencies(
    item: Dict[str, Any], todos: List[Dict[str, Any]]
) -> List[str]:
    """P2（2026-12-18）：返回 item 尚未满足的依赖内容列表。

    依赖按其它条目的 ``content`` 匹配；目标条目不存在或未 completed 均视为
    未满足（保守：拼写错误不被静默放行）。忽略自指与空项。
    """
    deps = item.get("depends_on")
    if not isinstance(deps, list) or not deps:
        return []
    own = str(item.get("content") or "").strip()
    status_by_content: Dict[str, str] = {}
    for other in todos:
        if not isinstance(other, dict):
            continue
        content = str(other.get("content") or "").strip()
        if content and content not in status_by_content:
            status_by_content[content] = str(other.get("status") or "")
    unmet: List[str] = []
    for dep in deps:
        if not isinstance(dep, str):
            continue
        ref = dep.strip()
        if not ref or ref == own:
            continue
        if status_by_content.get(ref) == "completed":
            continue
        if ref not in unmet:
            unmet.append(ref)
    return unmet


def render_checklist(todos: List[Dict[str, Any]]) -> str:
    """把 todos 渲染成 markdown checklist（in_progress 加进行中标记）。

    P2（2026-12-18）：未完成条目有未满足的 ``depends_on`` 依赖时追加阻塞标注。
    """
    lines = []
    for item in todos:
        status = item.get("status", "pending")
        line = _STATUS_PREFIX.get(status, "- [ ] ") + str(item.get("content", ""))
        if status == "in_progress":
            line += "（进行中）"
        if status != "completed":
            unmet = unmet_dependencies(item, todos)
            if unmet:
                shown = "、".join(unmet[:3])
                more = "…" if len(unmet) > 3 else ""
                line += f"（被阻塞：等待「{shown}」{more}完成）"
        lines.append(line)
    return "\n".join(lines)


def count_statuses(todos: List[Dict[str, Any]]) -> Dict[str, int]:
    """统计各状态条目数。"""
    counts = {"pending": 0, "in_progress": 0, "completed": 0, "total": len(todos)}
    for item in todos:
        status = item.get("status")
        if status in counts:
            counts[status] += 1
    return counts


def build_verification_nudge(todos: List[Dict[str, Any]]) -> Optional[str]:
    """全部完成且无验证类条目时返回提醒文案（claw-code verification_nudge）。

    三个条件同时满足才触发：条目数 ≥ ``VERIFICATION_NUDGE_MIN_ITEMS``、全部
    completed、没有任何 content 命中验证关键词。提醒只随工具结果下发给模型，
    不改变清单本身的存储与前端渲染。
    """
    if len(todos) < VERIFICATION_NUDGE_MIN_ITEMS:
        return None
    if not all(
        isinstance(item, dict) and item.get("status") == "completed" for item in todos
    ):
        return None
    for item in todos:
        content = item.get("content")
        if isinstance(content, str) and _VERIFICATION_HINT_RE.search(content):
            return None
    return VERIFICATION_NUDGE_TEXT


class TodoWriteTool(BaseTool):
    """Todo 清单工具 - 全量替换会话内任务列表"""

    def _build_schema(self) -> ToolSchema:
        return ToolSchema(
            name="todo_write",
            description=(
                "写入/更新当前会话的任务清单（全量替换：每次调用传入完整列表）。"
                "用于跟踪多步骤任务进度。status: pending / in_progress / completed。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "todos": {
                        "type": "array",
                        "description": f"完整任务列表（最多 {MAX_TODO_ITEMS} 条）",
                        "items": {
                            "type": "object",
                            "properties": {
                                "content": {"type": "string", "description": "任务内容"},
                                "status": {
                                    "type": "string",
                                    "enum": list(VALID_TODO_STATUSES),
                                    "description": "任务状态",
                                },
                                "activeForm": {
                                    "type": "string",
                                    "description": "进行时态描述 (可选，如 '正在分析代码')",
                                },
                                "depends_on": {
                                    "type": "array",
                                    "items": {"type": "string"},
                                    "description": (
                                        "依赖的其它待办项 content 列表（可选；依赖未完成时"
                                        "该项被阻塞，应先完成依赖项）"
                                    ),
                                },
                            },
                            "required": ["content", "status"],
                        },
                    }
                },
                "required": ["todos"],
            },
        )

    def execute(self, todos: Any = None, **kwargs) -> ToolResult:
        """
        全量替换当前会话的 todo 列表

        Args:
            todos: [{content, status, activeForm?}, ...]

        Returns:
            ToolResult；content 含 checklist（markdown）/ counts /
            session_id / replaced_count（被替换的旧条目数）。
        """
        if kwargs:
            names = ", ".join(sorted(kwargs))
            return ToolResult(
                success=False,
                error=f"未知参数: {names}（合法参数: todos）",
            )

        errors = validate_todos(todos)
        if errors:
            return ToolResult(success=False, error="；".join(errors))

        try:
            session_id = resolve_session_id()
            store = get_todo_store()
            previous = store.get(session_id) or []
            store.replace(session_id, todos)

            content: Dict[str, Any] = {
                "checklist": render_checklist(todos),
                "counts": count_statuses(todos),
                "session_id": session_id,
                "replaced_count": len(previous),
            }
            # 2026-12-06：完成前验证提醒（模型可见；不改变清单存储）。
            nudge = build_verification_nudge(todos)
            if nudge:
                content["verification_nudge"] = nudge
            return ToolResult(
                success=True,
                content=content,
            )
        except Exception as e:  # noqa: BLE001 — 工具约定：错误走 ToolResult 不抛
            logger.error("todo_write 执行失败: %s", e)
            return ToolResult(success=False, error=f"todo 写入失败: {e}")
