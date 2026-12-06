# 上下文管理 P0 收口批次（2026-12-06）

## 背景与目标

2026-12-06 对 `/home/fz/project/agent` 8 个参考项目的二轮复盘确认：上下文管理
P0–P2 路线已全部在生产路径接线（5 层压缩管线、Spill、UsageAnchor、确定性 floor、
prepared compaction、压缩遥测 v34 等）。本轮不新增架构，只做**收口**：

1. 修复"已实现未生效 / 双默认值"的接线缺陷（Spill 阈值、工具结果 cap 默认值）。
2. 修复未知模型窗口回退 4096 导致的过早压缩。
3. 修复 EMA 估算校准全局单例导致的跨模型污染。
4. 打通已采集遥测的出口（`compaction_events` v34 + `cache_attribution` → 会话用量 API + ContextMeter）。
5. 删除孤立/半死代码（`surface_tracker`、`ContextCompactor`、`prune_config`）。
6. 明确六边形 `ChatService` 路径的上下文管理能力边界（文档声明，不做功能补齐）。

非目标（留给后续批次）：前缀字节稳定体系（skill/MCP 冻结窗口）、压缩候选阶梯 +
final admission、defer-to-real-usage、BPE/CJK 估算、工具结果分层增强、记忆分层预算、
legacy 模块迁移、事件溯源 surface shadowing、子代理契约、cache clock/warmer。

## 涉及的文件与模块

后端：

- `backend/chat/spill.py` — 删除未接线的 `should_spill` / `DEFAULT_MAX_INLINE_CHARS`，文档口径改为"cap 触发"
- `backend/chat/tool_result_cap.py` — 默认 cap 收敛为 102_400（与 run_loop 一致）
- `backend/core/legacy/agent.py` — cap 默认值改用模块常量（单一来源）
- `backend/model_catalog/context.py` — 未知模型窗口回退 128K（env 可覆盖）
- `backend/services/context_window.py` — 文档口径同步（4096 仅作占位参数）
- `backend/chat/token_meter.py` — 按模型隔离的估算器注册表 `estimator_for(key)`
- `backend/chat/context_pipeline.py` — `ContextPipeline` 新增 `calibration_key`
- `backend/core/legacy/agent.py` — 构造 pipeline 时传 `calibration_key="{provider}:{model}"`
- `backend/tests/conftest.py` — 重置估算器注册表
- `backend/api/usage_routes.py` — `get_session_usage` 追加 `compaction_stats`
- `backend/tests/unit/api/test_usage_routes.py` — 覆盖 compaction_stats 注入
- `backend/tests/unit/chat/test_token_meter_v4.py` — 覆盖按模型隔离
- `backend/tests/unit/chat/test_tool_result_cap.py` — 覆盖默认值单一来源
- `backend/tests/unit/test_model_catalog_core.py` — 更新未知窗口期望值
- `backend/chat/surface_tracker.py` — 删除（零引用零测试）
- `backend/application/services/context_compactor.py` — 删除（生产零引用）
- `backend/chat/prune_config.py` — 删除（唯一消费者是 ContextCompactor）
- `backend/tests/unit/test_context_compactor.py` — 删除（随模块删除）
- `backend/tests/unit/test_branch_summarizer.py` — 删除与 ContextCompactor 的集成用例，`SUMMARY_PREFIX` 改从 branch_summarizer 导入
- `backend/chat/token_estimator.py` / `backend/chat/context_pipeline.py` — 清理对已删模块的 docstring 引用
- `docs/technical/185-context-management-optimization.md` — §8 技术债表更新 + 六边形路径边界声明

前端：

- `src/shared/api/usageApi.ts` — `SessionUsage` 增加 `compaction_stats` / `cache_attribution` 类型
- `src/widgets/chat/ContextMeter.tsx` — 弹层展示压缩统计与缓存破坏归因（有数据才显示）
- `src/widgets/chat/__tests__/ContextMeter.test.tsx` — 覆盖新展示（有/无数据两态）

复用现有 IPC：`usage_get_session` 原样代理后端响应，不新增 IPC 通道，无需重跑
`npm run ipc:manifest`。

## 技术方案

### 1. Spill / cap 收敛

事实：`spill.py` 的 8000 字符阈值与 `should_spill()` 从未被生产调用；实际 spill 只在
`cap_tool_result_for_context` 超过 cap（agent 默认 102400）时发生；模块默认 50000 与
agent 默认 102400 双源。

方案：删除半成品入口，把"触发阈值"唯一化为 `DEFAULT_TOOL_RESULT_CAP_CHARS`，
其值定为 102_400（与 2026-09-28 生产决策一致）；`agent.py` 的 env 读取默认值改为
`str(DEFAULT_TOOL_RESULT_CAP_CHARS)`。行为不变，只消除双源与死代码。

### 2. 未知模型窗口回退

事实：`_UNKNOWN_AUTOMATIC_WINDOW = 4096`，未命中静态表的模型被当成 4K，压缩过早。
方案：改为 128_000，并支持 `SAGE_UNKNOWN_CONTEXT_WINDOW` env 覆盖（正整数）。
保留现有静默溢出检测与 overflow recovery 作为向下纠偏；`services/context_window.py`
中 4096 只作为 `fixed` 占位参数（自动模式忽略），更新注释避免误读。

### 3. EMA 按模型隔离

事实：`token_meter.session_estimator` 是模块级单例，EMA 校正比跨会话/跨模型共享。
方案：新增注册表 `estimator_for(key: Optional[str])`：

- `key is None` → 返回默认 `session_estimator`（兼容旧调用与测试）；
- 否则按 key 惰性创建 `RunningEstimator` 并缓存；
- `reset_estimators()` 重置默认实例并清空注册表，替换 conftest 中的裸 reset。

`ContextPipeline` 新增可选 `calibration_key`，`_prepare_layers` 用它取估算器；
`agent.py` 构造 pipeline 时传 `f"{provider}:{model}"`（model 缺失则不传，保持旧行为）。

### 4. 遥测出口

后端：`usage_routes.get_session_usage` 在 `session_summary` 结果上追加
`compaction_stats = get_compaction_stats(session_id=..., days=0)`（全生命周期、
content-free；函数内部对缺表/DB 异常已 fail-open）。

前端：`SessionUsage` 类型补 `compaction_stats` 与 `cache_attribution`；
`ContextMeter` 弹层在 `total_events > 0` 时显示一行压缩统计（次数、成功率、平均耗时、
平均节省），并在 `cache_attribution.kind === "break"` 时显示归因原因（compaction /
ttl_expired / history_rewrite / unknown）。无数据时完全不渲染，不改变现有布局。

### 5. 死代码删除

- `surface_tracker.py`：全部仓库 grep 确认零生产/零测试引用，直接删除。
- `context_compactor.py` + `prune_config.py`：生产引用仅 docstring；唯一测试
  `test_context_compactor.py` 随之删除；`test_branch_summarizer.py` 移除
  "与 ContextCompactor 集成"用例与导入（`SUMMARY_PREFIX` 改从
  `branch_summarizer` 自身导入）。
- 同步清理 `token_estimator.py` / `context_pipeline.py` 中指向已删模块的
  docstring 引用。

### 6. 六边形路径边界声明

`ChatService`（hex）只做 inject_budget，不具备 5 层压缩/自动压缩。本轮仅在
技术文档 §8 声明该边界与触发条件（未来若默认切 hex 需先补齐），不改代码，
避免 `chat_service.py`（棘轮基线 1601 行）增长。

## 实施步骤

- [x] 步骤 1：创建 worktree `feat/context-mgmt-p0-closeout`（base=main `c0d479dc7`）
- [x] 步骤 2：Spill/cap 收敛 + 单测更新（`test_tool_result_cap`、agent run loop 相关）
- [x] 步骤 3：未知模型窗口回退 + `test_model_catalog_core` 更新 + env 覆盖测试
- [x] 步骤 4：EMA 按模型隔离 + 注册表 + pipeline `calibration_key` + conftest + 单测
- [x] 步骤 5：遥测出口（usage_routes + usageApi 类型 + ContextMeter 展示 + 前后端测试）
- [x] 步骤 6：删除 `surface_tracker` / `ContextCompactor` / `prune_config` 及关联测试，清理 docstring
- [x] 步骤 7：更新技术文档 §8/§10（含六边形边界声明、六项收口结果）
- [x] 步骤 8：定向后端测试 + ruff + `scripts/architecture-check.mjs`（agent.py 基线 4516→4533）
- [x] 步骤 9：前端 `tsc` + 定向 vitest（`npm ci` 后 22 例全绿）
- [x] 步骤 10：code review agent 复核（0 CRITICAL / 0 HIGH；已采纳 MEDIUM/LOW：未知窗口回退 debug 日志、估算器注册表加锁、遥测异常日志）
- [ ] 步骤 11：commit + push + PR + CI 监控；合并后按项目约定 cherry-pick 到 release/win7

## 风险评估与依赖

| 风险 | 影响 | 缓解 |
|---|---|---|
| 未知窗口 4096→128K，若模型实际窗口更小 | 可能多一次 provider overflow | 现有 overflow recovery + 静默溢出检测向下纠偏；env 可覆盖；文档说明 |
| 删除 `ContextCompactor` 影响 `test_branch_summarizer` 集成用例 | 测试需同步删除 4 个用例 | 已确认生产零引用；`SUMMARY_PREFIX` 从 branch_summarizer 导入 |
| 前端在 worktree 首次运行需 `npm ci` | 耗时数分钟 | 后台执行；测试只跑定向文件 |
| 棘轮基线：`agent.py` 会因传参增长 | architecture-check 红 | 实施后更新 `architecture-baseline.json` 对应值（预期 +2 行） |
| py38 兼容（release/win7） | win7 cherry-pick 失败 | 新代码不使用 3.10 语法；合并后跑 py38 扫描 |

依赖：无新增第三方依赖；前端复用现有 `usage_get_session` IPC，无需 manifest 变更。
