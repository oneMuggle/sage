# AgentExecutor 接缝 + 可选 workflow 脚本（round5 P2 长尾）

> 2026-12-19 · 第五轮对标（round5）最后未交付 P2 —— 「AgentExecutor 接缝 +
> 可选 workflow 脚本」。借鉴 openclaw Agents API 的可插拔 agent runtime
> 接缝、deepseek-harness `ctx.workflowEngine` workflow seam + saved
> workflows、ZCode dynamic-workflow 保存式脚本、pi subagent 工作流 prompts
> （chain `{previous}`）。

## 1. 背景

- `LaneExecutor.agent_runner` 此前是隐式 `async (task, agent_id) -> dict`
  callable，生产路径固定绑定进程内 `SubagentRunner`（`SageAgent.run_loop`）：
  没有显式执行器契约，也没有第二种执行后端。
- 编排只有临时 `dispatch_subagents` 派发，没有「保存式 workflow 脚本」让
  可复用流程（scout→plan→workflow / implement→review→fix）一键重复执行。

两者均为 **opt-in**：默认行为逐字不变（inprocess 执行器 + workflow 工具不注册）。

## 2. AgentExecutor 接缝（`backend/orchestration/agent_executor.py`）

### 2.1 契约

- `AgentExecutor` Protocol：`async execute(task, agent_id) -> Dict[str, Any]`，
  与 LaneExecutor 的 `agent_runner` 同形（成功返回
  `{"status": "succeeded", "output": <any>}`；失败 raise → lane 失败 / 重试）。
- `CallableAgentExecutor`：把既有 callable runner 适配为 Protocol 实现
  （本身也可直接当 callable 用）。

### 2.2 执行器选择（`SeamAgentRunner` / `wrap_agent_runner`）

- 逐任务解析：`task.parameters["agent_executor"]` > env
  `SAGE_AGENT_EXECUTOR` > 默认 `inprocess`；非法值忽略。
- `inprocess` → 传入的默认 runner（`SubagentRunner`）原样执行（零行为变化）；
- `external` → `ExternalCommandAgentExecutor`（需要 env
  `SAGE_AGENT_EXECUTOR_CMD`）。
- 接线点：`ChatDispatcher._run_subagent_impl` 与
  `orchestration_router._execute_plan_lanes` 的 `agent_runner` 都经
  `wrap_agent_runner(..., interrupt_event=...)` 包装（中断事件透传给外部执行器）。

### 2.3 外部命令执行器（`ExternalCommandAgentExecutor`）

- 命令解析：`SAGE_AGENT_EXECUTOR_CMD` 为 JSON 字符串数组（
  `'["claude", "-p"]'`）或 shlex 词法字符串；**无 shell 解释**，
  `asyncio.create_subprocess_exec` 直接启动（Windows 用非 POSIX shlex 保留路径
  反斜杠，含引号命令建议显式 JSON 数组）。
- 超时：`SAGE_AGENT_EXECUTOR_TIMEOUT`（默认 300s，夹到 5–3600s）。
- 请求（stdin 一行 JSON，末尾带换行）：
  `{task_id, name, description, task_type, agent_id, goal, parameters}`，
  其中 `parameters` 只透传白名单字段（`scratch_dir` / `workspace_dir` /
  `retry_hint` / `output_schema`），不暴露 `fact_context` / `history` 等大块上下文。
- 响应（stdout）：
  - 退出码非 0 → 失败（stderr 优先，截断 2000 字符）；
  - JSON 对象 `{"status": "succeeded", "output": ...}`（`status == "failed"` 或
    非空 `error` → 失败，空白 `error` 视为缺省）；无 `output` 键时以去掉 `status`
    （及空白 `error`）的其余字段作为 output；
  - 其他 JSON 值 / 非 JSON 文本 → 即 output（字符串截断 200k 字符；非字符串
    output 序列化后超 200k 字符 → `external_agent_output_too_large` 拒绝）；
  - output 为空（`None` / `""` / 空容器）视为未产出结果（失败；`0` / `False` 有效）。
- 有界读取：stdout / stderr 管道分别按 1MB / 64KB 原始字节上限流式读取，超过即
  杀进程并 raise `external_agent_output_limit: ...`（防失控子进程耗尽后端内存）。
- 超时 / 用户中断（`interrupt_event` 置位）：杀整个进程组（POSIX 无条件
  `killpg`（含孙进程）；Windows `CREATE_NEW_PROCESS_GROUP` + `taskkill /T /F`），
  分别 raise `external_agent_timeout: ...` / `subtask interrupted by user`。
- 安全：子进程 env 剔除 `SAGE_LOCAL_AUTH_TOKEN`（外部 harness 无需访问本地后端）。

## 3. 保存式 workflow 脚本（`backend/orchestration/workflow_scripts.py`）

### 3.1 格式（YAML / JSON）

```yaml
name: implement-and-review        # ^[a-z0-9][a-z0-9_-]{0,63}$（缺省取文件名 stem）
description: worker 实现 → reviewer 审查 → worker 修复
steps:                            # 1–16 步，串行
  - id: implement                 # ^[a-z0-9][a-z0-9_-]{0,31}$（缺省 step-1..）
    agent: coder
    prompt: "实现：{{input}}"
  - id: review
    agent: reviewer
    prompt: "审查上一步结果：\n{{previous}}"
  - id: fanout
    parallel:                     # 步骤内并行任务组（1–8 个），与 agent/prompt 互斥
      - agent: coder
        prompt: "按审查意见修复：\n{{previous}}"
      - agent: writer
        prompt: "同步更新文档：\n{{previous}}"
```

- 占位符：`{{input}}`（run 输入）与 `{{previous}}`（上一步聚合输出）；**单遍正则替换**
  （注入值里的字面量占位符不会被二次展开）；未知占位符原样保留。
- 限额：步骤 ≤16、并行任务 ≤8、总任务数 ≤24、prompt ≤20000 字符、展开后 prompt
  ≤20000 字符（超限 `prompt_too_long`）、文件 ≤256KiB。

### 3.2 发现与查找

- 目录（高→低优先级，按 `name` 先到先得）：
  `SAGE_WORKFLOW_SCRIPTS_DIR`（`os.pathsep` 分隔）→
  `<workspace_root>/.sage/workflows/` → `~/.sage/workflows/`。
- 只接受 `.yaml` / `.yml` / `.json`；任何非法文件（含非 UTF-8 / 损坏 YAML）
  一律 warning 跳过（不拖垮发现）。
- `find_workflow_script(name)`：先校验 name 形状（不合法直接 None），再按已加载
  脚本的 name 查表 —— **不做路径拼接**，无路径穿越面。

### 3.3 运行（`run_workflow_script`）

- 串行跑各 step；每个 step 的任务组经注入的 `dispatch`（`ChatDispatcher.dispatch`）
  并发派发 —— 复用既有编排 lane：权限快照 / 审批 / 事件 / 账本 / 预算全部照常。
  工具侧以 `dispatch(tasks, internal=True)` 调用（`ChatDispatcher.dispatch` 的
  `internal` 关键字，2026-12-19）：不触发计划生命周期副作用（首次派发时间戳 /
  `update_plan` 编辑窗口关闭 / 批准快照冻结 / plan 验证环 / 计划对账提示）；
  窄签名测试桩无该参数则原样调用。
- 进入 run 前用 `agent_checker`（`is_dispatchable_agent`：agent 存在且启用）
  预检所有步骤 agent，未知 → `WorkflowScriptError("unknown_agent: ...")`。
- 某步派发异常 → `WorkflowScriptError("workflow_step_failed: step <id> ...")`。
- 截断：`{{previous}}` ≤8000、每步 output ≤2000、最终 output ≤8000 字符。
- 返回 `{workflow, steps: [{id, parallel, tasks, output}], output}`。

### 3.4 工具（`backend/tools/workflow_script_tool.py`）

仅 multi 编排模式 + env `SAGE_WORKFLOW_SCRIPTS=1`（`1/true/yes/on`）时注册
（默认关，避免默认请求多背工具 schema）；`legacy_routes` 同步追加 profile 白名单。

| 工具 | 风险 | 行为 |
|---|---|---|
| `list_workflow_scripts`（READ） | 无参数；返回 `{workflows: [{name, description, steps: [{id, parallel, tasks, agents}], source}], count}` |
| `run_workflow_script`（WRITE_LOCAL，`concurrency_safe=False`） | `{name, input?}`（input ≤8000 字符）；异步工具（`agent.py` async special-case 走 `execute_async`，同步 `execute` 返回明确错误）；`_tool_call_id` 经 `dispatcher.notify_tool_call` 透传，子任务挂到 Delegate 卡；错误统一 `workflow_failed: ...` |

- `CONTINUATION_DENIED_TOOLS` 增 `run_workflow_script` / `list_workflow_scripts`
  （无人值守续跑不得自派生多步子代理编排）。
- 权限：工具未登记 `TOOL_CAPABILITIES` → `classify_tool` 回退 WRITE（与
  `dispatch_subagents` 同门）；`risk = WRITE_LOCAL` 显式声明配套。

## 4. 配置速查

| 环境变量 | 默认 | 作用 |
|---|---|---|
| `SAGE_AGENT_EXECUTOR` | `inprocess` | 编排执行器名（`inprocess` / `external`） |
| `SAGE_AGENT_EXECUTOR_CMD` | 未设 | 外部执行器命令（JSON 数组或 shlex 串；`external` 必填） |
| `SAGE_AGENT_EXECUTOR_TIMEOUT` | `300` | 外部执行器超时秒数（夹 5–3600） |
| `SAGE_WORKFLOW_SCRIPTS` | 关 | 注册 workflow 脚本工具族（`1/true/yes/on` 开） |
| `SAGE_WORKFLOW_SCRIPTS_DIR` | 未设 | 额外 workflow 脚本目录（`os.pathsep` 分隔，最高优先级） |

## 5. 测试

- `backend/tests/unit/test_agent_executor.py`：命令解析（JSON/shlex/缺失/非法）、
  配置默认与超时夹值、请求构造白名单、响应解析（成功对象 / status failed / error /
  output 空 / 纯文本 / 非对象 JSON / 非零退出 / 截断 / 空白 error 丢弃 / `0`·`False`
  output 有效 / 非字符串 output 超限拒绝）、执行器路由（inprocess 委派 /
  external 路由 / task 参数优先 / 非法值忽略）、`CallableAgentExecutor`、真实子进程
  往返（含 `SAGE_LOCAL_AUTH_TOKEN` 剔除）、非零退出 / 超时杀进程 / 中断 /
  spawn 失败 / stdout 洪泛有界读。
- `backend/tests/unit/test_workflow_scripts.py`：脚本校验（形状 / 限额 / 并行 /
  id 规则 / 描述截断）、YAML/JSON 加载（超大 / 损坏拒绝）、目录优先级与按名去重、
  非法与非 UTF-8 文件跳过、`find` 拒绝非法 name（路径穿越形态）、占位符单遍展开
  与展开上限、运行器（串行链 `{{previous}}` 传递 / 并行组单次派发 / agent 预检 /
  派发失败包装 / 三重截断）、两工具（env 开关 / schema / risk / 同步报错 / 正常执行 /
  notify / internal 标志 / 窄签名回落 / 错误路径）、register_workflow_script_tools
  门控注册 + profile 白名单、ChatDispatcher 经 AgentExecutor 接缝包装与
  `internal=True` 跳过计划生命周期、run_loop async special-case 走 `execute_async`。
- 回归：dispatcher / orchestration router / continuation policy / 编排集成测试 250+。

## 6. 兼容性与风险

- 默认路径零变化：`inprocess` 经一层 await 适配委派原 runner；workflow 工具
  未开开关不注册（LLM 工具面孔径不变）。
- 外部命令执行器是显式 opt-in 的信任边界（命令由运维配置）；子进程不继承
  `SAGE_LOCAL_AUTH_TOKEN`，无 shell 解释。
- py38 兼容（`check_py38_compat.py` 0 violations）；无新表 / 无迁移。
