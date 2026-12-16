# 权限快照与审批租约：钉死 + 仅收紧交集 + deny-by-default + NotifyLease（P2-U）

> 2026-12-16 · 第五轮对标（round5）批次 C 收官项（编排协作 · 权限快照）。

## 1. 背景

- **无钉死权限快照**：主 agent `run_loop` 起点构造 enforcer 一次，但编排子代理
  路径不一致 —— `approval_mode=auto` 用 `build_subagent_enforcer("auto")` 从
  全局 settings 现读，**绕过** specialist `permission_mode` 上限且不继承父
  agent 生效模式（如 plan mode `force_mode(READ_ONLY)`）；`ask` 子代理
  `run_loop` 再读 settings —— mid-run settings 改动会漂移到运行中子任务。
- **deny-by-default 缺口**：`PermissionEnforcer` 无显式工具允许集；未登记工具
  回退 `WRITE`（`workspace_write` 下静默放行），profile 白名单只在 schema 层。
- **无「仅收紧交集」**：子代理权限可能比父更宽（父 read_only/prompt 下子仍是
  workspace_write）。ZCode `restrictOnly`/`restrictPermissionMode`：子声明只降不升。
- **审批 NotifyLease 缺口**：子代理审批写入全局 `ApprovalGate` 后固定等 300s
  超时 default-deny；父 SSE 流已结束/被取消时提示无人可见仍空挂 300s；任务
  取消/结束时名下挂起请求不会即时收口（hermes `NotifyLease`）。

## 2. 实现

### 2.1 PermissionSnapshot（`backend/tools/permission_snapshot.py`，新）

- `PermissionSnapshot(mode, rules, allowed_tools, source, captured_at)` 不可变
  dataclass：`digest()`（sha256[:16] over mode + 排序规则 + 排序允许集）、
  `summary()`、`to_dict()/from_dict()`。
- `snapshot_from_enforcer` / `snapshot_from_settings`；
  `stricter_mode(a,b)`：`read_only(0) < prompt(1) < workspace_write(2) < full_access(3)`；
  `_intersect_allowed`：约束方限制子集 / 两边都有取交 / 都无 → None。
- `tighten_snapshot(parent, child)`（仅收紧交集：mode 取更严；子 deny/ask 规则
  追加去重、**子 allow 规则丢弃**；允许集不扩）；
  `tighten_with_profile(parent, profile)`：profile `permission_mode`（任意 role
  只降不升）+ `permission_rules`（仅 deny/ask）+ `tools` 列表 → 允许集
  （空列表 = deny 全部，与 profile 白名单语义一致；未声明不额外收紧）。
- `build_enforcer_from_snapshot(snapshot, *, path_boundary_validator=None)`：
  按快照构造 `PermissionEnforcer`（默认接 `validate_bash`）。

### 2.2 deny-by-default（`backend/tools/permissions.py`）

- `PermissionEnforcer.__init__` 增可选 `allowed_tools: Optional[FrozenSet[str]]`
  （默认 None 旧行为不变）+ 只读属性 `allowed_tools`。
- `check()` 入口（rules/模式矩阵之前）：`allowed_tools is not None` 且
  `not tool_name_in_allowlist(tool_name, allowed_tools, plugin_name)` →
  `deny("权限快照 deny-by-default：工具 X 不在允许集合内")`；精确名 +
  `mcp__*`/`mcp__<srv>__*` + `plugin__*`/`plugin__<name>__*` 受限通配沿用
  统一口径（插件通配身份 fail-closed）。

### 2.3 钉死与继承接线

| 位置 | 行为 |
|---|---|
| `SageAgent.__init__` | 新属性 `injected_permission_snapshot` / `_permission_snapshot` / `approval_lease` |
| `SageAgent._build_permission_enforcer` | 注入快照分支 → `build_enforcer_from_snapshot`（含 office 边界校验器，不包 trust escalation） |
| `SageAgent` run_loop 起点 | `_permission_snapshot = snapshot_from_enforcer(enforcer, source="run_start")` 钉死整轮（含 `force_mode` 生效后模式） |
| `SageAgent.permission_snapshot()` | 已钉死直接返回；否则捕获并钉死（dispatcher getter 调用） |
| `SageAgent.build_permission_enforcer_from_snapshot(snapshot)` | 子代理专用：按快照构造 enforcer 并钉死 |
| `ChatDispatcher.__init__` | 新可选 kwarg `permission_snapshot_getter`；`self._permission_snapshot` |
| `ChatDispatcher.dispatch` | 首次派发 `_capture_permission_snapshot()` 钉死整 run（getter 异常/None → 不启用） |
| `ChatDispatcher._publish_task_lifecycle` | payload 增 `permission_mode` / `permission_digest`（有快照时，观测字段） |
| `SubagentRunner.__init__` | 末尾新 kwargs `permission_snapshot` / `approval_lease` |
| `SubagentRunner.__call__` | `ensure_report_tool_visible` 先执行 → `_child_permission_snapshot`（父快照缺失则 `snapshot_from_settings()`）→ `tighten_with_profile` → `child.build_permission_enforcer_from_snapshot`（auto 模式外层 `AutoApproveEnforcer`；测试桩无该方法走旧路径）→ `child.approval_lease = lease` |
| `legacy_routes` → `chat_stream_support` | multi 编排 dispatcher 构造传 `permission_snapshot_getter=lambda: agent.permission_snapshot()` 并透传 |
| `AutoApproveEnforcer` / `TrustEscalationEnforcer` | 新增 `allowed_tools` 委托属性（`snapshot_from_enforcer` 可读） |

### 2.4 审批 NotifyLease（`backend/services/permission_gate.py`）

- `ApprovalNotifyLease(key, deliverable)`：`deliverable()`（active 且回调为真；
  回调异常 → False fail-closed）、`release()`（撤销租约 + 名下挂起 future
  立即以 `ApprovalAnswer(False, False, "lease_released")` 收口，返回撤销数，
  幂等）、`pending_count()`。
- `ApprovalGate.request(req, timeout=..., lease=None)`：
  - lease 不可投递 → 立即 `ApprovalAnswer(False, False, "no_channel")`（记审计）；
  - 等待中 lease 绑定 request_id（解除在 finally）；`release()` 即可撤销；
  - lease=None → 旧行为逐字不变。
- `SageAgent.approval_lease` + `_await_approval_answer`：签名探测
  `gate.request` 是否接受 `lease`（窄签名测试桩保持旧调用形状）；透传租约。
- dispatcher `_make_approval_lease(task_id)`（key `run_id:task_id`）在
  `_run_subagent_impl` 创建、`finally` 中 `release()`；`_approval_channel_deliverable`：
  `stream_id` 为空 → True；否则查 `backend.api.chat_stream_state._ACTIVE_STREAMS`
  （entry 存在且未 cancelled → True；流结束/取消 → False；探测失败 → True 不误杀）。

## 3. 测试

- `backend/tests/unit/test_permission_snapshot.py`（37 例）：快照捕获/digest/
  roundtrip/`stricter_mode`/`tighten_snapshot`/`tighten_with_profile`；deny-by-default
  命中/规则优先/MCP 与插件通配/旧行为不变；`ApprovalNotifyLease`（no_channel
  立即拒、release 撤销挂起、gui 正常流转、回调异常）；`SubagentRunner` 快照交集
  + auto 包装 + settings 回退 + 测试桩旧路径；`SageAgent` 注入快照/钉死/租约
  透传；`ChatDispatcher` 快照钉死一次/getter 异常忽略/可投递性/租约/
  生命周期 payload 摘要；
- 回归：permission/orchestration 家族 333 passed + dispatcher/route/权限 204 passed；
  ruff / import-linter / py38 兼容扫描 / 架构棘轮
  （baseline：legacy_routes 3670、agent 4926、chat_dispatcher 3524、permissions 954）全过。

## 4. 风险与后续

- 行为收紧点（均为安全方向）：auto 模式子代理不再绕过 specialist 上限（修复
  缺陷）；子代理不继承比父更宽的模式；无活跃 SSE 流时子代理审批立即
  fail-closed（`no_channel`，文案明确不空挂 300s）；租约释放使挂起审批即时
  拒绝（`lease_released`）。
- 允许集为 profile 白名单的字面交集（通配条目按字面求交，宁可过严 fail-safe）。
- `permission_snapshot_getter` 经 `legacy_routes` 注入聊天编排 dispatcher；API
  lane / goal_service 续跑等无父 agent 路径由 `SubagentRunner` 回落
  `snapshot_from_settings()` 同样获得钉死+profile 收紧语义。
- 后续：批次 C 全部完成（P2-R/S/T/U）；批次 D 按需（泳道/通知协调器/Impact
  Brief/timed ask/验证证据账本/漂移审计）。
