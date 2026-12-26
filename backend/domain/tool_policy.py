"""工具执行统一策略（显式限制 + 工具禁用面）。

claw-code ``concept.md`` §4 原则 2「显式限制」：byte/turn/glob caps + 超时，
失败可预测。

本模块提供：
- ``ToolPolicy``：不可变 dataclass，承载 timeout + 各上限。
- ``ToolPolicy.from_config(dict)``：从已加载配置 dict 构造（缺字段回退默认）。

TEC M3 追加「防自派生」两个面（参考 ZCode ``toolDenylist`` +
``background:"deny"``）：
- ``denied_tools``：禁用的工具名集合 —— 被禁工具在注册表里**摘除**，
  LLM 看不见，也调不到（不是"调用时报错"，是根本不存在）。
- ``background_mode``：子代理后台派发策略（``allow`` / ``deny``）。

**领域纯净性**：本模块不读文件、不读时钟。配置加载由调用方（应用层）
负责把 yaml → dict 后传入。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, FrozenSet, Optional, Tuple

# 默认值与方案 §3.2 设计一致
_DEFAULT_TIMEOUT_SECONDS = 30.0
_DEFAULT_MAX_OUTPUT_BYTES = 256_000
_DEFAULT_MAX_RESULT_ITEMS = 200
_DEFAULT_MAX_READ_BYTES = 2_000_000

#: 单 run 工具调用总数默认上限。
#: 公开常量：orch_settings / agent_tool / chat_service / agent 用它判断
#: "策略仍是默认值" 以便在 env 或 UI 显式配置时实时重解析 —— 避免各处
#: 硬编码同一个数字导致默认值一改就集体失效。
DEFAULT_MAX_TOOL_CALLS_PER_RUN = 100

#: 子代理后台派发策略 —— 允许（默认，保持历史行为）。
BACKGROUND_ALLOW = "allow"
#: 子代理后台派发策略 —— 禁止（ZCode ``background:"deny"``）。
BACKGROUND_DENY = "deny"


@dataclass(frozen=True)
class ToolPolicy:
    """工具执行的统一上限 + 安全边界。

    Fields:
        timeout_seconds:    中心超时（覆盖分散硬编码）
        max_output_bytes:   单次工具输出 byte 上限（分发处统一截断）
        max_result_items:   list/search 类条数上限
        max_read_bytes:     read_file 字节上限（先于行切片）
        max_tool_calls_per_run: 单次 run 内工具调用总数守卫
        workspace_root:     M3 安全边界——文件工具执行时 resolve 后必须落在
                           此目录下；``None`` 不做检查（向后兼容）。
        denied_tools:       TEC M3.1 禁用工具名集合 —— 注册后从工具注册表
                           摘除，LLM 不可见也调不到（防自派生）。
        background_mode:    TEC M3.2 子代理后台派发策略（``allow``/``deny``）。
    """

    timeout_seconds: float = _DEFAULT_TIMEOUT_SECONDS
    max_output_bytes: int = _DEFAULT_MAX_OUTPUT_BYTES
    max_result_items: int = _DEFAULT_MAX_RESULT_ITEMS
    max_read_bytes: int = _DEFAULT_MAX_READ_BYTES
    max_tool_calls_per_run: int = DEFAULT_MAX_TOOL_CALLS_PER_RUN
    workspace_root: Optional[str] = None
    # Sub-agent-only restrictions; direct tool callers keep legacy behavior.
    subagent_only: bool = False
    # TDD workflow guard — mutable stateful object per lane.
    # None = TDD tracking disabled (default for non-orchestration callers).
    tdd_guard: Optional[Any] = None
    # TEC M3.1: 禁用工具名集合（防自派生）。空集 = 不禁用（历史行为）。
    denied_tools: FrozenSet[str] = frozenset()
    # TEC M3.2: 子代理后台派发策略。
    background_mode: str = BACKGROUND_ALLOW
    # M5 (2026-12-26): 可写根集合 —— 非空时写入工具以此为准（workspace_root
    # 仍作相对路径解析基点与只读边界，如子代理「读会话工区、写 scratch」）。
    writable_roots: Tuple[str, ...] = ()

    @classmethod
    def from_config(cls, cfg: Dict[str, Any]) -> ToolPolicy:
        """从已加载的配置 dict 构造，缺字段回退默认值。

        调用方负责把 yaml/JSON 解析成 dict；本方法只读 dict 字段。
        """
        defaults = cls()
        raw_denied = cfg.get("denied_tools") or ()
        background_mode = cfg.get("background_mode", defaults.background_mode)
        if background_mode not in (BACKGROUND_ALLOW, BACKGROUND_DENY):
            background_mode = defaults.background_mode
        return cls(
            timeout_seconds=cfg.get("timeout_seconds", defaults.timeout_seconds),
            max_output_bytes=cfg.get("max_output_bytes", defaults.max_output_bytes),
            max_result_items=cfg.get("max_result_items", defaults.max_result_items),
            max_read_bytes=cfg.get("max_read_bytes", defaults.max_read_bytes),
            max_tool_calls_per_run=cfg.get(
                "max_tool_calls_per_run", defaults.max_tool_calls_per_run
            ),
            workspace_root=cfg.get("workspace_root", defaults.workspace_root),
            subagent_only=cfg.get("subagent_only", defaults.subagent_only),
            denied_tools=frozenset(str(name) for name in raw_denied),
            background_mode=background_mode,
        )
