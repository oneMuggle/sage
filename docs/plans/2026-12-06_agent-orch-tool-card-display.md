# 工具卡展示重构（四维调研第二批）方案

> 日期：2026-12-06
> 分支：`feat/agent-orch-tool-card-display`
> 基线：`origin/main` @ `4b4f7ec6b`
> 来源：2026-12-06 四维增量调研「调用展示」建议（hermes ToolTrail / minimax tool-evidence / openclaw 失败态归一 / opencode waiting 状态）

## 1. 背景与目标

现状核对（以代码为准）：

- `detail / trace / result` 三档显示已存在（`features/chat/displayMode`），`result` 档已用汇总条折叠思考与工具调用 —— **不重做**；
- 专用渲染器已存在（bash / write_file / edit_file / web_search），共享 `ToolCallCard` 外壳（状态图标、折叠、耗时、变体摘要）；
- **真实缺口**：
  1. 工具结果是结构化 JSON（如 bash `{exit_code, stdout, stderr, truncated}`、read_file
     `{total_lines, content, truncated}`），但卡片把 JSON 原样展示，没有证据摘要；
  2. `inferToolStatus` 仅对结果字符串做 `error:/failed/traceback` 子串匹配 ——
     bash 非零退出（`exit_code: 1`）会被误标为成功；
  3. 审批等待在会话级有 `ApprovalDialog`，但**工具卡上没有"等待审批"状态**，
     且 `PermissionRequest` 没有 `tool_call_id`，无法精确关联到具体工具卡。

目标：把工具卡从「原始结果容器」升级为「证据视图」：状态准确、折叠行有信息量、
失败可诊断、等待审批可见。

## 2. 范围

| 里程碑 | 内容 | 主要文件 |
|---|---|---|
| M1 证据摘要 | 新纯函数 `evidence.ts`（结构化解析 + family 摘要）+ `ToolEvidencePreview` 组件；bash/read/search/edit/generic 统一 | `src/widgets/chat/toolRenderers/evidence.ts`、`ToolEvidencePreview.tsx`、`BashToolRenderer.tsx`、`FileWriteToolRenderer.tsx` |
| M2 失败态归一 | `inferToolStatus` 结构化优先（`is_error`/`success=false`/`exit_code≠0`/`error`），保留字符串兜底；`errorSummary` 折叠行展示错误首行 | `toolRenderers/ToolCallCard.tsx`、新增 `GenericToolCard.tsx` |
| M3 等待审批精确态 | 后端 `ApprovalRequest.tool_call_id`（可选）贯通 `to_dict` 与 agent 审批事件；前端按 `tool_call_id` 匹配 pending 审批，卡片显示「等待审批」状态 | `backend/services/permission_gate.py`、`backend/core/legacy/agent.py`、`chatAndEventTypes.ts`、`ToolCallCard.tsx`、`GenericToolCard.tsx` |
| M4 验证 | 后端定向 pytest；前端 vitest（证据/状态/等待态/回归）；tsc/eslint/prettier/架构棘轮 | — |

**明确不做**：

- 不重做 display-mode（detail/trace/result 已存在，hermes 式 per-section override 留待有需求）；
- 不做确定性进度条（后端无 progress fraction 数据）；
- 不做子代理树 token/cost rollup（待后端载荷扩展）；
- 不做 read/search 专用渲染器（generic 卡 + 证据预览已覆盖，避免渲染器膨胀）；
- 不迁移 `Message.tsx` 的整体结构，只抽取通用卡（控制架构棘轮）。

**架构约束**：`Message.tsx` 当前 1014 行 / 基线 1015 —— 通用卡 JSX 抽到
`GenericToolCard.tsx`（净减少约 60 行），新增逻辑全部落在新文件。

## 3. 技术方案

### M1 证据摘要（纯函数 + 组件）

`evidence.ts`：

- `parseStructuredResult(result: unknown): Record<string, unknown> | null`
  —— 字符串先尝试 JSON.parse（对象才接受），对象直接用；
- `buildToolEvidence(tc: ToolCall, status: ToolStatus): ToolEvidence`：
  - **shell**（bash/terminal/run_shell）：command、exitCode（结构化）、输出预览
    —— running 取尾部 8 行；failed 取尾部 6 行（stderr 优先）；success 取头部 3 行 +
    尾部 3 行（中段以「… 省略 N 行」标记）；`truncated` 字段透出；
  - **read**（read_file/file_summary）：path、total_lines、展示行数、
    truncated 提示「完整内容保留在会话记录中」、内容头部预览（4 行）；
  - **search**（codebase_search/web_search/search_web）：query、结果条数
    （JSON 数组长度或 `N results` 文本解析）；
  - **edit**（write_file/edit_file）：写入行数；edit_file 额外生成
    `- old` / `+ new` 行级预览（各限 6 行、每行 ≤120 字符）；
  - **generic**：参数紧凑摘要 + 结果头 3 / 尾 3 行（省略标记）；
  - 所有路径结果截断时统一返回 `truncated: true` 供组件显示提示。

`ToolEvidencePreview.tsx`：按 `ToolEvidence` 渲染（等宽小字号，与既有
`ToolCallResult` 视觉一致）；`data-testid="tool-evidence"`；通用卡与 bash 卡复用。

### M2 失败态归一

- `inferToolStatus`（保持导出与签名兼容）：
  1. `metadata.blockReason` → error（既有）；
  2. 结构化解析：`is_error === true` / `success === false` / `exit_code`（或
     `exitCode`）非 0 / 非空 `error` 字段 → error；
  3. 字符串兜底维持现状（`error:`/`failed`/`traceback`），避免破坏既有行为。
- `errorSummary(tc): string | null`：结构化 `error` 字段或结果首行，截断 160 字符；
  `ToolCallCard` 折叠态在标题右侧以 error 色展示。
- `GenericToolCard.tsx`：从 Message.tsx 抽出通用卡（状态图标、ToolCallTitle、
  duration、plugin owner、blocked、extras、结果区），结果区改为
  `ToolEvidencePreview`；`Message.tsx` 只保留 `<GenericToolCard ... />` 一行。

### M3 等待审批精确态

- 后端：`ApprovalRequest` 增加可选 `tool_call_id`；`to_dict` 仅在有值时输出；
  `ApprovalRequest.create(..., tool_call_id=None)`；agent `_build_approval_request`
  透传 `tc.id`。子代理镜像（`SubagentEventSink._on_permission_request`）原样携带。
- 前端：`PermissionRequest.tool_call_id?: string`；
  `ToolCallCard`（以及 GenericToolCard 共用状态）通过 `usePermissionState`
  匹配 `pendingBySession[*].tool_call_id === tc.id` → 状态升级为 `waiting`：
  spinner（warning 色）+ `aria-label="等待审批"`（专用卡 `data-testid="tool-call-status"`，
  通用卡沿用 `tool-status`）；收到应答后 store 清除，自动回到 running/success/error。
- 匹配纯函数 `isToolAwaitingApproval(toolCallId, pendingBySession)` 便于测试。

### 兼容与降级

- 旧后端（无 `tool_call_id`）→ 前端不匹配、无等待态，行为与现在一致；
- 结果非 JSON 字符串 → 走 generic 字符串预览（头尾截断），不破坏现有格式；
- 预算/审批/媒体等 extras 路径不变。

## 4. 实施步骤

- [x] M1 evidence 纯函数 + ToolEvidencePreview + bash/file/generic 接入
- [x] M2 inferToolStatus 结构化 + errorSummary + GenericToolCard 抽取
- [x] M3 后端 tool_call_id 贯通 + 前端等待态（AgentEvent wire 补 is_error）
- [x] M4 本地验证（pytest / vitest / tsc / eslint / prettier / 架构棘轮）
- [x] M5 提交 + PR + CI 绿

**M5 结果**：PR #3561；CI 全绿（All Checks pass：Backend 18m9s / Frontend 23m31s /
Legacy smoke / Electron 构建双平台与 smoke / 架构门禁）；code review 两个 HIGH 与四个
MEDIUM 已全部修复（含 `Message.blocked.test.tsx` 回归）。另修复 CI 暴露的审批事件契约
测试（`test_agent_permission_flow` 精确键集补 `tool_call_id`）。等待用户合并；合并后执行
win7 同步（`feat/tool-card-display-win7`，py38 验证）。

**M4 验证记录**：后端 `test_permission_gate.py` + `test_agent_state.py` 35 passed；
前端 toolRenderers / GenericToolCard / Message / chatStreamRuntime 定向 50 文件 334 passed；
`tsc --noEmit` 通过；ESLint 0 error（仅既有 formatDuration fast-refresh warning）；
Prettier、ruff、py38 兼容（0 违规）、架构棘轮全绿。`Message.tsx` 1015→946 行（通用卡抽取，
棘轮余量 +69）。

**code review 修复（WARNING → 已处理 2 HIGH / 4 MEDIUM）**：
①被拦截卡不再重复错误摘要（BlockedCard 已承载）；②`pickHeadTail(tail=0)` 修复
`slice(-0)` 整组重复；③shell 结构化空输出不再回退原始 JSON；④read 结构化无 content 时
仍可展开全文；⑤`parseStructuredResult` 单条 memo + `ToolEvidencePreview` useMemo
（避免大结果重复 JSON 解析）；⑥补充 search/空输出/尾随换行/edit 真实行数/专用卡等待态
测试。全量 `src/widgets/chat` 211 文件 1111 passed。

## 5. 风险评估

| 风险 | 应对 |
|---|---|
| `Message.tsx` 棘轮超限 | 先抽取 GenericToolCard（净减行），再加逻辑 |
| 字符串启发式误判（内容含 "failed"） | 结构化判定优先；字符串兜底保持不变，避免行为漂移 |
| 审批协议新增字段影响旧消费者 | 可选字段、仅在有值时输出；前端类型 optional |
| `usePermissionState` 订阅导致工具卡重渲染 | 仅在卡内用 select 单值（匹配到的 request 或 null），非整表订阅 |
| win7 py38 兼容 | 新后端代码不用 3.9+ 语法；win7 同步时再验证 |

## 6. 依赖

- 无数据库迁移；审批事件协议新增可选字段（向后兼容）；
- 无新 IPC 通道。
