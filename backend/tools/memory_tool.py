# ruff: noqa: UP006, UP007, UP035 — release/win7 Python 3.8 兼容，保留 typing 注解
"""
Memory 工具 - 记忆系统操作

Task 2 (Win7 parity) 修复要点
=============================

- ``MemorySaveTool.execute`` 不再 ``new_event_loop().run_until_complete()`` —
  它直接调 ``MemoryManager.memorize(...)`` 同步方法,返回记忆 ID。原实现
  来自 Win7 packaged 后端的运行时错误:"cannot run the event loop while
  another loop is running"。
- ``MemorySearchTool.execute`` 不再调 ``manager.remember(query=...)``(会触发
  ``TypeError: remember() got an unexpected keyword argument 'query'``),
  改为调 ``MemoryManager.search_memories(query, memory_type, limit)``。
  ``memory_type='all'`` / ``''`` / ``None`` 都映射为 ``None``;
  ``limit`` clamp 到 ``[1, 100]``,默认 20。
"""

import contextlib
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

from backend.domain.risk import RiskClass
from backend.domain.tool_policy import ToolPolicy
from backend.scheduler.evolution_trigger import notify_memory_write_soon
from backend.tools.context import current_tool_context

from .base import BaseTool, ToolResult, ToolSchema

# 避免循环导入
if TYPE_CHECKING:
    pass

#: 内部记忆工具类型元组。production 注入点（``SageAgent`` 构造器、
#: ``InprocToolAdapter`` 构造器）和回归测试都从这一处导入，避免
#: 在多个文件里写重复的 ``(MemorySearchTool, MemorySaveTool)`` 字面量。
#: 实际取值在文件末尾赋值（这两个类在下方定义）。
MEMORY_TOOL_TYPES: Tuple[type, ...] = ()


def _ensure_memory(tool: Any) -> Any:
    """M11 (2026-12-26): 惰性回退全局 MemoryManager 单例。

    ``SageAgent(bare=True)`` 构造后才换装只读注册表（scout / agent 子代理）——
    构造器 ``inject_memory_manager`` 的注入时机已过，记忆工具保持未初始化
    （f62999e2：scout ``memory_search`` 报"记忆管理器未初始化"）。首次调用
    惰性取全局单例；取不到时保持原错误。返回解析后的 manager。
    """
    if getattr(tool, "memory", None) is not None:
        return tool.memory
    try:
        from backend.memory.registry import get_memory_manager

        tool.memory = get_memory_manager()
    except Exception:  # noqa: BLE001 — 回退失败保持"未初始化"错误
        return None
    return tool.memory


def inject_memory_manager(registry, memory_manager) -> int:
    """遍历 registry，把 ``memory_manager`` 灌进所有记忆工具。

    仅通过 ``ToolRegistry`` 的公开 API（``list_names()`` + ``get(name)``）
    访问工具实例，不触碰私有字典。这是 ``SageAgent`` 构造器、
    ``InprocToolAdapter`` 默认构造路径共享的注入点。

    Args:
        registry: ``ToolRegistry`` 实例。
        memory_manager: ``MemoryManager``（或测试用 fake）。可空但通常
            非空——调用方需自己决定是否在 manager 缺失时跳过。

    Returns:
        实际被注入的工具数（== ``MEMORY_TOOL_TYPES`` 命中数）。
    """
    injected = 0
    for name in registry.list_names():
        tool = registry.get(name)
        if isinstance(tool, MEMORY_TOOL_TYPES):
            tool.set_memory_manager(memory_manager)
            injected += 1
    return injected


#: ``MemorySearchTool.execute`` 中 ``limit`` 参数的下界（含）。
#: ``search_memories`` 在 ``LIMIT 0`` 时静默返回空数组,与"clamp 到 1"语义不同。
MIN_SEARCH_LIMIT = 1
#: ``MemorySearchTool.execute`` 中 ``limit`` 参数的上界（含）。
#: 防止恶意/手抖传 99999 触发整表扫描 + 内存爆。
MAX_SEARCH_LIMIT = 100
#: ``MemorySearchTool.execute`` 中 ``limit`` 的默认值。
DEFAULT_SEARCH_LIMIT = 20
#: ``memory_type`` 在不同入口（tool args / IPC / URL 参数）下都用 'all' 作为
#: "全部"的统一哨兵;映射到 ``MemoryManager.search_memories(memory_type=None)``
#: 的契约。空串 / None 视作等价。
SEARCH_TYPE_ALL = "all"
SEARCH_MEMORY_TYPES = ("all", "working", "episodic", "semantic")
SAVE_MEMORY_TYPES = ("auto", "working", "episodic", "semantic")
#: P1 作用域轴：session = 旧行为（会话内检索）；其余三个值走作用域轴
#: 跨会话检索（project 需当前会话绑定 workspace，否则返回空）。
SEARCH_MEMORY_SCOPES = ("session", "project", "user", "global")
#: ``memory_save`` 的 scope 白名单;``auto`` = 由存储层按会话绑定判定。
SAVE_MEMORY_SCOPES = ("auto", "user", "project", "global")


class MemorySearchTool(BaseTool):
    """记忆搜索工具。

    Task 2 修复后直接调同步的 ``MemoryManager.search_memories``,
    不再调 ``remember``(无 ``query`` kwarg)和 ``new_event_loop``。
    """

    def __init__(
        self,
        memory_manager: Any = None,
        memory: Any = None,
        policy: Optional[ToolPolicy] = None,
    ) -> None:
        """构造器接受 ``memory_manager``(旧)与 ``memory``(新 brief)两种命名。

        新 brief 默认用 ``memory=``;旧注入路径仍是 ``memory_manager=``。
        两个都给 ``None`` 时优先用 ``memory``(新风格),都为空则工具保持未初始化。
        """
        super().__init__(policy=policy)
        # 新旧兼容: ``memory=`` 优先, 缺省回退 ``memory_manager=``
        self.memory = memory if memory is not None else memory_manager

    def set_memory_manager(self, memory_manager):
        """设置记忆管理器(旧名, 兼容 SageAgent 注入路径)。"""
        self.memory = memory_manager

    def _build_schema(self) -> ToolSchema:
        return ToolSchema(
            name="memory_search",
            description="搜索记忆内容",
            parameters={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "搜索查询"},
                    "memory_type": {
                        "type": "string",
                        "enum": ["all", "working", "episodic", "semantic"],
                        "description": "记忆类型 (默认 all)",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "返回数量 (默认 20, 上限 100)",
                    },
                    "scope": {
                        "type": "string",
                        "enum": ["session", "project", "user", "global"],
                        "description": (
                            "检索作用域: session=当前会话(默认); "
                            "project=本项目全部会话的记忆; "
                            "user=用户级记忆(跨项目可见); global=全局共享知识"
                        ),
                    },
                },
                "required": ["query"],
            },
        )

    @staticmethod
    def _normalize_memory_type(memory_type: Optional[str]) -> Optional[str]:
        """Validate and normalize the supported search memory types."""
        if memory_type is None or memory_type == "":
            return None
        if memory_type not in SEARCH_MEMORY_TYPES:
            raise ValueError("不支持的搜索记忆类型")
        if memory_type == SEARCH_TYPE_ALL:
            return None
        return memory_type

    @staticmethod
    def _clamp_limit(limit: Optional[int]) -> int:
        """``[1, 100]`` clamp, 缺省 20。

        旧默认值是 5, 新默认值是 20(对齐后端 ``/memory/search`` 端点)。
        """
        try:
            n = int(limit) if limit is not None else DEFAULT_SEARCH_LIMIT
        except (TypeError, ValueError):
            return DEFAULT_SEARCH_LIMIT
        if n < MIN_SEARCH_LIMIT:
            return MIN_SEARCH_LIMIT
        if n > MAX_SEARCH_LIMIT:
            return MAX_SEARCH_LIMIT
        return n

    def execute(
        self,
        query: str,
        memory_type: Optional[str] = SEARCH_TYPE_ALL,
        limit: int = DEFAULT_SEARCH_LIMIT,
        scope: Optional[str] = "session",
        **kwargs: Any,
    ) -> ToolResult:
        """
        搜索记忆

        Args:
            query: 搜索查询
            memory_type: ``all``/空串/None 视作 "全部类型";其余原样转发
                到 ``MemoryManager.search_memories``。
            limit: 返回数量, clamp 到 ``[1, 100]``, 默认 20。
            scope: ``session``(默认)/空 维持会话内检索; ``project`` /
                ``user`` / ``global`` 走 P1 作用域轴跨会话检索。
        """
        if _ensure_memory(self) is None:
            return ToolResult(success=False, error="记忆管理器未初始化")

        try:
            normalized_type = self._normalize_memory_type(memory_type)
            clamped_limit = self._clamp_limit(limit)
            context = current_tool_context()
            if context is None:
                return ToolResult(success=False, error="记忆搜索需要可信会话上下文")

            normalized_scope = (scope or "session").strip().lower()
            if normalized_scope not in SEARCH_MEMORY_SCOPES:
                return ToolResult(success=False, error="不支持的检索作用域")
            cross_session = normalized_scope != "session"

            search_kwargs: Dict[str, Any] = {
                "session_id": context.session_id,
                # M3-Task 4: 透传专家身份，让存储层按 agent_id ∪ shared 过滤
                "agent_id": context.agent_id,
            }
            if cross_session:
                search_kwargs["scope"] = normalized_scope
            results = self.memory.search_memories(
                query, normalized_type, clamped_limit, **search_kwargs
            )
            # 持久层旧实现可能忽略 session_id；过滤所有会话标识明确不匹配的记录。
            # 作用域轴检索 (project/user/global) 本就是跨会话, 跳过该过滤。
            if cross_session:
                scoped_results = list(results or [])
            else:
                scoped_results = [
                    item
                    for item in (results or [])
                    if not item.get("session_id") or item.get("session_id") == context.session_id
                ]
            truncated = scoped_results[:clamped_limit]

            return ToolResult(
                success=True,
                content={
                    "query": query,
                    "memory_type": memory_type,
                    "scope": normalized_scope,
                    "results": truncated,
                },
                output=truncated,
            )

        except Exception as e:
            return ToolResult(success=False, error=f"搜索记忆失败: {str(e)}")


class MemorySaveTool(BaseTool):
    """记忆保存工具。

    Task 2 修复后直接调同步的 ``MemoryManager.memorize``,
    不再 ``new_event_loop().run_until_complete()``。
    """

    # A1: 修改本地记忆存储 — 模式门禁（无 path 参数，不做路径受限）
    risk = RiskClass.WRITE_LOCAL

    def __init__(
        self,
        memory_manager: Any = None,
        memory: Any = None,
        policy: Optional[ToolPolicy] = None,
    ) -> None:
        """同 ``MemorySearchTool``: ``memory`` 是新 brief 首选 kwarg。"""
        super().__init__(policy=policy)
        self.memory = memory if memory is not None else memory_manager

    def set_memory_manager(self, memory_manager):
        """设置记忆管理器(旧名, 兼容 SageAgent 注入路径)。"""
        self.memory = memory_manager

    def _build_schema(self) -> ToolSchema:
        return ToolSchema(
            name="memory_save",
            description="保存重要信息到记忆",
            parameters={
                "type": "object",
                "properties": {
                    "content": {"type": "string", "description": "要保存的内容"},
                    "importance": {"type": "integer", "description": "重要性 (1-10, 默认 5)"},
                    "memory_type": {
                        "type": "string",
                        "description": "记忆类型: working, episodic, semantic (默认 episodic)",
                    },
                    "tags": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "标签列表 (可选)",
                    },
                    "session_id": {
                        "type": "string",
                        "description": "会话 ID (可选, 用于按会话隔离)",
                    },
                    "scope": {
                        "type": "string",
                        "description": (
                            "作用域: auto(默认,自动判定) / user(跨项目可见) / "
                            "project(仅本项目会话可见, 需当前会话绑定工作目录) / "
                            "global(全局共享)"
                        ),
                    },
                    "conflict_check": {
                        "type": "boolean",
                        "description": (
                            "写入前冲突消解 (P3, 默认 true): 与同归属活跃记忆"
                            "比对——完全重复跳过写入(NOOP), 同主题高相似写新行"
                            "并取代旧行(UPDATE); 传 false 可显式直接追加"
                        ),
                    },
                },
                "required": ["content"],
            },
        )

    def execute(
        self,
        content: str,
        importance: int = 5,
        memory_type: str = "episodic",
        tags: Optional[List[str]] = None,
        session_id: Optional[str] = None,
        scope: str = "auto",
        conflict_check: bool = True,
        **kwargs: Any,
    ) -> ToolResult:
        """
        保存记忆

        Args:
            content: 要保存的内容
            importance: 重要性 (1-10, 默认 5)
            memory_type: ``working`` / ``episodic`` / ``semantic`` / ``auto``
                (默认 ``episodic``)
            tags: 标签列表 (可选)
            session_id: 会话 ID (可选, 用于按会话隔离工作记忆)
            scope: ``auto``(默认, 按会话 workspace 绑定自动判定) /
                ``user`` / ``project`` / ``global`` (P1 作用域轴)
            conflict_check: true 时走 P3 冲突消解写入（NOOP/UPDATE/ADD）;
                默认 false 保持旧的直接写入语义

        Returns:
            ``ToolResult(success, content, output)``,其中 ``output`` 是
            ``MemoryManager.memorize`` 返回的记忆 ID(供后续 read/recall
            使用,不能丢)。
        """
        # 把 N 个前置 guard 合并到 if/elif 链 + 单一 return, 避免 PLR0911
        # (Too many returns). elif 顺序保证 ``context is None`` 先匹配,
        # 后续 ``context.session_id`` 访问安全。
        context = current_tool_context()
        normalized_scope = (scope or "auto").strip().lower()
        guard_failed: Optional[str] = None
        if _ensure_memory(self) is None:
            guard_failed = "记忆管理器未初始化"
        elif context is None:
            guard_failed = "记忆保存需要可信会话上下文"
        elif session_id is not None and context.session_id != session_id:
            guard_failed = "session_id 与当前会话不一致"
        elif memory_type not in SAVE_MEMORY_TYPES:
            guard_failed = "不支持的保存记忆类型"
        elif normalized_scope not in SAVE_MEMORY_SCOPES:
            guard_failed = "不支持的记忆作用域"
        if guard_failed is not None:
            return ToolResult(success=False, error=guard_failed)
        # 此时 ``context`` 必非 None (elif ``context is None`` 已返回)
        effective_session_id = context.session_id

        # tags 直接透传（``[]`` 走空列表路径, ``None`` 走 manager 默认）。
        # 不在这里做 normalize —— 测试用 ``MagicMock.assert_called_once_with``
        # 会严格比较 args。``memorize`` 自身对 ``None`` tags 安全处理。
        forwarded_tags = list(tags) if tags is not None else None

        # ``auto`` 不显式传 scope —— 保持旧调用形态, 由存储层自动判定。
        memorize_kwargs: Dict[str, Any] = {
            "session_id": effective_session_id,
            # M3-Task 4: 透传专家身份，让存储层按 agent_id 写入私有/共享层
            "agent_id": context.agent_id,
        }
        if normalized_scope != "auto":
            memorize_kwargs["scope"] = normalized_scope

        try:
            # 类级结构探测（同 chat_service 的 store_profile 模式）:
            # fake/Mock manager 未实现时退回普通 memorize, 不误判。
            if conflict_check and hasattr(
                type(self.memory), "memorize_with_conflict_check"
            ):
                memory_id, conflict_op = self.memory.memorize_with_conflict_check(
                    content=content,
                    memory_type=memory_type,
                    importance=importance,
                    tags=forwarded_tags,
                    **memorize_kwargs,
                )
            else:
                memory_id = self.memory.memorize(
                    content,
                    memory_type,
                    importance,
                    forwarded_tags,
                    **memorize_kwargs,
                )
                conflict_op = None
        except TypeError as exc:
            # 旧 manager 不支持 session_id 时无法保证会话隔离，拒绝写入。
            if "session_id" in str(exc):
                return ToolResult(
                    success=False,
                    error="记忆管理器不支持会话隔离，拒绝保存记忆",
                )
            return ToolResult(success=False, error=f"保存记忆失败: {exc}")
        except Exception as e:
            return ToolResult(success=False, error=f"保存记忆失败: {str(e)}")

        if memory_id:
            with contextlib.suppress(Exception):
                notify_memory_write_soon(
                    self.memory, memory_id, conflict_op, effective_session_id
                )
        return ToolResult(
            success=memory_id is not None,
            error=None if memory_id is not None else "保存记忆失败: 未返回记忆 ID",
            content={
                "memory_id": memory_id,
                "content_length": len(content),
                "importance": importance,
                "memory_type": memory_type,
                "scope": normalized_scope,
                "conflict_op": conflict_op,
            },
            output=memory_id,
        )


class MemoryExpandTool(BaseTool):
    """记忆原文展开（M4，对标 hindsight expand）：按记忆 ID 取全文 + 来源消息原文。

    观察层/检索命中的往往是摘要式文本；「当时到底怎么说的」这类问题需要
    回到原始消息。本工具返回记忆全文 + ``source_message_id`` 指向的原始消息
    片段（messages 表只读查询）。
    """

    risk = RiskClass.READ

    def __init__(
        self,
        memory_manager: Any = None,
        memory: Any = None,
        policy: Optional[ToolPolicy] = None,
    ) -> None:
        super().__init__(policy=policy)
        self.memory = memory if memory is not None else memory_manager

    def set_memory_manager(self, memory_manager):
        """设置记忆管理器(旧名, 兼容 SageAgent 注入路径)。"""
        self.memory = memory_manager

    def _build_schema(self) -> ToolSchema:
        return ToolSchema(
            name="memory_expand",
            description="展开一条记忆的完整内容与来源消息原文片段",
            parameters={
                "type": "object",
                "properties": {
                    "memory_id": {
                        "type": "string",
                        "description": "记忆 ID（来自 memory_search / memory_reflect 结果）",
                    },
                    "max_chars": {
                        "type": "integer",
                        "description": "原文片段字符上限（默认 800，上限 2000）",
                    },
                },
                "required": ["memory_id"],
            },
        )

    def execute(
        self,
        memory_id: str,
        max_chars: int = 800,
        **kwargs: Any,
    ) -> ToolResult:
        context = current_tool_context()
        if _ensure_memory(self) is None:
            return ToolResult(success=False, error="记忆管理器未初始化")
        if context is None:
            return ToolResult(success=False, error="记忆原文展开需要可信会话上下文")
        try:
            limit_chars = max(100, min(int(max_chars or 800), 2000))
        except (TypeError, ValueError):
            limit_chars = 800
        row = None
        layer = None
        for layer_name in ("episodic", "semantic"):
            store = getattr(self.memory, layer_name, None)
            if store is None:
                continue
            try:
                row = store.get_by_id(memory_id)
            except Exception:  # noqa: BLE001 — 单层查询失败试下一层
                row = None
            if row:
                layer = layer_name
                break
        if row is None:
            return ToolResult(success=False, error="未找到该记忆")
        # 已失效/被取代的记忆不可展开（避免绕过删除/取代语义）
        if row.get("invalid_at") is not None or row.get("is_valid") in (0, False):
            return ToolResult(success=False, error="未找到该记忆")
        # 作用域/专家可见性（与 adapter.retrieve 同规则；判定失败 fail-closed）
        db = getattr(getattr(self.memory, "episodic", None), "db", None)
        try:
            from backend.memory import scope as memory_scope

            current_project_key = memory_scope.resolve_session_project_key(
                db, context.session_id
            )
            visible = memory_scope.is_row_visible(
                row, current_project_key, current_agent_id=context.agent_id
            )
        except Exception:  # noqa: BLE001 — 可见性判定失败按不可见
            visible = False
        if not visible:
            return ToolResult(success=False, error="未找到该记忆")
        result: Dict[str, Any] = {
            "id": memory_id,
            "layer": layer,
            "content": str(row.get("content") or "")[:limit_chars],
            "title": row.get("title"),
            "importance": row.get("importance"),
            "created_at": row.get("created_at"),
            "occurred_at": row.get("occurred_at"),
            "source_session_id": row.get("session_id"),
            "source_message_id": row.get("source_message_id"),
        }
        # 来源消息原文（messages 表只读；失败静默）
        msg_id = row.get("source_message_id")
        db = getattr(getattr(self.memory, "episodic", None), "db", None)
        if msg_id and db is not None and hasattr(db, "get_connection"):
            with contextlib.suppress(Exception):
                message = db.get_connection().execute(
                    "SELECT role, content FROM messages WHERE id = ?",
                    (str(msg_id),),
                ).fetchone()
                if message is not None:
                    result["source_message"] = {
                        "role": message["role"],
                        "content": str(message["content"] or "")[:limit_chars],
                    }
        return ToolResult(success=True, content=result, output=result)


class MemoryReflectTool(BaseTool):
    """深层记忆查询（M4，分层检索：观察/页面 → 原始事实，带引用 ID）。

    对标 hindsight reflect 的检索阶梯（简化版：不做内部 LLM 循环——
    把分层证据打包返回，由调用方 agent 做推理），供研究/编码场景的
    「关于 X 我知道什么」类问题；简单直查仍用 memory_search。
    """

    risk = RiskClass.READ

    def __init__(
        self,
        memory_manager: Any = None,
        memory: Any = None,
        policy: Optional[ToolPolicy] = None,
    ) -> None:
        super().__init__(policy=policy)
        self.memory = memory if memory is not None else memory_manager

    def set_memory_manager(self, memory_manager):
        """设置记忆管理器(旧名, 兼容 SageAgent 注入路径)。"""
        self.memory = memory_manager

    def _build_schema(self) -> ToolSchema:
        return ToolSchema(
            name="memory_reflect",
            description=(
                "深层记忆查询：分层检索（综合观察/项目页面 → 原始事实），"
                "返回带引用 ID 的证据包"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "要回答的问题或主题"},
                    "limit": {
                        "type": "integer",
                        "description": "每层返回条数（默认 5，上限 20）",
                    },
                },
                "required": ["query"],
            },
        )

    def execute(
        self,
        query: str,
        limit: int = 5,
        **kwargs: Any,
    ) -> ToolResult:
        context = current_tool_context()
        if _ensure_memory(self) is None:
            return ToolResult(success=False, error="记忆管理器未初始化")
        if context is None:
            return ToolResult(success=False, error="记忆反思需要可信会话上下文")
        try:
            n = max(1, min(int(limit or 5), 20))
        except (TypeError, ValueError):
            n = 5
        db = getattr(getattr(self.memory, "episodic", None), "db", None)
        observations: List[Dict[str, Any]] = []
        pages: List[Dict[str, Any]] = []
        facts: List[Dict[str, Any]] = []
        project_key = None
        if db is not None and hasattr(db, "get_connection"):
            from backend.memory import scope as memory_scope

            with contextlib.suppress(Exception):
                project_key = memory_scope.resolve_session_project_key(
                    db, context.session_id
                )
            # 1) 观察层（证据支撑的信念）：scope/agent 可见性过滤（fail-closed），
            #    多取候选再过滤，避免别的项目/专家观察占满限额造成召回饥饿
            with contextlib.suppress(Exception):
                from backend.memory.observation import ObservationStore, is_stale

                for obs in ObservationStore(db).search(
                    query, limit=n * 4, agent_id=context.agent_id
                ):
                    if not memory_scope.is_row_visible(
                        obs, project_key, current_agent_id=context.agent_id
                    ):
                        continue
                    obs["stale"] = is_stale(obs)
                    observations.append(obs)
                    if len(observations) >= n:
                        break
            # 2) 项目预写答案页（会话绑定工作区时）
            if project_key:
                with contextlib.suppress(Exception):
                    from backend.memory.pages import PagesStore

                    for page in PagesStore(db).list_for_project(project_key, limit=n):
                        pages.append(
                            {
                                "id": page["id"],
                                "name": page.get("name"),
                                "content": page.get("content"),
                            }
                        )
        # 3) 原始事实（ground truth 兜底）
        with contextlib.suppress(Exception):
            results = self.memory.search_memories(
                query,
                None,
                n,
                session_id=context.session_id,
                agent_id=context.agent_id,
            )
            facts = [
                item
                for item in (results or [])
                if not item.get("session_id")
                or item.get("session_id") == context.session_id
            ][:n]
        citations = (
            [o["id"] for o in observations]
            + [p["id"] for p in pages]
            + [str(f.get("id")) for f in facts if f.get("id")]
        )
        payload = {
            "query": query,
            "pages": pages,
            "observations": observations,
            "facts": facts,
            "citations": citations,
        }
        return ToolResult(success=True, content=payload, output=payload)


# ``MEMORY_TOOL_TYPES`` 必须在两个类定义之后填充——上面的类还未声明就
# 引用会触发 NameError。把元组重新绑定到现有名称是 Python 推荐的
# "forward reference" 替代方案，避免在类体里写字符串注解。
MEMORY_TOOL_TYPES = (
    MemorySearchTool,
    MemorySaveTool,
    MemoryExpandTool,
    MemoryReflectTool,
)
