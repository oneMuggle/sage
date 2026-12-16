# 权限快照与审批租约（P2-U）

> 2026-12-16 · 第五轮对标（round5）批次 C 之三（编排协作 · 权限快照 + deny-by-default
> + 仅收紧交集 + 审批 NotifyLease；P2-R 容量治理 / P2-S 双向消息 / P2-T 任务板已交付）。

## 背景与目标

现状（round5 对标结论）：

- **无钉死权限快照**：主 agent `run_loop` 起点构造一次 enforcer，但编排子代理
  （`SubagentRunner`）的 enforcer 各路径不一致 —— `approval_mode=auto` 时
  `build_subagent_enforcer("auto")` 从全局 settings 现读构造，**绕过**
  `_apply_specialist_cap`（specialist profile `permission_mode` 上限失效）且
  不继承父 agent 生效模式（如 plan mode 的 `force_mode(READ_ONLY)`）；
  `approval_mode=ask` 时子代理 `run_loop` 再 `load_enforcer_from_settings()`
  现读 —— 运行中全局 settings 改动（降级/松弛规则）会漂移到运行中的子任务。
  并发 run 同名 retry 也会拿到不同权限配置。
- **deny-by-default 缺口**：`PermissionEnforcer` 无显式工具允许集 ——
  profile 白名单只在 `_pre_dispatch_gate` 的 schema 层拦截；enforcer 层
  未登记工具回退 `WRITE`（`workspace_write` 下静默放行）。
- **无「仅收紧交集」**：子代理权限可能比父更宽（父 read_only/prompt 下子
  仍 workspace_write）。ZCode `restrictOnly`/`restrictPermissionMode`：
  子声明只能收紧（min 严格度）。
- **审批 NotifyLease 缺口**：子代理审批请求写入全局 `ApprovalGate` 后
  固定等 300s 超时 default-deny；若父会话 SSE 流已结束（background 派发
  父轮已完结）或被取消，审批提示无人可见却仍空挂 300s；任务取消/结束时
  该任务名下挂起请求也不会即时收口（hermes `NotifyLease`：派发归属的
  投递租约，通道不可用即 fail-closed，租约释放即撤销挂起请求）。

目标：

1. **PermissionSnapshot（不可变快照）**：`mode + rules + allowed_tools`
   + `source/captured_at` + `digest`；派发时从父 agent 生效 enforcer 捕获
   **一次并钉死**（整 run/整任务复用；mid-run settings 改动不影响）。
2. **仅收紧交集**：子代理生效快照 = `tighten(父快照, 子 profile 声明)` ——
   模式取更严格者（`read_only < prompt < workspace_write < full_access`）；
   子只能追加 deny/ask 规则（子 allow 规则丢弃）；允许集取交集。
3. **deny-by-default**：`PermissionEnforcer` 增可选 `allowed_tools`（frozenset，
   支持 `plugin__*`/`mcp__<server>__*` 受限通配，复用
   `tool_name_in_allowlist`）；非 None 时不在允许集的工具一律 deny
   （子代理快照的允许集来自 profile 工具白名单 ∩ 父允许集）。
4. **审批 NotifyLease（审批租约）**：`ApprovalNotifyLease(key, deliverable)`；
   dispatcher 每子任务创建，`deliverable` 探测 SSE 活跃流注册表
   （`_ACTIVE_STREAMS`）可投递性；`ApprovalGate.request(..., lease=)` 在
   等待前检查——不可投递 → 立即 fail-closed（`answered_by="no_channel"`），
   不再空等 300s；`lease.release()`（任务结束/取消/异常）立即拒绝该租约
   名下挂起请求（`answered_by="lease_released"`）。SageAgent 新增
   `approval_lease` 属性（子代理注入），`_await_approval_answer` 透传。

设计约束：全部新路径 fail-open/向后兼容（未注入快照/租约时行为与旧版逐字
一致；测试桩零感知）；`force_mode` 语义保留（快照在 run 起点/派发时捕获）。

## 涉及文件与模块

| 文件 | 变更 |
|---|---|
| `backend/tools/permission_snapshot.py`（新） | `PermissionSnapshot`、`stricter_mode`、`snapshot_from_enforcer`、`snapshot_from_settings`、`tighten_snapshot`、`tighten_with_profile`、`build_enforcer_from_snapshot` |
| `backend/tools/permissions.py` | `PermissionEnforcer` 增 `allowed_tools` 参数/属性 + check() 前置 deny-by-default |
| `backend/services/permission_gate.py` | `ApprovalNotifyLease`；`ApprovalGate.request(..., lease=None)` 不可投递即拒 + 租约释放撤销挂起 |
| `backend/core/legacy/agent.py` | `injected_permission_snapshot`/`_permission_snapshot`/`approval_lease`；`permission_snapshot()`、`build_permission_enforcer_from_snapshot()`；`_build_permission_enforcer` 快照分支；run_loop 起点钉死；`_await_approval_answer` 传 lease |
| `backend/orchestration/subagent_approval.py` | `AutoApproveEnforcer.allowed_tools` 委托属性 |
| `backend/services/trust_escalation.py` | `TrustEscalationEnforcer.allowed_tools` 委托属性 |
| `backend/orchestration/subagent_runner.py` | `permission_snapshot`/`approval_lease` kwargs；子代理快照构造（∩ profile，auto 包 AutoApproveEnforcer）；注入租约 |
| `backend/orchestration/chat_dispatcher.py` | `permission_snapshot_getter` 构造参数；首次 dispatch 捕获钉死；每子任务 `ApprovalNotifyLease` + `_approval_channel_deliverable`；task 生命周期 payload 透出 `permission_mode`/`permission_digest` |
| `backend/api/chat_stream_support.py` | `_build_orchestration_dispatcher` 透传 `permission_snapshot_getter` |
| `backend/api/legacy_routes.py` | dispatcher 构造处传 `permission_snapshot_getter=lambda: agent.permission_snapshot()` |
| `docs/technical/NNN-permission-snapshot-approval-lease.md` + README | 技术章节（main §224 / win7 待定） |

## 契约

### PermissionSnapshot

```python
@dataclass(frozen=True)
class PermissionSnapshot:
    mode: PermissionMode
    rules: Tuple[PermissionRule, ...] = ()
    allowed_tools: Optional[FrozenSet[str]] = None   # None=未声明（旧行为）
    source: str = "settings"
    captured_at: int = 0                              # epoch ms
    def digest(self) -> str: ...                      # sha256[:16] over mode/rules/allowed
```

- `stricter_mode(a, b)`：`read_only(0) < prompt(1) < workspace_write(2) < full_access(3)`。
- `tighten_snapshot(parent, child)`：mode=stricter；rules=parent.rules +
  子 deny/ask（去重；子 allow 规则丢弃）；allowed_tools：两边都有→交集，
  仅一方→该方，都无→None（结果永不放宽父快照）。
- `tighten_with_profile(parent, profile)`：profile 声明模式（任意 role，
  只降不升）+ `permission_rules`（仅 deny/ask）+ `tools` 列表 → 允许集。
- `build_enforcer_from_snapshot(snapshot, *, path_boundary_validator=None)`：
  `PermissionEnforcer(mode=snapshot.mode, rules=snapshot.rules, allowed_tools=snapshot.allowed_tools, ...)`。

### PermissionEnforcer.allowed_tools（deny-by-default）

- `check()` 入口：`allowed_tools is not None` 且 `not tool_name_in_allowlist(tool_name, allowed_tools, plugin_name)` →
  `deny("权限快照 deny-by-default：工具 X 不在允许集合内")`；
  精确名 + `mcp__*`/`mcp__<srv>__*` + `plugin__*`/`plugin__<name>__*` 受限通配
  沿用统一匹配口径（fail-closed 身份校验）。

### ApprovalNotifyLease（审批租约）

```python
class ApprovalNotifyLease:
    def __init__(self, key: str, deliverable: Callable[[], bool]): ...
    def deliverable(self) -> bool: ...    # active 且通道可投递
    def release(self) -> int: ...         # active=False；挂起 future 立即以
                                          # ApprovalAnswer(False, False, "lease_released") 收口
```

- `ApprovalGate.request(req, timeout=..., lease=None)`：
  - lease 不可投递 → 立即 `ApprovalAnswer(False, False, "no_channel")`（记审计）；
  - 等待中 lease release → future 被解析为 `lease_released` 拒绝；
  - lease=None → 旧行为逐字不变。
- dispatcher `_approval_channel_deliverable()`：`stream_id` 为空（测试/纯
  API run）→ True；否则查 `backend.api.chat_stream_state._ACTIVE_STREAMS`
  —— entry 存在且未 cancelled 即 True（延迟导入，失败 True 不误杀）。
- 租约在 `_run_subagent_impl` 的 finally 中 `release()`。

## 实施步骤

- [x] 步骤 1：`permission_snapshot.py` 纯函数/数据模块 + 单测（snapshot 捕获、
  digest、stricter、tighten 仅收紧、profile 交集、deny-by-default 构造）。
- [x] 步骤 2：`permissions.py` `allowed_tools` + 单测（deny-by-default 命中/
  插件与 MCP 通配/旧行为不变）。
- [x] 步骤 3：`permission_gate.py` `ApprovalNotifyLease` + `request(lease=)` +
  单测（no_channel 立即拒、lease release 撤销挂起、正常流转）。
- [x] 步骤 4：`agent.py` 快照/租约接线 + `build_permission_enforcer_from_snapshot`
  + `_await_approval_answer` 传 lease；`subagent_approval`/`trust_escalation`
  委托属性。
- [x] 步骤 5：`subagent_runner.py` 快照交集 + auto 包装 + 租约注入 + 单测。
- [x] 步骤 6：`chat_dispatcher.py` 快照 getter/钉死 + 每任务租约 +
  `_approval_channel_deliverable` + 生命周期 payload 透出；`chat_stream_support`
  与 `legacy_routes` 透传 + 单测。
- [ ] 步骤 7：全量门禁（ruff / import-linter / py38 / tsc / eslint / prettier /
  vitest 定向 / pytest 定向 / architecture ratchet 更新基线）；独立 subagent
  code review 并按发现修复。
- [ ] 步骤 8：双分支 PR（main + release/win7，章节号按合并时点对齐）→ CI 绿
  → squash merge → 计划删除 docs PR 双分支 → 清理 worktree/分支 → 更新记忆。

## 风险评估与依赖

- **架构棘轮**：`permissions.py`（933）/`agent.py`（4854）/`chat_dispatcher.py`（3404）/
  `legacy_routes.py`（3667）均在基线 —— 逻辑放新模块 `permission_snapshot.py`，
  既有文件只加薄接线并同步更新基线条目实值。
- **import-linter**：`permission_snapshot.py` 只能 import `backend.tools.*` /
  `backend.domain.*`（不得 import api/orchestration）；`chat_dispatcher` 延迟
  导入 `backend.api.chat_stream_state`（已在 api 白名单路径的既有懒导入模式）。
- **向后兼容**：快照/租约均默认 None；`PermissionEnforcer` 新参数默认 None；
  `AutoApproveEnforcer`/`TrustEscalationEnforcer` 仅增委托属性；测试桩
  （无 `build_permission_enforcer_from_snapshot`）走旧路径。
- **行为收紧点**：auto 模式子代理不再绕过 specialist 上限（修复）；子代理不再
  继承父更宽模式（收紧）；无活跃 SSE 流时子代理审批立即 fail-closed（收紧，
  文案明确）；租约释放使挂起审批即时拒绝（收紧）。均为安全方向，文档记录。
- 依赖：无新表/无迁移；复用既有 `PermissionEnforcer`/`ApprovalGate`/
  `_ACTIVE_STREAMS`。
