"""
工具注册表
管理所有可用工具的注册和获取
"""

from __future__ import annotations

import builtins
import logging
from typing import Any, Dict, Iterable, List, Optional

from backend.domain.risk import RiskClass, RiskOverrides, classify as classify_risk
from backend.domain.tool_names import tool_name_in_allowlist

from .base import BaseTool, ToolSchema
from .context import ToolExecutionContext, current_tool_context

logger = logging.getLogger(__name__)


class ToolRegistry:
    """
    工具注册表

    负责:
    - 注册和取消注册工具
    - 根据名称获取工具
    - 列出所有可用工具
    - A1: 注册时收集工具声明的 ``risk``，供权限引擎数据化门禁
    """

    def __init__(self):
        self._tools: Dict[str, BaseTool] = {}
        # A1: 每个工具注册时声明的风险类别（BaseTool.risk，缺省 READ）
        self._risks: Dict[str, RiskClass] = {}
        # 2026-12-25 M10: 延迟工具组管理器挂载点（install_default_bundles 设置；
        # None = 未启用延迟加载 / 无延迟组）。
        self.deferred_tool_groups: Any = None

    def register(self, tool: BaseTool) -> None:
        """
        注册工具

        Args:
            tool: BaseTool 实例（通过类属性 ``risk`` 声明风险类别）
        """
        tool_name = tool.name
        if tool_name in self._tools:
            logger.warning(f"工具 {tool_name} 已存在，将被覆盖")

        self._tools[tool_name] = tool
        risk = getattr(tool, "risk", RiskClass.READ)
        # A1: 防御子类误设非法 risk（如 None）— 回退 READ 并告警
        if not isinstance(risk, RiskClass):
            logger.warning(
                f"工具 {tool_name} 声明的 risk 非法 ({risk!r})，回退 READ"
            )
            risk = RiskClass.READ
        self._risks[tool_name] = risk
        logger.info(f"注册工具: {tool_name} (risk={risk.value})")

    def unregister(self, name: str) -> bool:
        """
        取消注册工具

        Args:
            name: 工具名称

        Returns:
            是否成功取消
        """
        if name in self._tools:
            del self._tools[name]
            self._risks.pop(name, None)
            logger.info(f"取消注册工具: {name}")
            return True
        return False

    def apply_denylist(self, names: Iterable[str]) -> List[str]:
        """按名称禁用已注册工具（TEC M3.1 防自派生）。

        被禁工具从注册表**摘除**：LLM 拿到的 tool schema 里不再有它，
        执行期也调不到 —— 不是"调用时报错"，而是根本不存在。

        Args:
            names: 待禁用的工具名（可迭代；重复与不存在的名字自动忽略）

        Returns:
            实际被摘除的工具名列表（注册表里本来就没有的名字不计）
        """
        removed: List[str] = []
        for name in sorted(set(names)):
            if self.unregister(name):
                removed.append(name)
        if removed:
            logger.info(f"按禁用清单摘除工具: {', '.join(removed)}")
        return removed

<<<<<<< HEAD
    def get(self, name: str) -> Optional[BaseTool]:
=======
    def get(self, name: str) -> BaseTool | None:
>>>>>>> origin/main
        """
        获取工具

        Args:
            name: 工具名称

        Returns:
            工具实例，不存在返回 None
        """
        return self._tools.get(name)

    def list(self) -> List[ToolSchema]:
        """
        列出所有已注册工具的 Schema

        Returns:
            工具 Schema 列表
        """
        return [tool.schema for tool in self._tools.values()]

    def list_names(self) -> builtins.List[str]:
        """
        列出所有已注册工具的名称

        Returns:
            工具名称列表
        """
        return list(self._tools.keys())

    def get_schemas_for_llm(
        self,
        context: Optional[ToolExecutionContext] = None,
        allowed_tools: Optional[List[str]] = None,
    ) -> builtins.List[Dict[str, Any]]:
        """
        获取适合 LLM 调用的工具 Schema 列表

        Tools marked ``requires_tool_context = True`` are filtered out
        unless an active ``ToolExecutionContext`` is in scope. Normal
        tools are never hidden by an active context.

        Args:
            context: Explicit context override. When ``None`` (default),
                falls back to ``current_tool_context()`` so the agent loop
                can pull the per-request context without threading it
                through every helper signature. Pass ``None`` explicitly
                to opt out of the ContextVar lookup and force the
                "no context" filter behavior.
            allowed_tools: Whitelist from the active agent profile's
                ``profile.tools`` field. ``None`` (default) means
                "no whitelist" -- every tool passing the context filter
                is exposed (legacy behavior, used when ``SageAgent`` has
                no profile loaded). An explicit list filters the result
                to those names only; pass ``[]`` to expose nothing. R92:
                entries ``plugin__*`` / ``plugin__<plugin>__*`` wildcard
                the dynamic plugin-tool namespace (see
                ``backend.domain.tool_names.tool_name_in_allowlist``);
                every other entry still matches exactly. R98: wildcard
                expansion is identity-checked -- only a registered tool
                carrying its published ``plugin_name`` (the bridge's
                ``PluginTool``) can match a wildcard entry, and only
                for that plugin; every other tool matches exact
                entries only.

        Returns:
            包含 name, description, parameters 的字典列表
        """
        # Resolve the effective context: explicit ``context`` arg wins,
        # otherwise consult the ContextVar. ``current_tool_context()``
        # returns ``None`` outside any set_tool_context() block.
        effective_context = context if context is not None else current_tool_context()

        result = []
        for tool in self._tools.values():
            # Hide office-only tools when there's no context to bind them
            # to. Normal tools are always visible -- an active context
            # widens the set, never narrows it.
            if tool.requires_tool_context and effective_context is None:
                continue
            # profile.tools 白名单:仅当 allowed_tools 显式给出时才过滤。
            # 插件通配按已注册工具对象自带的发布身份核对（R98）：只有
            # 桥接发布时构造的 PluginTool 带 plugin_name，其余对象按
            # 身份未知处理，通配不展开、精确名仍可命中。
            if allowed_tools is not None and not tool_name_in_allowlist(
                tool.schema.name,
                allowed_tools,
                plugin_name=getattr(tool, "plugin_name", None),
            ):
                continue
            result.append(
                {
                    "name": tool.schema.name,
                    "description": tool.schema.description,
                    "parameters": tool.schema.parameters,
                }
            )
        return result

    def exists(self, name: str) -> bool:
        """
        检查工具是否已注册

        Args:
            name: 工具名称

        Returns:
            是否存在
        """
        return name in self._tools

    def risk_of(self, name: str) -> RiskClass:
        """
        获取工具注册时声明的风险类别（A1）

        Args:
            name: 工具名称

        Returns:
            声明的 ``RiskClass``；未注册或未声明时按 ``READ`` 处理
        """
        return self._risks.get(name, RiskClass.READ)

    def declared_risks(self) -> Dict[str, RiskClass]:
        """
        返回 {工具名: 声明风险} 的快照副本（A1）

        供 ``PermissionEngine`` 经 ``declared_risks`` 参数注入，实现
        数据化权限门禁。返回副本，调用方修改不影响注册表内部状态。
        """
        return dict(self._risks)

    def classify(
        self,
        name: str,
        metadata: Any = None,
        overrides: Optional[RiskOverrides] = None,
    ) -> RiskClass:
        """
        解析工具的有效风险（A1）

        以本注册表收集的工具声明为 ``declared`` 来源，委托
        ``backend.domain.risk.classify`` 按优先级解析：
        用户覆盖 > 注册声明 > 按名兜底表 > 元数据启发式 > READ。

        Args:
            name:      工具名称
            metadata:  工具元数据（对象或 dict）
            overrides: 用户级覆盖解析器（A19，缺省 None）

        Returns:
            有效 ``RiskClass``
        """
        return classify_risk(
            name, metadata=metadata, overrides=overrides, declared=self._risks
        )

    def clear(self) -> None:
        """清空所有已注册工具"""
        self._tools.clear()
        self._risks.clear()
        logger.info("清空所有已注册工具")
