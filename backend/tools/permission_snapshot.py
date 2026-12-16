"""权限快照（P2-U，2026-12-16）：派发时钉死 + 仅收紧交集 + deny-by-default。

round5 对标（DSH 产品 subagent 非交互权限钉死 / opencode ruleset 即工具快照 /
ZCode ``restrictOnly`` 仅收紧 / hermes ``NotifyLease`` —— 租约部分在
``backend.services.permission_gate``）：

- ``PermissionSnapshot``：不可变快照（mode + rules + allowed_tools + 来源 /
  时间 / digest）。主 agent 在 run 起点钉死；编排 dispatcher 在首次派发时
  从父 agent 捕获并钉死整 run 复用 —— 运行中全局 settings 改动不再漂移到
  运行中的子任务，子代理 retry / 续跑拿到同一份权限。
- ``tighten_snapshot`` / ``tighten_with_profile``：**仅收紧交集** —— 模式取
  更严格者（read_only < prompt < workspace_write < full_access）；子代理只能
  追加 deny/ask 规则（allow 规则丢弃，永不放宽父快照）；allowed_tools 取交集。
- **deny-by-default**：快照 ``allowed_tools`` 非 None 时，enforcer 对不在允许
  集内的工具一律拒绝（插件的受限通配身份校验复用 ``tool_name_in_allowlist``）。

本模块不 import api / orchestration（六边形 import 契约）；仅依赖
``backend.tools.*`` / ``backend.domain.*``。
"""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass
from typing import Any, Dict, FrozenSet, Iterable, Mapping, Optional, Tuple

from backend.tools.permissions import (
    DEFAULT_PERMISSION_MODE,
    PermissionEnforcer,
    PermissionMode,
    PermissionRule,
    load_enforcer_from_settings,
)

#: 模式严格度排序（值越小越严格）。与 ``_SPECIALIST_MODE_RANK`` 同口径。
MODE_RANK: Dict[str, int] = {
    "read_only": 0,
    "prompt": 1,
    "workspace_write": 2,
    "full_access": 3,
}

#: 子代理 profile 可追加的规则决策（allow 一律丢弃 —— 仅收紧）。
_TIGHTEN_RULE_DECISIONS = ("deny", "ask")


def _now_ms() -> int:
    return int(time.time() * 1000)


def _as_mode(value: Any) -> PermissionMode:
    """把 ``PermissionMode`` / 字符串规范为枚举；非法值回落默认模式。"""
    if isinstance(value, PermissionMode):
        return value
    try:
        return PermissionMode(value)
    except (ValueError, TypeError):
        return DEFAULT_PERMISSION_MODE


def stricter_mode(a: Any, b: Any) -> PermissionMode:
    """两种模式取更严格者（rank 更小者）；None 视为不约束。"""
    if a is None:
        return _as_mode(b)
    if b is None:
        return _as_mode(a)
    mode_a, mode_b = _as_mode(a), _as_mode(b)
    if MODE_RANK[mode_a.value] <= MODE_RANK[mode_b.value]:
        return mode_a
    return mode_b


@dataclass(frozen=True)
class PermissionSnapshot:
    """不可变权限快照（P2-U）。

    Attributes:
        mode:          权限模式。
        rules:         生效规则（deny > allow > ask 匹配，deny 永远胜出）。
        allowed_tools: 工具允许集（``None`` = 未声明，旧行为不受限；
                        非 None = deny-by-default：不在集合内的工具一律拒绝）。
        source:        快照来源（settings / enforcer / run_start / tightened…）。
        captured_at:   捕获时间（epoch 毫秒）。
    """

    mode: PermissionMode
    rules: Tuple[PermissionRule, ...] = ()
    allowed_tools: Optional[FrozenSet[str]] = None
    source: str = "settings"
    captured_at: int = 0

    def __post_init__(self) -> None:
        # 严格类型校验（LOW-6）：非法 mode 不静默回落（回落默认会放宽）；
        # allowed_tools 传字符串会按字符迭代 —— 显式拒绝（fail-loud）。
        if not isinstance(self.mode, PermissionMode):
            object.__setattr__(self, "mode", PermissionMode(self.mode))
        rules = self.rules
        if isinstance(rules, (str, bytes)):  # noqa: UP038 - Py3.8 win7 LTS requires tuple form
            raise TypeError(
                "rules must be an iterable of PermissionRule, not str/bytes"
            )
        rules_tuple = tuple(rules)
        for rule in rules_tuple:
            if not isinstance(rule, PermissionRule):
                raise TypeError(
                    "rules entries must be PermissionRule, got "
                    f"{type(rule).__name__}"
                )
        object.__setattr__(self, "rules", rules_tuple)
        allowed = self.allowed_tools
        if isinstance(allowed, (str, bytes)):  # noqa: UP038 - Py3.8 win7 LTS requires tuple form
            raise TypeError(
                "allowed_tools must be an iterable of tool names, not str/bytes"
            )
        if allowed is not None and not isinstance(allowed, frozenset):
            object.__setattr__(
                self,
                "allowed_tools",
                frozenset(str(item) for item in allowed),
            )

    def digest(self) -> str:
        """稳定摘要（16 hex）：mode + 排序规则 + 排序允许集，用于审计/幂等。"""
        rules_sorted = sorted(
            (rule.tool_pattern, rule.decision) for rule in self.rules
        )
        allowed_sorted = (
            sorted(self.allowed_tools)
            if self.allowed_tools is not None
            else None
        )
        raw = json.dumps(
            {
                "mode": self.mode.value,
                "rules": rules_sorted,
                "allowed_tools": allowed_sorted,
            },
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]

    def summary(self) -> Dict[str, Any]:
        """紧凑摘要（日志/事件 payload 用）。"""
        return {
            "mode": self.mode.value,
            "rules_count": len(self.rules),
            "allowed_tools_count": (
                len(self.allowed_tools)
                if self.allowed_tools is not None
                else None
            ),
            "digest": self.digest(),
            "source": self.source,
        }

    def to_dict(self) -> Dict[str, Any]:
        return {
            "mode": self.mode.value,
            "rules": [rule.to_dict() for rule in self.rules],
            "allowed_tools": (
                sorted(self.allowed_tools)
                if self.allowed_tools is not None
                else None
            ),
            "source": self.source,
            "captured_at": self.captured_at,
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> PermissionSnapshot:
        """反序列化；损坏输入 fail-closed（非法 mode / 错误类型 raise）。

        - ``mode`` 非法 → ValueError（不静默回落默认模式，避免把只读快照放宽）；
        - ``rules`` 非 list → ValueError（不静默丢弃 deny 规则）；
        - ``allowed_tools`` 非 None/list/tuple/set/frozenset → ValueError
          （避免坏类型退化为 None 无限制）。
        """
        raw_mode = raw.get("mode")
        if not isinstance(raw_mode, str):
            raise ValueError(
                f"invalid permission snapshot mode: {raw_mode!r}"
            )
        try:
            mode = PermissionMode(raw_mode)
        except ValueError as exc:
            raise ValueError(
                f"invalid permission snapshot mode: {raw_mode!r}"
            ) from exc
        # 评审 LOW：falsy 非 list（""/{}）也显式拒绝，不静默当空列表丢弃 deny。
        if "rules" in raw and raw.get("rules") is not None:
            rules_raw = raw.get("rules")
            if not isinstance(rules_raw, list):
                raise ValueError("permission snapshot rules must be a list")
        else:
            rules_raw = []
        rules = []
        for item in rules_raw:
            if not isinstance(item, Mapping):
                raise ValueError("permission snapshot rule must be a mapping")
            rules.append(PermissionRule.from_dict(item))
        allowed_raw = raw.get("allowed_tools")
        if allowed_raw is not None and not isinstance(  # noqa: UP038 - Py3.8 win7 LTS requires tuple form
            allowed_raw, (list, tuple, set, frozenset)
        ):
            raise ValueError(
                "permission snapshot allowed_tools must be a list/tuple/set/frozenset or None"
            )
        allowed = (
            frozenset(str(item) for item in allowed_raw)
            if isinstance(allowed_raw, (list, tuple, set, frozenset))  # noqa: UP038 - Py3.8 win7 LTS requires tuple form
            else None
        )
        return cls(
            mode=mode,
            rules=tuple(rules),
            allowed_tools=allowed,
            source=str(raw.get("source") or "settings"),
            captured_at=int(raw.get("captured_at") or 0),
        )


def snapshot_from_enforcer(
    enforcer: Any, *, source: str = "enforcer"
) -> PermissionSnapshot:
    """从 enforcer（含 duck-type 包装器）捕获当前生效权限快照。"""
    mode = getattr(enforcer, "mode", None)
    rules = tuple(getattr(enforcer, "rules", ()) or ())
    allowed = getattr(enforcer, "allowed_tools", None)
    return PermissionSnapshot(
        mode=_as_mode(mode),
        rules=rules,
        allowed_tools=(
            frozenset(allowed) if allowed is not None else None
        ),
        source=source,
        captured_at=_now_ms(),
    )


def snapshot_from_settings() -> PermissionSnapshot:
    """从全局 settings 捕获快照（读取失败已由 loader 降级为默认 enforcer）。"""
    try:
        enforcer = load_enforcer_from_settings()
    except Exception:  # noqa: BLE001 — 极端路径：回落默认 enforcer
        enforcer = PermissionEnforcer(
            mode=DEFAULT_PERMISSION_MODE, rules=()
        )
    return snapshot_from_enforcer(enforcer, source="settings")


def _merge_rules(
    parent_rules: Tuple[PermissionRule, ...],
    extra_rules: Iterable[PermissionRule],
) -> Tuple[PermissionRule, ...]:
    """子代理快照规则视图（仅收紧）。

    **父 allow 规则一律丢弃** —— 规则层 allow 优先于 ask 与模式矩阵，父级
    「记住允许」（或 ``allow *``）会绕过子代理收紧后的 ``read_only`` / 新增
    ``ask``，使「仅收紧交集」失效（评审 HIGH-2）。保留父 deny/ask + 追加子
    deny/ask（去重；子 allow 同样丢弃）。auto 模式的非危险放行另由
    ``AutoApproveEnforcer`` 承担，不依赖规则层 allow。
    """
    merged = [
        rule
        for rule in parent_rules
        if rule.decision in _TIGHTEN_RULE_DECISIONS
    ]
    seen = {(rule.tool_pattern, rule.decision) for rule in merged}
    for rule in extra_rules:
        if rule.decision not in _TIGHTEN_RULE_DECISIONS:
            continue
        key = (rule.tool_pattern, rule.decision)
        if key in seen:
            continue
        seen.add(key)
        merged.append(rule)
    return tuple(merged)


def _intersect_allowed(
    parent_allowed: Optional[FrozenSet[str]],
    child_allowed: Optional[FrozenSet[str]],
) -> Optional[FrozenSet[str]]:
    """允许集交集：约束方限制子集；两边都有取交；都无 → None（不受限）。

    注意为条目集合的字面交集（通配条目按字面比较）—— 宁可过严（fail-safe）。
    """
    if parent_allowed is None:
        return child_allowed
    if child_allowed is None:
        return parent_allowed
    return frozenset(parent_allowed) & frozenset(child_allowed)


def tighten_snapshot(
    parent: PermissionSnapshot, child: PermissionSnapshot
) -> PermissionSnapshot:
    """仅收紧交集：结果永不放宽 ``parent``（mode 更严、规则只增不松、允许集不扩）。"""
    return PermissionSnapshot(
        mode=stricter_mode(parent.mode, child.mode),
        rules=_merge_rules(parent.rules, child.rules),
        allowed_tools=_intersect_allowed(
            parent.allowed_tools, child.allowed_tools
        ),
        source="tightened",
        captured_at=_now_ms(),
    )


def tighten_with_profile(
    parent: PermissionSnapshot, profile: Any
) -> PermissionSnapshot:
    """父快照 ∩ 子 profile 声明（``permission_mode``/``permission_rules``/``tools``）。

    - 模式：profile 声明只降不升（任意 role —— 子代理快照一律适用）；
    - 规则：profile ``permission_rules`` 仅采纳 deny/ask（allow 丢弃）；
    - 允许集：profile ``tools`` 列表 → frozenset（空列表 = 不放行任何工具，
      与 profile 白名单语义一致；未声明 tools 键则不额外收紧）。
    """
    if not isinstance(profile, Mapping):
        return PermissionSnapshot(
            mode=parent.mode,
            rules=parent.rules,
            allowed_tools=parent.allowed_tools,
            source="tightened",
            captured_at=_now_ms(),
        )
    child_mode = profile.get("permission_mode")
    mode = (
        stricter_mode(parent.mode, child_mode)
        if isinstance(child_mode, str) and child_mode in MODE_RANK
        else parent.mode
    )
    child_rules = []
    raw_rules = profile.get("permission_rules")
    if isinstance(raw_rules, list):
        for item in raw_rules:
            if not isinstance(item, Mapping):
                continue
            try:
                child_rules.append(PermissionRule.from_dict(item))
            except ValueError:
                continue
    tools = profile.get("tools")
    child_allowed: Optional[FrozenSet[str]] = None
    if isinstance(tools, (list, tuple)):  # noqa: UP038 - Py3.8 win7 LTS requires tuple form
        child_allowed = frozenset(
            str(item) for item in tools if isinstance(item, str) and item.strip()
        )
    return PermissionSnapshot(
        mode=mode,
        rules=_merge_rules(parent.rules, child_rules),
        allowed_tools=_intersect_allowed(
            parent.allowed_tools, child_allowed
        ),
        source="tightened",
        captured_at=_now_ms(),
    )


def build_enforcer_from_snapshot(
    snapshot: PermissionSnapshot,
    *,
    path_boundary_validator: Optional[Any] = None,
    bash_validator: Optional[Any] = None,
) -> PermissionEnforcer:
    """按快照构造 enforcer（含允许集 deny-by-default；默认接 validate_bash）。"""
    if bash_validator is None:
        from backend.tools.bash_validation import validate_bash

        bash_validator = validate_bash
    return PermissionEnforcer(
        mode=snapshot.mode,
        rules=snapshot.rules,
        bash_validator=bash_validator,
        path_boundary_validator=path_boundary_validator,
        allowed_tools=snapshot.allowed_tools,
    )


__all__ = [
    "MODE_RANK",
    "PermissionSnapshot",
    "stricter_mode",
    "snapshot_from_enforcer",
    "snapshot_from_settings",
    "tighten_snapshot",
    "tighten_with_profile",
    "build_enforcer_from_snapshot",
]
