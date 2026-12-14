# Sage Console Agentic 修复（逐动作审批）

> 状态：已完成（2026-12-13，feat/sage-console-agent-repair）
> 日期：2026-12-13
> 前置：Sage Console P0/P1 + M5（main #3713/#3749、win7 #3724/#3751）已合并
> 关联文档：[211 Sage Console](../technical/214-sage-console.md)、[66 终端模式](../user-manual/67-sage-console.md)

---

## 1. 背景

`doctor --fix` 只能执行确定性注册动作；`--explain` 只给固定建议。用户希望“智能修复”：让 LLM 结合 doctor 结果给出根因与步骤，并在终端内推进修复。

约束：

- 修复场景通常伴随前端不可用，但 **后端可由 `sage` 自行拉起**；若后端起不来，回退确定性 `--explain`。
- **不自动执行危险命令**：agent 的工具调用仍走服务端权限门控（REPL 已有的审批流），且提示词明确禁止未经确认的破坏性操作。
- 不新增第三方依赖；win7 py38 兼容。

## 2. 方案

**后端辅助的修复顾问会话**（closed loop）：

1. 本地运行 doctor 检查（只读）。
2. 组装修复提示词：CRITICAL/WARN 检查项 + fix_hint + 安全动作目录 + 严格行为约束。
3. 通过 `ConsoleClient` 创建会话并发送提示词，复用现有 NDJSON 流式渲染、工具审批与提问内联。
4. agent 完成后自动重新运行 doctor，打印 before/after 摘要（problem 计数变化 + 已消失项）。
5. `sage fix --agent` 进入同一会话的 REPL，允许继续追问与逐动作修复；`sage doctor --agent` 为单轮诊断。
6. 后端启动失败 → 自动回退 `--explain` 并注明原因。

安全边界：

- 提示词要求：只读诊断优先、命令放代码块等待确认、不得输出密钥、不得自行执行破坏性动作。
- 实际执行仍由服务端 `PermissionEnforcer` + 终端审批（`y/n/a`）把关。
- 不新增任何绕过审批的开关。

## 3. 文件

- 新增 `backend/cli/console_repair.py`：`collect_results`、`build_repair_prompt`、`summarize_before_after`（纯函数）。
- `backend/cli/console_repl.py`：`ConsoleApp.agent_repair(symptom=None)`（发送提示词 + 复检摘要）。
- `backend/cli/console_commands.py`：`/doctor agent`、`/fix agent [症状]`。
- `backend/cli/console.py`：`doctor --agent`、`fix --agent [症状]`。
- 测试：`test_console_repair.py` + REPL/命令/CLI 用例。
- 文档：§211 / §66（win7 同步 §214/§67）。

## 4. 实施步骤

- [x] 提示词与复检摘要纯函数 + 单测（严重度分组、症状注入、无密钥、安全动作目录）
- [x] `ConsoleApp.agent_repair`：发送提示词、流式消费、复检摘要
- [x] CLI/斜杠命令接线：`doctor --agent`、`fix --agent`、`/doctor agent`、`/fix agent`
- [x] 后端不可用回退 `--explain`；无 LLM 配置时的错误提示
- [x] 测试 + py38/ruff + 冒烟（fake client 验证提示词与复检；真实链路需已配置端点，手动）
- [x] 文档 + PR

## 5. 验收

- doctor 有 CRITICAL/WARN 时，`doctor --agent` 发送包含这些项的提示词，并在完成后打印复检摘要。
- 后端无法启动时，输出 `--explain` 并返回非零，不尝试调用 LLM。
- 非交互模式审批仍默认拒绝（fail-closed）。
- 所有新增逻辑 py38 兼容、无第三方依赖。

## 6. 风险

- LLM 可能建议危险的 shell 命令：仅作为文本展示，执行必须经审批；提示词与权限门控双保险。
- 修复会话可能较长：提示词只包含非 INFO 项并做截断。
- 真实 LLM 链路无法在 CI 覆盖：CI 用 fake client 验证提示词/摘要/接线；真实调用手动验证。

## 7. 实施记录（2026-12-13）

- 新增 `console_repair.py`（脱敏提示词、安全动作目录、before/after 摘要）。
- `ConsoleApp.agent_repair` 发送提示词并自动复检；`/doctor agent`、`/fix agent [症状]`、`doctor --agent`、`fix --agent` 接线完成。
- 后端启动失败 / 顾问未完成时回退 `--explain`；工具调用仍走服务端权限门控。
- 135 个 console 相关测试通过；ruff；py38 `py_compile`。
