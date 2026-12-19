# 结构化工具展示信封 + 类型化错误契约（P1-1）

> 2026-12-19 · 第五轮对标（round5）未交付 P1 —— 「结构化工具展示契约
> （`display` + `error{code,message,retryable}`）」，替换前端字符串启发式。
> 借鉴 ZCode `toolResultDisplay.ts` 严格 schema + `error{code,message}`、
> OpenCode ToolState union + ToolErrorCard、deepseek-harness
> `tool/result.error{name,code,reason}`、minimax `failedActionsByCode`。

## 1. 背景

工具结果到前端此前只是一段 `result` 字符串：前端 `toolStatus.ts` 用字段启发式
（`is_error` / `success=false` / `exit_code≠0` / 非空 `error`）与字符串匹配
（`error:` / `failed` / `traceback`）推测失败，`errorSummary` 从候选字段里找
一行文案。没有**类型化错误码**（无法按 code 映射 i18n / 可重试语义），也没有
**结构化展示**（`display`）信封供渲染器和卡片头消费。

## 2. 后端契约（全部可选、opt-in、向后兼容）

### 2.1 `ToolResult` 扩展（`backend/tools/base.py`）

- `ToolResult.display: Optional[Dict[str, Any]]` — 展示信封
  `{kind, summary?, details?}`；`kind` 白名单
  `TOOL_DISPLAY_KINDS = {"terminal","read","diff","search","table","text"}`。
- `ToolResult.error_info: Optional[Dict[str, Any]]` — 类型化错误
  `{code, message?, retryable?}`。
- `to_dict()` 仅在非 None 时附 `display` / `error_info`（旧工具零变化）。
- 规范化器（fail-open，非法返回 None）：
  - `normalize_tool_display(display)`：校验 `kind` 白名单；`summary` 去空白截断
    200；`details` 非 None 时原样保留；
  - `normalize_tool_error(error_info)`：`code` 非空字符串（去空白 + 小写 + 截断 64，
    大小写归一后前端 i18n / retryable 默认表才可命中）；`message` 截断 500；
    `retryable` 仅接受 bool（非 bool 丢弃，由前端按 code 默认）。

### 2.2 agent 序列化（`backend/core/legacy/agent.py`）

- **成功路径**：`display` 合法时并入结果 JSON —— `output_value` 为 dict 时
  保留原顶层字段并追加 `"display"` 键；非 dict 时包成
  `{"content": ..., "display": ...}`。无 `display` 时序列化逐字不变。
- **失败路径**：`error_info` 合法时输出
  `{"success": false, "error": <工具 error 文案>, "error_info": {...}}`，优先于
  web 拦截 / `browser_meta` 旧信封分支（不带 `error_info` 时旧分支不变）。

### 2.3 代表工具 opt-in

| 工具 | 成功 `display` | 失败 `error_info` |
|---|---|---|
| `bash` | `{kind:"terminal", summary:"exit N", details:{exit_code, duration_seconds}}` | 超时 → `{code:"timeout", retryable:True}` |
| `read_file` | `{kind:"read", summary:"N 行", details:{total_lines, truncated}}`（去重 stub 同形） | 文件不存在 → `{code:"not_found", retryable:False}` |

## 3. 前端模块（`src/shared/lib/toolCallEnvelope.ts`）

纯逻辑（无 React / 无 IO），`toolStatus.ts` 与 `GenericToolCard` 共用；保留
既有 `normalizeToolCallEnvelope`（R19-W1 拦截信封 / 富媒体信封归一化）与
`auditToolCallEnvelopeGovernance` 不变。

- `parseStructuredToolResult`：JSON 对象字符串 / 对象本身 → record，带单条
  memo（自 `toolStatus.ts` 迁出；`toolStatus.parseStructuredResult` 改 re-export
  保持调用方 API 不变）。
- `parseToolDisplay(raw)`：`kind` 白名单校验 + `summary` 去空白并截断 200（与后端
  同口径，纵深防御）+ `details`。
- `parseToolError(tc)`：类型化优先 → `blockReason` → 遗留结构化信号 / 字符串
  启发式，返回 `{code, message, retryable}` 或 null：
  - 显式成功（`success=true` / `exit_code=0`）抑制类型化判定与字符串启发式
    （诊断类 `error_code` 字段不会翻转成功状态）；无成功标记的载荷（如仅
    `{error_info:{...}}`）仍按类型化报错；
  - 类型化来源：`error_info`（Sage 信封）、`error` 对象 `{code, reason}`（deepseek
    风格）、顶层 `error_code` + `retryable`；显式 `retryable` 优先，缺省按
    `DEFAULT_RETRYABLE_CODES = {invalid_args, timeout}`；
  - `metadata.blockReason` → `blocked_content`（retryable=false）；
  - 遗留判定与旧 `inferToolStatus` 等价（`is_error` / `success=false` /
    `exit_code≠0` / 非空 `error` / status 词 / `metadata.isError` / 原始字符串
    含 `error:`·`failed`·`traceback`；显式成功跳过该启发式，lowercase 带单条
    memo 避免大结果重复拷贝）；
  - 无类型化 code 时 `inferToolErrorCodeFromMessage` 按文案前缀推断：
    `[参数错误]`→invalid_args、`[拦截]`→blocked、`[中断]`→aborted、
    `权限拒绝`→permission_denied、`[工具错误]`→tool_error、含 `tool_timeout` /
    `执行超时`→timeout、`文件不存在`→not_found、其余 tool_error。
  - 未知 code 原样保留（i18n 回落 `tool_error`）。
- `parseToolCallEnvelope(tc)` → `{display, error, structured}`；
  `toolErrorSummary(error)`（首行 + 160 截断）；`isRetryableToolError`；
  `toolErrorLabelKey(code)` → i18n 键（未知回落 `toolError.code.tool_error`）。
- `TOOL_DISPLAY_KINDS` / `TOOL_ERROR_CODES`（`permission_denied` / `invalid_args` /
  `blocked` / `blocked_content` / `timeout` / `aborted` / `not_found` /
  `tool_error`）。

## 4. 接线

- `toolStatus.ts`：`inferToolStatus` 经 `parseToolError` 统一收口
  （aborted / 无结果优先不变）；`errorSummary` 用类型化 message（保留
  error → stderr → message → 首行优先序与 160 截断）。
- `GenericToolCard.tsx` 与 `ToolCallCard.tsx`（bash / read_file 等专用渲染器
  共用外壳）：头部新增类型化错误码标签（`data-testid="tool-error-code"`，i18n
  标签 + `· 可重试` 后缀）与 `display.summary` 徽章
  （`data-testid="tool-display-summary"`）；被拦截结果（`metadata.blockReason`）
  不显示错误码标签（原因由 BlockedCard 承载）。
- i18n zh/en：`toolError.code.{permission_denied,invalid_args,blocked,blocked_content,timeout,aborted,not_found,tool_error}`、
  `toolError.retryable`。

## 5. 契约速查

| 场景 | 结果 |
|---|---|
| 成功 + display（dict content） | `{...原顶层字段, "display": {...}}` |
| 成功 + display（非 dict content） | `{"content": <value>, "display": {...}}` |
| 成功无 display | 与旧序列化逐字一致 |
| 失败 + error_info | `{"success": false, "error": str, "error_info": {...}}` |
| 失败无 error_info | 旧分支（block payload / browser_meta / 纯错误字符串）不变 |
| 前端未知 error code | code 原样保留，标签回落「工具错误」 |

## 6. 测试

- `backend/tests/unit/test_tool_display_envelope.py`：`normalize_tool_display` /
  `normalize_tool_error` / `to_dict`、agent 序列化五例（dict 合并、非 dict 包装、
  无 display 旧路径、typed error 信封、error_info 优先于 block_payload）、
  bash / read_file opt-in（display + error_info）。
- `src/shared/lib/__tests__/toolCallEnvelope.test.ts`：解析器 / 类型化优先 /
  retryable 默认 / blockReason / 遗留前缀推断 / display 白名单 / 摘要截断 /
  i18n 键；保留原 `normalizeToolCallEnvelope` 全套用例。
- `src/widgets/chat/__tests__/GenericToolCard.test.tsx`：错误码标签 + retryable
  后缀、非重试、未知 code 回落、类型化优先于旧前缀、display.summary、被拦截
  时不显示错误码标签。
- `src/widgets/chat/toolRenderers/__tests__/ToolCallCard.envelope.test.tsx`：专用
  渲染器外壳（bash 超时错误码 + read_file display.summary + blocked 隐藏）。
- `toolStatus.test.ts`：类型化错误状态/摘要、显式成功不翻转、空串失败回退。
- 回归：`toolStatus.test.ts`、toolRenderers 全套、Message / send-message 全套，
  以及受影响的 64 个后端测试文件。
