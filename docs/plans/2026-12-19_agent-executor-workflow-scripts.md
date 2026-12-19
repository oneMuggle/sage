# AgentExecutor 接缝 + 可选 workflow 脚本（round5 P2 长尾）

> 2026-12-19 · 第五轮对标（round5）最后未交付 P2 —— 「AgentExecutor 接缝 +
> 可选 workflow 脚本」。借鉴 openclaw Agents API 的可插拔 agent runtime
> （`agentRuntime` / agent-executor 接缝）、deepseek-harness `ctx.workflowEngine`
> workflow seam + saved workflows、ZCode dynamic-workflow 保存式脚本、
> pi subagent 工作流 prompts（chain `{previous}`）。

## 背景与目标

- 现状：`LaneExecutor.agent_runner` 是隐式 `async (task, agent_id) -> dict`
  callable，生产路径固定绑定进程内 `SubagentRunner`（`SageAgent.run_loop`），
  没有显式的执行器契约，也没有第二种执行后端；编排只有 `dispatch_subagents`
  临时提示词，没有「保存式 workflow 脚本」让可复用流程（scout→plan→worker /
  implement→review→fix）一键重复执行。

目标（全部 opt-in / 零默认行为变化）：

1. **`AgentExecutor` 接缝**（`backend/orchestration/agent_executor.py`）
   - 显式 `AgentExecutor` Protocol：`async execute(task, agent_id) -> dict`
     （与 LaneExecutor 现有 `agent_runner` 契约 `{"status": "succeeded", "output": ...}` 同形）；
   - `CallableAgentExecutor`：把既有 callable（SubagentRunner 等）适配为 Protocol 实现；
   - `ExternalCommandAgentExecutor`：把子任务交给外部命令 / harness 执行
     （od 协议：stdin JSON 请求 → stdout JSON 结果；超时/中断杀进程组；
     `SAGE_LOCAL_AUTH_TOKEN` 不传入子进程）；
   - `SeamAgentRunner`（`wrap_agent_runner`）：逐任务按 `task.parameters["agent_executor"]`
     → env `SAGE_AGENT_EXECUTOR`（`inprocess` 默认 / `external`）路由；
     `inprocess` 原样走传入 runner（零行为变化）。
   - 接线：`ChatDispatcher._run_subagent_impl` 与 `orchestration_router._execute_plan_lanes`
     的 `agent_runner` 经 `wrap_agent_runner(...)` 包装。
2. **可选 workflow 脚本**（`backend/orchestration/workflow_scripts.py` +
   `backend/tools/workflow_script_tool.py`）
   - YAML/JSON 保存式 workflow 脚本：`name` / `description` / `steps`；
     step 为串行单任务 `{agent, prompt}` 或并行 `parallel: [{agent, prompt}, ...]`；
     模板占位符 `{{input}}`（run 输入）与 `{{previous}}`（上一步聚合输出）；
   - 发现目录（高→低优先级）：`SAGE_WORKFLOW_SCRIPTS_DIR`（os.pathsep 分隔）→
     `<workspace_root>/.sage/workflows/` → `~/.sage/workflows/`；按 name 去重；
     非法文件 warning 跳过（不拖垮发现）；
   - 校验：name/step id 形状、步骤数 ≤16、并行任务数 ≤8、总任务数 ≤24、
     prompt ≤20000 chars、文件 ≤256KiB；
   - 运行：`run_workflow_script(script, input, dispatch, agent_checker)` 串行跑 steps，
     每步经 `dispatcher.dispatch(tasks)`（复用编排 lane/审批/事件/账本）；
     进入 run 前用 `is_dispatchable_agent` 预检 agent 存在且启用；
     `previous` 截断 8000 / step output 2000 / 最终 output 8000；
   - 工具（仅 multi 编排模式、且 env `SAGE_WORKFLOW_SCRIPTS=1` 时注册，默认关）：
     `list_workflow_scripts`（READ，列出脚本 name/description/steps/source）、
     `run_workflow_script`（`{name, input?}`；`concurrency_safe=False` 不进并发池；
     run_loop 加 async special-case 走 `execute_async`；`_tool_call_id` 透传
     `dispatcher.notify_tool_call` 让子任务挂到 Delegate 卡）。
   - `CONTINUATION_DENIED_TOOLS` 增 `run_workflow_script` / `list_workflow_scripts`
     （无人值守续跑防自派生）。
3. 文档：`docs/technical/242-agent-executor-workflow-scripts.md` + README 行（main §242）。

## 涉及文件与模块

| 文件 | 变更 |
|---|---|
| `backend/orchestration/agent_executor.py`（新） | AgentExecutor Protocol / CallableAgentExecutor / ExternalCommandAgentExecutor / ExternalExecutorConfig / SeamAgentRunner / wrap_agent_runner / resolve_executor_name |
| `backend/orchestration/chat_dispatcher.py` | `_run_subagent_impl` 的 `agent_runner=` 经 `wrap_agent_runner(...)` |
| `backend/api/orchestration_router.py` | `_execute_plan_lanes` 的 `agent_runner` 经 `wrap_agent_runner(...)` |
| `backend/orchestration/workflow_scripts.py`（新） | 解析/校验/发现/模板展开/运行器 |
| `backend/tools/workflow_script_tool.py`（新） | ListWorkflowScriptsTool / RunWorkflowScriptTool |
| `backend/core/legacy/agent.py` | async special-case：`elif name in ("dispatch_subagents", "run_workflow_script"):` |
| `backend/api/legacy_routes.py` | 多编排模式按 `SAGE_WORKFLOW_SCRIPTS=1` 注册两工具 + profile 白名单 |
| `backend/domain/tool_names.py` | `CONTINUATION_DENIED_TOOLS` + 文档注释 |
| `architecture-baseline.json` | 按 architecture-check 实值更新 |
| `docs/technical/242-...md` + README | 技术章节（§242） |

## 实施步骤

- [x] 步骤 1：`agent_executor.py` 接缝 + 外部命令执行器 + 单测（配置解析 / 请求构造 / 响应解析 / 超时 / 中断 / 非零退出 / 缝路由 / inprocess 零变化）。
- [x] 步骤 2：dispatcher + router 接线；agent.py async special-case；回归 dispatcher/router 测试。
- [x] 步骤 3：`workflow_scripts.py` 解析校验发现运行 + 单测（形状/上限/YAML/JSON/优先级/占位符/预检失败/运行结果截断）。
- [x] 步骤 4：`workflow_script_tool.py` 两工具 + legacy_routes 门控注册 + tool_names 续跑禁用 + 单测（schema/execute_async/同步报错/环境门控）。
- [ ] 步骤 5：文档 §242 + README；全量门禁（ruff / py38 / import-linter / tsc / eslint / prettier / vitest / architecture）；独立 subagent code review 并按发现修复。
- [ ] 步骤 6：main PR → CI 绿 → squash merge → win7 cherry-pick → CI 绿 → merge → 计划删除 docs PR 双分支 → 清理 → 记忆。

## 风险评估与依赖

- **兼容性**：`inprocess` 默认路径经一层 await 适配，行为逐字不变；workflow 工具默认不注册（env 开）；YAML 依赖既有（pyyaml 6.0.1 双分支已在 requirements）。
- **安全**：外部命令经 `asyncio.create_subprocess_exec`（无 shell 解释），子进程 env 剔除 `SAGE_LOCAL_AUTH_TOKEN`；workflow 脚本 name 正则校验 + 目录枚举查表（无路径拼接穿越）；`{{previous}}`/输出全有界。
- **py38**：后端仅标准 typing（Protocol 来自 typing），避免 PEP 604。
- 依赖：无新表 / 无迁移。
