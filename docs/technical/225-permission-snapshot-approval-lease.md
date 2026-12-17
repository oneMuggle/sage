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
- `tighten_snapshot(parent, child)`（仅收紧交集：mode 取更严；规则视图
  `_merge_rules` **丢弃父级 allow 规则**（父「记住允许」/`allow *` 不得绕过
  子代理收紧后的 `read_only`/子 `ask` —— 评审 HIGH-2；auto 模式非危险放行
  另由 `AutoApproveEnforcer` 承担）+ 追加子 deny/ask 去重；允许集不扩）；
  `tighten_with_profile(parent, profile)`：profile `permission_mode`（任意 role
  只降不升）+ `permission_rules`（仅 deny/ask）+ `tools` 列表 → 允许集
  （空列表 = deny 全部，与 profile 白名单语义一致；未声明不额外收紧）。
- 严格校验（LOW-6）：`from_dict` 对非法 mode / 非 list rules / 非 mapping 规则 /
  坏类型 allowed_tools 一律 raise（不静默回落默认模式而放宽）；
  `PermissionSnapshot.__post_init__` 拒绝字符串 `allowed_tools`（防按字符迭代）。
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
| `SageAgent` run_loop 起点 | `_reset_permission_snapshot_for_run`（复用实例每轮重钉；注入快照保持）→ `snapshot_from_enforcer(enforcer, source="run_start")` 钉死整轮（含 `force_mode` 生效后模式） |
| `SageAgent.permission_snapshot()` | 已钉死直接返回；否则捕获并钉死（dispatcher getter 调用） |
| `SageAgent.build_permission_enforcer_from_snapshot(snapshot)` | 子代理专用：按快照构造 enforcer 并钉死 |
| `SageAgent._await_approval_answer` | 与 `_interrupt_event` 竞速：中断先到/同轮完成**优先于批准**（丢弃已批准结果 → `interrupted`）；外层取消一并取消并等待内部 `wait_task`（闸口 pending/租约绑定照常清理）；已置位中断时 `_await_tool_execution_inner` 不执行工具（关闭未消费协程，返回取消）；签名探测穿透 `MagicMock.side_effect` 透传租约 |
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
  幂等；**线程安全** —— 跨线程（FastAPI 线程池取消路由）经
  `loop.call_soon_threadsafe` 在循环线程内收口）、`pending_count()`；
  已撤销租约上的迟到绑定立即 `lease_released`（不挂起）。
- `ApprovalGate.request(req, timeout=..., lease=None)`：
  - lease 不可投递 → 立即 `ApprovalAnswer(False, False, "no_channel")`（记审计）；
  - 等待中 watcher 每 `LEASE_WATCH_INTERVAL_S`（0.5s）轮询 `lease.deliverable()`
    —— 流关闭/取消后 ≤0.5s 以 `no_channel` 收口（不再空挂 300s）；
  - 等待中 lease 绑定 request_id（解除在 finally；`_bind` 先捕获事件循环再
    判 active，绑定瞬间被跨线程 release 立即 `lease_released`）；`release()`
    即可撤销为 `lease_released`；lease=None → 旧行为逐字不变；
  - 等待被取消（`CancelledError`）时仍写审计（`answered_by="interrupted"`）后
    重新抛出。
- `SageAgent.approval_lease` + `_await_approval_answer`：签名探测
  `gate.request` 是否接受 `lease`（窄签名测试桩保持旧调用形状）；与
  `_interrupt_event` 竞速 —— 中断先到 → 取消闸口等待（finally 清 pending +
  租约绑定）并返回 `interrupted`。
- dispatcher `_make_approval_lease(task_id)`（key `run_id:task_id`）在
  `_run_subagent_impl` 创建并登记 `_active_approval_leases`、`finally` 释放；
  `cancel()` / `cancel_task()` 经 `_release_approval_leases` 释放租约
  （run 取消/单任务跳过即时 `lease_released`）；`_approval_channel_deliverable`：
  `stream_id` 为空 → True；否则查 `backend.api.chat_stream_state._ACTIVE_STREAMS`
  （entry 存在且未 cancelled → True；流结束/取消 → False；探测失败 → True）。
- `SubagentEventSink`（P2-U）：`approval_deliverable` 为假时不发等待审批镜像/
  `task.waiting_approval`/通知/待决登记（no_channel 即时拒不留 UI 等待态）；
  后续事件到达时经 `consume_approval`（dispatcher `_consume_pending_approval`）
  判断上一 permission_request 是否仍待决 —— 非 GUI 结局（no_channel /
  lease_released / timeout / interrupted）补发 `task.approval_resolved`
  (approved=False) + `task.started(resumed_from=waiting_approval)` 恢复任务态；
  GUI 路径已弹出 → 不重复投影；**GUI 拒绝同样补发 `task.started` 恢复
  running**（此前仅 approved 发，拒绝后快照停留 waiting_approval）；任务收尾
  `_drop_task_pending_approvals` 清理残留。

## 3. 测试

- `backend/tests/unit/test_permission_snapshot.py`（41 例）：快照捕获/digest/
  roundtrip/`stricter_mode`/`tighten_snapshot`/`tighten_with_profile`（父 allow
  丢弃 + 子约束优先集成）；deny-by-default 命中/规则优先/MCP 与插件通配/旧行为
  不变；`ApprovalNotifyLease`（no_channel 立即拒、release 撤销挂起、gui 正常
  流转、回调异常、等待中不可投递轮询、跨线程 release、release 后绑定）；`SubagentRunner`
  快照交集 + auto 包装 + settings 回退 + 测试桩旧路径；`SageAgent` 注入快照/
  钉死/租约透传；`ChatDispatcher` 快照钉死一次/getter 异常忽略/可投递性/租约/
  生命周期 payload 摘要；
- `backend/tests/unit/test_permission_snapshot_guards.py`（17 例，两轮评审修复回归）：
  `interrupted`（等待中/已置位/与批准同轮完成时中断优先）、外层取消清理闸口
  pending 与租约、中断置位时工具不执行、dispatcher cancel 撤销挂起 future /
  cancel_task 只释目标租约、sink 不可投递跳过等待态、sink 非 GUI 收口
  （resolved + resumed_from）与 GUI 不重复、GUI 拒绝同样恢复 running、
  gate 取消审计 interrupted、kwarg 探测穿透 MagicMock.side_effect、快照损坏
  数据严格 raise、run 级快照重置、待决审批 consume/drop；
- 回归：permission/orchestration 家族 370+ passed；ruff / import-linter / py38
  兼容扫描 / 架构棘轮（baseline：legacy_routes 3670、agent 5008、
  chat_dispatcher 3583、permissions 954）全过。

## 4. 风险与后续

- 行为收紧点（均为安全方向）：auto 模式子代理不再绕过 specialist 上限（修复
  缺陷）；子代理不继承比父更宽的模式、**不继承父 allow 规则**（父级「记住允许」
  对子代理不生效 —— 收紧优先）；无活跃 SSE 流时子代理审批立即 fail-closed
  （`no_channel`，不空挂 300s）；等待中流关闭/取消 ≤0.5s `no_channel`；中断
  立即 `interrupted`；租约释放使挂起审批即时拒绝（`lease_released`）。
- 允许集为 profile 白名单的字面交集（通配条目按字面求交，宁可过严 fail-safe）。
- 非活跃/未注册的 `stream_id` 视为不可投递（fail-closed；测试/纯 API run 可传
  空 `stream_id` 保持旧行为）。
- `_apply_specialist_cap`（仅 specialist role）与 `tighten_with_profile`（任意
  role）语义差异已在文档注明 —— 主 agent 沿用旧路径不回归，子代理快照统一收紧。
- `permission_snapshot_getter` 经 `legacy_routes` 注入聊天编排 dispatcher；API
  lane / goal_service 续跑等无父 agent 路径由 `SubagentRunner` 回落
  `snapshot_from_settings()` 同样获得钉死+profile 收紧语义。
- 后续：批次 C 全部完成（P2-R/S/T/U）；批次 D 按需（泳道/通知协调器/Impact
  Brief/timed ask/验证证据账本/漂移审计）。
