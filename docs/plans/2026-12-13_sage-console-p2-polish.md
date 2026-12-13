# Sage Console M5 打磨：Markdown / 补全 / 附件 / 解释

> 状态：已完成（2026-12-13，feat/sage-console-p2）
> 日期：2026-12-13
> 前置：Sage Console 已在 main #3713 / win7 #3724 合并；technical §211（win7 §214）、user-manual §66（win7 §67）
> 关联文档：[211 Sage Console](../technical/214-sage-console.md)、[66 终端模式](../user-manual/67-sage-console.md)

---

## 1. 背景

Sage Console 的 P0/P1 已完成（headless 后端、流式聊天、审批/提问、会话/技能/任务、doctor 可执行修复）。本轮补齐计划中的 M5 P2 打磨项，提升日常终端使用体验。

## 2. 范围

| 项 | 方案 |
|---|---|
| Markdown 渲染 | 行级流式渲染（标题/列表/引用/代码围栏/行内代码/粗体/链接），纯 stdlib，默认开启，`/markdown` 与 `--no-markdown` 可关 |
| Slash 补全 | POSIX readline 补全 `/` 开头的命令；无可补全时静默 |
| 多行输入 | 行尾 `\` 续行，或 `"""..."""` 块；只对聊天文本生效，slash 命令保持单行 |
| 附件 `@path` | 解析消息中的 `@路径`，走 `POST /api/v1/chat/attachments` 上传，携带 `attachment_media_ids`；失败保留原文并警告 |
| `doctor --explain` | 确定性解释：按严重度分组 + 给出有序处理建议；不依赖 LLM |
| 可选 TUI | 若 `prompt_toolkit` 已安装则用 `PromptSession` 读取输入，否则回退 stdlib `input`（不新增硬依赖） |

**不做**：agentic 修复（`--agent` 逐动作审批）继续延后；附件目前仅支持后端白名单类型（文本/文档/音频）。

## 3. 涉及文件

- 新增 `backend/cli/console_markdown.py`（行级 Markdown 渲染器）
- `backend/cli/console_events.py`（集成 Markdown，交互事件前 flush）
- `backend/cli/console_client.py`（multipart 附件上传）
- `backend/cli/console_repl.py`（`@path`、多行输入、readline 补全、可选 PromptSession）
- `backend/cli/console_commands.py`（`/markdown`、`/doctor explain`）
- `backend/cli/console_doctor.py`（`explain_results` 与 `--explain`）
- `backend/cli/console.py`（`--no-markdown`、`--explain` 参数）
- 测试：`backend/tests/unit/cli/test_console_{markdown,events,client,repl,commands,doctor,cli}.py`
- 文档：technical §211、user-manual §66（win7 同步时对应 §214/§67）

## 4. 实施步骤

- [x] M5.1 `console_markdown.py`：行缓冲 + 围栏状态 + 行内样式 + 非 TTY 去样式；单测
- [x] M5.2 EventRenderer 集成：`content_delta` 经 Markdown 行缓冲；tool/done/failed/审批/提问前 flush；`/markdown` 与 `--no-markdown`；单测
- [x] M5.3 `ConsoleClient.upload_attachment`：multipart 上传 + `media_ref.id` 解析；单测（注入原始传输层）
- [x] M5.4 REPL：`@path` 解析与上传、行尾 `\` / `"""` 多行、readline 命令补全、可选 `PromptSession`；单测
- [x] M5.5 doctor `explain_results` + `--explain` / `/doctor explain`；单测
- [x] M5.6 文档更新 + py38/ruff/冒烟 + PR

## 5. 测试与验收

- Markdown：标题/列表/引用/围栏/行内代码/粗体/链接/无颜色模式；跨 chunk 行缓冲；flush 行为
- 附件：multipart 头/文件名/内容类型；`media_ref.id` 缺失报错；上传失败不阻塞消息
- 多行：`\` 续行、`"""` 块、slash 命令不触发续行
- doctor：CRITICAL 优先、建议顺序、JSON 模式包含 explanation
- 兼容：Python 3.8 `py_compile`；无第三方硬依赖（prompt_toolkit 可选）

## 6. 风险

- 流式 Markdown 以"行"为粒度，单行超长时仍会整行输出（可接受）；
- `@` 符号在普通文本中可能误判：仅当路径存在且是文件时上传，否则保留原文；
- 附件类型受后端白名单限制，错误通过 warning 透传；
- prompt_toolkit 未安装时不启用，不影响 Win7 兼容。

## 7. 实施记录（2026-12-13）

- 新增 `backend/cli/console_markdown.py`；`EventRenderer` 支持 `markdown=` 与 `set_markdown()`/`flush()`。
- `ConsoleClient.upload_attachment`（multipart `file`）+ `attachment_media_id`。
- REPL：`@path`/`@"带空格路径"`、`\` 续行、`"""` 块、readline 命令/路径补全、可选 `PromptSession`。
- doctor：`explain_results` + `--explain`/`/doctor explain`；`--no-markdown`/`/markdown`。
- 测试：125 passed（含既有 console 套件）；`ruff` 通过；Python 3.8 `py_compile` 通过。
- 真实冒烟：`doctor --explain` 输出分组解释；真实后端附件上传成功（`media_kind=document`，`/api/v1/media/<id>`）。
