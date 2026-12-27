# 211. Sage Console：前端失联时的终端 REPL / CLI

> 最后更新：2026-12-13
> 适用分支：main + release/win7
> 关联文档：[41 sage doctor](./41-sage-doctor.md)、[144 Win7 救援工具](./144-win7-rescue-doctor.md)、[152 Web Fallback](./152-web-fallback-mode.md)、[20 Electron](./20-electron.md)

---

## 211.1 背景与定位

内网 / Win7 / 受控终端中，Electron 前端可能被 EDR / 管控软件拦截；兼容浏览器也可能被策略限制，或无图形环境可用。已有的修复工具（`SageDoctor.cmd` / `backend.cli.rescue`）能诊断与修复，但不能在失联期间继续使用 Sage。

`Sage Console` 补齐终端完整客户端这一层：

| 层级 | 通道 | 依赖 | 文档 |
|---|---|---|---|
| L0 | Electron 桌面端 | Chromium renderer | [20](./20-electron.md) |
| L1 | 网页模式 `SageWeb.cmd` | 兼容浏览器 | [152](./152-web-fallback-mode.md) |
| **L2** | **终端 `sage` REPL** | **终端 + Python** | **本章** |
| L3 | 修复工具 `SageDoctor.cmd` / `sage rescue` | 终端 + Python | [144](./144-win7-rescue-doctor.md) |
| L4 | 支持包 / 放行清单 | 文件系统 | [144](./144-win7-rescue-doctor.md) |

设计原则：**REPL 是同一套 FastAPI 后端的瘦客户端**，与 Electron / Web 模式共用 SageAgent 内核；不复制业务逻辑，不直接驱动 Agent。

## 211.2 架构

```
┌────────────────────────── 终端 ──────────────────────────┐
│  sage (REPL)  /  sage chat -p --json  /  sage doctor      │
│  流式渲染 · 审批/提问内联 · slash 命令 · 历史             │
└──────────────┬───────────────────────────────────────────┘
               │ HTTP + NDJSON（仅 127.0.0.1，Bearer 本地凭据）
┌──────────────▼───────────────────────────────────────────┐
│  Headless Sage Backend（uvicorn 子进程）                 │
│  /api/v1/chat/stream · /sessions · /permissions ·         │
│  /questions · /skills · /jobs · /model-catalog            │
│  LocalAuthMiddleware(SAGE_LOCAL_AUTH_TOKEN)               │
└──────────────┬───────────────────────────────────────────┘
               │ 共享 SQLite / 后台服务（leader lease 单调度者）
┌──────────────▼───────────────────────────────────────────┐
│  SageAgent 内核（与 Electron / Web 模式同一套）           │
└──────────────────────────────────────────────────────────┘
```

### 211.2.1 启动协商

`sage` 默认进入 REPL：

1. 环境已注入 `SAGE_LOCAL_AUTH_TOKEN` + `BACKEND_URL`（或 `PYTHON_BACKEND_PORT`）→ **attach**；
2. 否则从 `8765` 起选空闲端口（复用 `backend.cli.web.pick_port`），生成进程内 token，spawn `python -m backend.main`，轮询 `/health`（30s）；
3. 启动失败 → 打印子进程日志尾部（`<userData>/logs/console-backend.log`）→ 自动运行 doctor → 交互终端下进入 rescue REPL；
4. 就绪 → 新建或恢复会话，进入 REPL。

退出时回收子进程（SIGTERM → 超时 SIGKILL）。token 只通过子进程环境传递，**不落盘、不打印**；状态文件 `<userData>/console-server.json` 只含 `{schema, port, pid, started_at, log}`。

## 211.3 命令面

顶层子命令：

```text
sage                          # 交互 REPL（默认）
sage chat "..." [--json]      # 单发（print mode）；--json 输出 NDJSON
sage serve [--port N]         # 只启动 headless 后端
sage --attach-url URL ...     # attach 到已有后端（需 SAGE_LOCAL_AUTH_TOKEN）
sage doctor [--fix] [--dry-run] [--json] [--yes] [--explain] [--agent]
sage fix [--agent] [症状...]  # 按症状引导的修复向导；--agent 进入修复顾问会话
sage fix                      # 按症状引导的修复向导
sage sessions [list|new|resume <id>]
sage status
sage support                  # 转调 rescue report
sage web [args...]            # 转调 backend.cli.web（L1）
sage rescue [args...]         # 转调 backend.cli.rescue（L3）
```

REPL 内 slash 命令：`/help /new /sessions /resume /model /status /doctor [fix|dry-run|explain|agent] /fix agent [症状] /markdown [on|off] /compact /skills /jobs /support /rescue /web /verbose /clear /exit`。普通文本 = 发消息。

- `@路径` 附加文件（含空格用 `@"路径"`），上传后随消息携带 `attachment_media_ids`；
- 行尾 `\` 续行，或输入 `"""` 开始/结束多行块；Tab 补全 slash 命令与 `@` 路径；
- `--no-markdown` / `/markdown off` 关闭 Markdown 渲染，`--json` 模式始终输出原始事件。

## 211.4 流式事件与交互

消费 `POST /api/v1/chat/stream` → `GET /api/v1/chat/stream/{streamId}`（NDJSON）。渲染规则（`console_events.py`）：

| state | 表现 |
|---|---|
| `content_delta` | 增量正文 |
| `reasoning_delta` | `/verbose` 时暗色输出 |
| `tool_call` / `tool_result` | `→ name(args)` / 截断结果（错误 `✗`） |
| `permission_request` | 内联审批：`[y]允许 [n]拒绝 [a]允许并记住（本会话）` |
| `ask_user_question` | 编号选项 + 自定义输入 |
| `retry` / `step_done` / `iteration_checkpoint` | 重试提示 / 步骤分隔 / 预算延长 |
| `done` / `failed` | 页脚（tokens/耗时/截断）或结构化错误 |

- 审批应答 `POST /api/v1/permissions/{id}/answer`（非交互模式自动拒绝，fail-closed）；提问应答 `POST /api/v1/questions/{id}/answer`（非交互按默认值继续）。
- 进入 REPL / 每轮结束后补拉 `GET /permissions/pending`、`GET /questions/pending`，避免 agent 永久等待。
- Ctrl+C：首次 `POST /api/v1/interrupt {stream_id}` 并重连流；再次放弃等待。
- 未知 state 默认静默，`/verbose` 时打印；契约测试锁定 `KNOWN_STATES` 与 `AgentState` 枚举一致。
- 正文默认按**行级 Markdown** 渲染（标题/列表/引用/代码围栏/行内代码/粗体/链接）；代码围栏内不做行内样式；非 TTY 只做结构转换、不注入 ANSI。交互事件（工具调用、审批、提问、done/failed）前会先 flush 残余行。
- 模型输出先剥离 ANSI/CSI/OSC 控制序列，防止终端转义注入。

## 211.5 智能修复

新增 `backend/services/rescue/remediation.py`：检查名 → 可执行动作注册表（与 check 实现解耦）。

| 检查 | 动作 | 风险 | 确认 |
|---|---|---|---|
| `port_backend` | 结束占用端口的孤儿进程（Windows） | system | 是 |
| `log_dir_size` | 备份并截断超大日志（默认 10MB） | data | 是 |
| `config_integrity` | 损坏配置移入 `backups/quarantine/` | data | 是 |
| `sqlite_writable` | 创建缺失的用户数据目录并验证可写 | low | 否 |
| `backend_health` | 启动 headless 后端（doctor 调用路径） | low | 否 |

`sage doctor --fix` 流程：体检 → 列出可修复项（风险/是否确认）→ `--dry-run` 只打印计划 → 逐项确认执行 → 写 `diagnostics/rescue-actions.jsonl` 审计 → **复检**受影响检查。退出码与 doctor 一致（0/1/2）。

`sage fix` 按症状筛选检查：
- 界面打不开 / 白屏 → `frontend_dist`、`port_backend`、`backend_health`、`config_integrity`、`sqlite_writable`；
- 后端起不来 → `conda_env`、`py_version_match`、`heavy_deps`、`sqlite_writable`、`port_backend`、`config_integrity`；
- 连不上模型 → `llm_config`、`network`；
- 疑似被安全软件拦截 → 引导 `sage rescue` 的 security / allowlist。

无法安全自动处理的项（conda 环境、缺依赖、前端构建产物）只输出 fix_hint，不自动执行。

`sage doctor --explain` / `/doctor explain` 输出**确定性解释**：按 CRITICAL/WARN 分组，并给出按优先级排序的处理建议（不依赖 LLM）。`--explain --json` 输出 `{"report": ..., "explanation": ...}`。

**Agentic 修复（`--agent`）**：后端可启动时，本地运行 doctor → 组装提示词（CRITICAL/WARN + fix_hint + 安全动作目录，自动脱敏）→ 通过现有 chat 流交给修复顾问；工具调用继续走服务端权限门控与终端逐项审批；完成后自动复检并打印 before/after 摘要。`doctor --agent` 为单轮诊断，`fix --agent` 保持同一会话进入 REPL 继续修复。后端启动失败或未配置模型端点时回退 `--explain`，**不自动执行危险命令**。

## 211.6 安全

- 仅绑定 `127.0.0.1`；所有 `/api/*` 走 `LocalAuthMiddleware` Bearer 凭据。
- token 不落盘、不进 argv、不打印；状态文件无 token。
- 审批默认拒绝；REPL 不提供"全部允许"开关；`remember` 语义与前端一致（服务端校验）。
- 破坏性修复必须确认（`--yes` 仅供脚本），执行前备份，审计写入 `rescue-actions.jsonl`。
- 终端输出剥离控制序列；非 TTY 关闭着色与交互提示。

## 211.7 模块

| 路径 | 职责 |
|---|---|
| `backend/cli/console.py` | 入口、argparse、子命令分发 |
| `backend/cli/console_server.py` | 端口/token、spawn/attach、`/health` 探活、回收 |
| `backend/cli/console_client.py` | HTTP/NDJSON 客户端、鉴权头、错误映射 |
| `backend/cli/console_events.py` | 事件渲染、ANSI 清洗、NDJSON 输出 |
| `backend/cli/console_markdown.py` | 行级 Markdown 渲染（围栏状态、行内样式） |
| `backend/cli/console_repair.py` | 修复顾问提示词、脱敏、before/after 复检摘要 |
| `backend/cli/console_repl.py` | 交互循环、会话、审批/提问、流消费 |
| `backend/cli/console_commands.py` | slash 命令解析 |
| `backend/cli/console_doctor.py` | doctor + 修复编排（CLI/REPL 共用） |
| `backend/services/rescue/remediation.py` | 检查 → 修复动作注册表 |
| `resources/SageCLI.cmd` | Windows 安装版启动器（bundled Python） |
| `scripts/sage-cli.sh` / `.bat` | 源码环境启动器 |

打包：`electron-builder.yml` 的 `extraFiles` 复制 `SageCLI.cmd`；`build/installer.nsh` 创建/清理开始菜单「Sage 终端模式」。

## 211.8 测试

| 层 | 文件 |
|---|---|
| 事件渲染/ANSI 清洗/契约 | `backend/tests/unit/cli/test_console_events.py` |
| Markdown 行级渲染 | `backend/tests/unit/cli/test_console_markdown.py` |
| 修复顾问提示词/复检摘要 | `backend/tests/unit/cli/test_console_repair.py` |
| HTTP 客户端路径与载荷 | `backend/tests/unit/cli/test_console_client.py` |
| 进程生命周期（fake spawn/health） | `backend/tests/unit/cli/test_console_server.py` |
| REPL 聊天/审批/提问/JSON 模式 | `backend/tests/unit/cli/test_console_repl.py` |
| slash 命令 | `backend/tests/unit/cli/test_console_commands.py` |
| doctor 修复编排 | `backend/tests/unit/cli/test_console_doctor.py` |
| CLI 解析与子命令委托 | `backend/tests/unit/cli/test_console_cli.py` |
| 修复注册表（dry-run/确认/审计/隔离） | `backend/tests/unit/services/test_rescue_remediation.py` |

冒烟：隔离 `SAGE_USER_DATA_DIR` 下 `printf '/exit\n' | python -m backend.cli.console` 验证真实 spawn → 建会话 → 退出 → 回收。

## 211.9 已知限制 / 后续

- 已实现 M5：行级 Markdown、slash/路径补全、多行输入、`doctor --explain`、`@path` 附件、可选 prompt_toolkit 输入。
- 已实现 Agentic 修复：后端辅助的修复顾问（`doctor --agent` / `fix --agent`），工具调用逐动作审批，完成后自动复检；后端不可用或无模型配置时回退 `--explain`。
- 未实现：不依赖后端的直接 LLM 修复（后端完全无法启动时仍使用确定性诊断/修复）。
- 多后端共享同一 SQLite 依赖既有 leader lease 保证单调度者；优先 attach。
- EDR 同时拦截 Python 时无解，走支持包 / 放行清单 / IT 人工路径。
- Win7 无 readline：退化为普通 `input()`；prompt_toolkit 未安装时同样回退，不引入第三方硬依赖。
