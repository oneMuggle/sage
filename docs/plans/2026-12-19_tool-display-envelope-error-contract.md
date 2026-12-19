# 结构化工具展示信封 + 类型化错误契约（P1-1）

> 2026-12-19 · 第五轮对标（round5）未交付 P1 —— 「结构化工具展示契约
> （`display` + `error{code,message,retryable}`）」。借鉴 ZCode
> `toolResultDisplay.ts` 严格 schema + `error{code,message}`、OpenCode ToolState
> union + ToolErrorCard、deepseek-harness `tool/result.error{name,code,reason}`、
> minimax `failedActionsByCode`。

## 背景与目标

现状：工具结果到前端只是一段 `result` 字符串，前端靠 `toolStatus.ts` 的字段
启发式（`is_error`/`success`/`exit_code`/`error`）+ 字符串匹配（`error:`/
`failed`/`traceback`）推测失败，`errorSummary` 从候选字段里找一行文案，没有
**类型化错误码**（无法按 code 映射 i18n/可重试语义），也没有**结构化展示**
（`display`）信封供渲染器消费。

目标（全部向后兼容、opt-in）：

- **后端 `ToolResult`** 增可选 `display`（`{kind, summary?, details?}`）与
  `error_info`（`{code, message?, retryable?}`）；`agent` 序列化把 `display`
  并入成功结果 JSON（保留原顶层字段）、把 `error_info` 包成
  `{"success": false, "error": ..., "error_info": {...}}`（仅提供时生效）；
- **代表工具 opt-in**：`bash`（terminal display + 超时 `timeout`/可重试 error_info）、
  `file_tool.read_file`（read display + not_found 类型化失败）；
- **前端** 新模块 `src/shared/lib/toolCallEnvelope.ts`：`parseStructuredToolResult`
  （memo，自 toolStatus 迁出）、`parseToolDisplay`、`parseToolError`
  （类型化优先 → blockReason → 遗留结构化信号/字符串启发式统一收口，产出
  `{code, message, retryable}`）；`toolStatus.inferToolStatus` 优先类型化错误
  （并 re-export 旧 `parseStructuredResult` 保持调用方不变）；`errorSummary`
  复用类型化 message；`GenericToolCard` 展示类型化错误码标签（i18n）与
  `display.summary` 摘要。
- i18n zh/en 增 `toolError.code.*` / `toolError.retryable` 文案。

## 涉及文件与模块

| 文件 | 变更 |
|---|---|
| `backend/tools/base.py` | `ToolResult` 增可选 `display` / `error_info`（含 `to_dict`）；`TOOL_DISPLAY_KINDS`、`normalize_tool_display`、`normalize_tool_error` |
| `backend/core/legacy/agent.py` | 成功路径：`display` 规范化后并入结果 JSON（dict 顶层展开 + `display` 键；非 dict → `{"content": ..., "display": ...}`）；失败路径：`error_info` → `{"success": false, "error": ..., "error_info": ...}`（优先于 block_payload/browser_meta 旧分支） |
| `backend/tools/bash_tool.py` | 成功结果附 `display={kind:'terminal', summary:'exit N', details:{exit_code, duration_seconds}}`；超时失败附 `error_info={code:'timeout', retryable: True}` |
| `backend/tools/file_tool.py` | `read_file` 成功附 `display={kind:'read', summary:'N 行', details:{total_lines, truncated}}`；文件不存在失败附 `error_info={code:'not_found', retryable: False}` |
| `src/shared/lib/toolCallEnvelope.ts`（新） | 纯逻辑：`parseStructuredToolResult`（memo）、`parseToolDisplay`、`parseToolError`、`parseToolCallEnvelope`、`isRetryableToolError`、`toolErrorLabelKey`、`DEFAULT_RETRYABLE_CODES`、`TOOL_DISPLAY_KINDS`/`TOOL_ERROR_CODES` |
| `src/widgets/chat/toolRenderers/toolStatus.ts` | `parseStructuredResult` 改 re-export 自 shared（API 不变）；`inferToolStatus` 经 `parseToolError` 统一判定（aborted/无结果优先不变）；`errorSummary` 用类型化 message（保留 error→stderr→message→raw 优先序与 160 截断） |
| `src/widgets/chat/GenericToolCard.tsx` | 头部展示类型化错误码标签（`data-testid="tool-error-code"` + i18n label + 可重试提示）与 `display.summary` 徽章（`data-testid="tool-display-summary"`） |
| `src/shared/lib/i18n/locales/{zh,en}/workspaceAndTools.ts` | `toolError.code.*` / `toolError.retryable` |
| `docs/technical/241-tool-display-envelope-error-contract.md` + README | 技术章节（main §241；win7 按合并时现状顺延） |

## 数据与契约

- 成功结果（含 display）：`{"content"?: any, ...原顶层字段, "display": {"kind": "terminal|read|diff|search|table|text", "summary"?: str, "details"?: any}}`。
- 失败结果（含 error_info）：`{"success": false, "error": str, "error_info": {"code": str, "message"?: str, "retryable"?: bool}}`。
- 错误码（前端 known set）：`permission_denied` / `invalid_args` / `blocked` /
  `blocked_content` / `timeout` / `aborted` / `not_found` / `tool_error`；未知
  code 原样保留（i18n 回落 `tool_error`）。
- 可重试默认：`invalid_args` / `timeout` = true；其余 false（载荷 `retryable` 优先）。
- 遗留仅字符串结果仍按旧启发式得到 `tool_error` / 前缀推断（`权限拒绝`→permission_denied、
  `[参数错误]`→invalid_args、`[拦截]`→blocked、`[中断]`→aborted、`tool_timeout`/超时→timeout）。

## 实施步骤

- [x] 步骤 1：后端 `ToolResult.display/error_info` + normalizers + agent 序列化 + bash/read_file opt-in + 单测。
- [x] 步骤 2：前端 `toolCallEnvelope.ts` + `toolStatus.ts` 重构 + 单测（等价性/类型化优先/错误码/retryable/i18n key）。
- [x] 步骤 3：`GenericToolCard` 错误码标签 + display.summary + i18n + 组件测试；既有 toolRenderers/Message 测试回归。
- [x] 步骤 4：文档 §241 + README；全量门禁（ruff / py38 / import-linter / tsc / eslint / prettier / vitest / architecture）；独立 subagent code review 并按发现修复。
- [ ] 步骤 5：main PR → CI 绿 → squash merge → win7 cherry-pick → CI 绿 → merge → 计划删除 docs PR 双分支 → 清理 → 更新记忆。

## 风险评估与依赖

- **兼容性**：`display`/`error_info` 均可选、默认 None；不提供时序列化逐字不变；
  旧前端 `parseStructuredResult` 字段解析不变（envelope 保留顶层字段）。
- **行为**：前端 `inferToolStatus` 结果与旧逻辑等价（统一经由 `parseToolError`），
  新增仅对带 typed error 的载荷产生更精确 code。
- **架构棘轮**：`GenericToolCard.tsx` / `base.py`（若受棘轮）按实值更新；新文件小模块。
- **py38**：后端仅标准 typing。
- 依赖：无新表/无迁移。
