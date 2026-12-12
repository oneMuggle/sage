# Sage Console：前端失联时的终端 REPL/CLI 兜底方案

> 状态：M1–M4 已实施（2026-12-12，feat/sage-console），M5 待办
> 日期：2026-12-12
> 分支：main（实施后需 cherry-pick 到 release/win7，见 §9）
> 关联文档：[41 sage doctor](../technical/41-sage-doctor.md)、[144 Win7 救援工具](../technical/144-win7-rescue-doctor.md)、[152 Web Fallback](../technical/152-web-fallback-mode.md)

---

## 1. 背景与目标

### 1.1 问题

内网 / Win7 / 受控终端环境中，Electron 前端可能被 EDR / 终端管控软件拦截（终止 renderer、注入 hook、阻断未签名可执行文件），导致：

- 桌面端启动闪退或白屏；
- 已有的 `SageWeb.cmd` 网页模式依赖兼容浏览器，若浏览器也被策略限制、或无图形环境（SSH / 远程终端），同样不可用；
- 现有 `SageDoctor.cmd` / `backend.cli.rescue` 只能"诊断 + 修复 + 配置"，**不能在失联期间继续使用 Sage 的核心能力**（对话、会话、技能、任务）；
- `sage doctor` 的检查结果只有 `fix_hint` 文本，**没有可执行的修复动作**，修复仍靠人逐条手工处理。

### 1.2 目标

提供一个与 Claude Code / Claude Code Desktop 同构的兜底通道：

1. **单一入口 `sage`**：终端里启动即可用；自动连接或拉起 headless 后端，失败时自动降级到诊断/修复。
2. **功能尽可能多**：失联期间可继续聊天（流式）、恢复会话、切换模型、响应工具审批与提问、列出/运行技能、查看/取消后台任务、生成支持包。
3. **智能修复**：doctor 检查从"只给建议"升级为"可执行修复注册表"（`--dry-run` / `--fix` / 审计 / 备份），并增加按症状引导的修复向导；可选 LLM 解释。
4. **不复制业务逻辑**：REPL 是同一套 FastAPI 后端能力的**瘦客户端**，与 Electron / Web 模式共用 SageAgent 内核，避免两套实现漂移。

### 1.3 非目标

- 不在终端复刻桌面专属功能（文件选择器、Office 导入、窗口/托盘/桌宠、内置浏览器面板）。
- 不做远程网络暴露（只绑定 `127.0.0.1`）。
- 不自动处置安全软件（沿用 `rescue security` 的显式确认边界）。
- P0/P1 不自动执行 LLM 建议的命令；agentic 修复仅作为 P2 可选项，且逐动作确认。

---

## 2. 现状核查：此前方案落地没有？

**结论：REPL/CLI 方案已落地，但定位是"修复工具"，不是"功能兜底客户端"；doctor 仍不可自动修复。**

| 组件 | 落地情况 | 证据 | 差距 |
|---|---|---|---|
| `backend.cli.doctor` | 已落地，25+ 项检查，CRITICAL/WARN/INFO + `fix_hint` | `backend/cli/doctor.py`、`backend/cli/checks/*`、[41](../technical/41-sage-doctor.md) | 只有文本建议，无可执行修复 |
| `backend.cli.rescue` | 已落地，中文编号 REPL + `diag/config/repair/report/security/safe-mode/allowlist` | `backend/cli/rescue.py`（744 行）、`backend/services/rescue/*`、[144](../technical/144-win7-rescue-doctor.md) | 无 AI 对话、无会话/技能/任务；不进后端 |
| `SageDoctor.cmd` + Electron 看门狗 | 已落地，安装包内置、原生恢复对话框、安全模式 L0–L3 | `resources/SageDoctor.cmd`、`electron/rescueDialogs.ts`、[144](../technical/144-win7-rescue-doctor.md) | 仅修复入口 |
| Web Fallback（`SageWeb.cmd`） | 已落地，后端 + 系统浏览器，聊天/会话核心可用 | `backend/cli/web.py`、`backend/api/web_compat_routes.py`、[152](../technical/152-web-fallback-mode.md) | 依赖兼容浏览器；无浏览器/无图形环境时不可用 |
| 后端聊天/会话/审批 API | 已具备，Web 模式已验证可复用 | `POST /api/v1/chat/stream`、`GET /api/v1/chat/stream/{id}`、`/sessions`、`/permissions`、`/questions` | 无终端客户端消费 |

> 即：用户记忆中的方案（`rescue` REPL）确实落地了；本次是在其上补齐 **L2「终端完整客户端」** 与 **doctor 可执行修复** 两层。

---

## 3. 分层降级模型

| 层级 | 通道 | 依赖 | 状态 |
|---|---|---|---|
| L0 | Electron 桌面端 | Chromium renderer | 已实现 |
| L1 | 网页模式 `SageWeb.cmd` | 兼容浏览器（Chrome 109+/Firefox 102+） | 已实现（#152） |
| **L2** | **终端 `sage` REPL** | **终端 + Python（无浏览器、无 GUI）** | **本方案** |
| L3 | 修复工具 `SageDoctor.cmd` / `sage rescue` | 终端 + Python | 已实现（#144） |
| L4 | 支持包 / 放行清单（交 IT） | 文件系统 | 已实现（#144） |

自动降级路径：`sage` → 后端起不来 → 自动跑 doctor → 可修复项引导 `--fix` → 仍失败转 `rescue` REPL。用户始终只有一个入口。

---

## 4. 主流 AI 应用对标

| 模式 | 代表产品 | Sage 采纳方式 |
|---|---|---|
| 终端 REPL 为一等入口 | Claude Code、Codex CLI、Gemini CLI、Aider | `sage` 默认进入交互 REPL |
| 流式 token + 工具调用可视化 | Claude Code / Codex | 消费现有 NDJSON 流事件（`content_delta`/`tool_call`/`tool_result`） |
| Slash 命令 | Claude Code（`/doctor`、`/compact`、`/model`）、Gemini CLI | `/help`、`/doctor`、`/fix`、`/sessions`、`/model`、`/compact` 等 |
| 工具审批内联 | Claude Code（权限提示）、Codex（approval modes） | 渲染 `permission_request` 事件 → 调 `/api/v1/permissions/{id}/answer` |
| 结构化提问 | Claude Code AskUserQuestion | 渲染 `ask_user_question` → 调 `/api/v1/questions/{id}/answer` |
| 会话续接 | Claude Code `--continue` / `--resume` | `/resume`、`sage sessions resume <id>` |
| 非交互/无头模式 | Claude Code `-p`、Gemini `--prompt` | `sage chat "..." --json`，NDJSON 输出，便于脚本化 |
| 自检命令 | Claude Code `/doctor` | `sage doctor [--fix]` + 症状向导 `sage fix` |
| 服务端 + 瘦客户端 | Claude Code Desktop / CLI 共用核心 | REPL 走同一 `/api/v1` 契约，不 fork 业务逻辑 |
| 退出语义 | 一次 Ctrl+C 中断，二次退出 | 相同；中断调 `/api/v1/interrupt`（带 `stream_id`） |

---

## 5. 方案对比与选型

### 方案 A：在现有 `rescue` 菜单里加"聊天"入口

- 优点：改动最小。
- 缺点：`rescue` 的设计前提是"不依赖后端"，而聊天必须依赖后端；两种进程模型挤在一个模块里，测试与维护成本高；编号菜单不适合流式对话。
- 结论：不推荐。

### 方案 B：REPL 进程内直调 `SageAgent`

- 优点：无 HTTP、无端口、无 token。
- 缺点：需要自行复刻 app lifespan（DB、调度、MCP、SSE 注册表）、复制 `/chat/stream` 的装配与错误映射；与前端契约必然漂移；失去多进程隔离。
- 结论：不推荐。

### 方案 C（推荐）：headless 后端 + 瘦 REPL 客户端

- `sage` 启动一个 headless uvicorn 子进程（或 attach 到已有实例），REPL 只做 HTTP/NDJSON 客户端。
- 复用 Web 模式已验证的启动逻辑（端口选择、token 生成、`/health` 探活）与全部 `/api/v1` 契约。
- 后端起不来时自动降级到 doctor/rescue。
- 结论：**推荐**。与 Claude Code 的"CLI ↔ 同一后端能力"结构一致。

---

## 6. 详细设计

### 6.1 总体架构

```
┌────────────────────────── 终端 ──────────────────────────┐
│  sage (REPL)  /  sage chat -p  /  sage doctor --fix      │
│  输入编辑 · 流式渲染 · 审批/提问内联 · slash 命令 · 历史  │
└──────────────┬───────────────────────────────────────────┘
               │ HTTP + NDJSON（仅 loopback，Bearer 本地凭据）
┌──────────────▼───────────────────────────────────────────┐
│  Headless Sage Backend（uvicorn 子进程）                 │
│  /api/v1/chat/stream · /sessions · /permissions ·         │
│  /questions · /skills · /jobs · /model-catalog            │
│  LocalAuthMiddleware(SAGE_LOCAL_AUTH_TOKEN)               │
└──────────────┬───────────────────────────────────────────┘
               │ 共享 SQLite / 后台服务（leader lease 保证单调度者）
┌──────────────▼───────────────────────────────────────────┐
│  SageAgent 内核（与 Electron / Web 模式同一套）           │
└──────────────────────────────────────────────────────────┘
```

原则：**REPL 不实现任何业务逻辑**，只负责搬运与渲染；新增能力优先加到 `/api/v1`，桌面/Web/终端三方共享。

### 6.2 启动协商与进程模型

```
sage
 ├─ ① 环境已注入 SAGE_LOCAL_AUTH_TOKEN + BACKEND_URL/PYTHON_BACKEND_PORT
 │      → attach（SKIP_BACKEND / CI / 外部托管场景）
 ├─ ② 否则选端口（复用 backend.cli.web.pick_port，8765 起顺延）
 │      生成进程内 token → spawn `python -m backend.main` 子进程
 │      env: SAGE_LOCAL_AUTH_TOKEN / PYTHON_BACKEND_PORT /
 │           SAGE_USER_DATA_DIR / SAGE_DB_PATH
 │      → 轮询 /health（30s，urllib，Win7 无 curl）
 ├─ ③ 启动失败（import/DB/端口/依赖）
 │      → 打印子进程 stderr 尾部（<userData>/logs/console-backend.log）
 │      → 自动运行 doctor，列出 CRITICAL/WARN
 │      → 有可修复项：提示 `sage doctor --fix`
 │      → 仍不可用：进入 rescue REPL（L3）
 └─ ④ /health 就绪 → 进入 REPL（新建或恢复上一个会话）
```

细节：

- **token 永不落盘、永不打印**；仅通过子进程 env 传递。状态文件 `<userData>/console-server.json` 只写 `{port, pid, startedAt, version}`。
- **退出即回收子进程**（SIGTERM → 超时 SIGKILL，复用 `electron/doctor.ts` 的双保险思路）；`--keep-server` 供调试保留。
- **多实例**：若 Electron 后端已在 8765 运行，控制台实例顺延端口并共享同一 SQLite；调度器由既有 leader lease 保证单实例执行。
- **非 TTY / 管道**：强制 UTF-8（复用 `rescue._configure_encoding` 思路），颜色关闭，输出稳定供脚本解析。

### 6.3 命令面

顶层子命令：

```text
sage                          # 交互 REPL（默认）
sage chat "..." [--json]      # 单发（print mode），支持 --session/--timeout
sage serve [--port N]         # 只启动 headless 后端
sage attach --url ...         # attach 到已有后端（需 SAGE_LOCAL_AUTH_TOKEN）
sage doctor [--fix] [--dry-run] [--json] [--explain]
sage fix                      # 按症状引导的修复向导
sage web [args...]            # 转调 backend.cli.web（L1）
sage rescue [args...]         # 转调 backend.cli.rescue（L3）
sage sessions list|resume <id>|new
sage status                   # 后端健康 / 版本 / 端口 / 当前会话
sage support                  # 支持包（转调 rescue report）
```

会话内 slash 命令：

| 命令 | 作用 | 后端端点 |
|---|---|---|
| `/help` | 帮助 | — |
| `/new [title]` | 新建会话 | `POST /api/v1/sessions` |
| `/sessions` | 最近会话列表 | `GET /api/v1/sessions` |
| `/resume <id>` | 恢复会话 | `GET /api/v1/sessions/{id}/messages` |
| `/model [name]` | 查看/切换会话模型 | `GET/PUT /api/v1/sessions/{id}/model` |
| `/agent <id>` | 切换专家 | `agent_id` 透传 |
| `/doctor [/fix]` | 体检/修复 | doctor + remediation |
| `/compact` | 压缩当前会话上下文 | `POST /api/v1/sessions/{id}/compact` |
| `/skills`、`/skill run <name>` | 技能列表/执行 | `/api/v1/skills`、`/skills/{name}/execute` |
| `/jobs`、`/jobs cancel <id>` | 后台任务 | `/api/v1/jobs`、`/jobs/{id}/cancel` |
| `/web`、`/rescue`、`/support` | 降级通道 | 转调 CLI |
| `/clear`、`/exit` | 清屏 / 退出 | — |

普通文本 = 发消息；`/` 开头 = 命令；`@path` 附件（P1）；Ctrl+C 中断当前流；Ctrl+D 退出。

### 6.4 流式事件渲染与交互

消费 `POST /api/v1/chat/stream`（创建）→ `GET /api/v1/chat/stream/{streamId}`（NDJSON attach）。按 `state` 渲染：

| 事件 state | 终端表现 |
|---|---|
| `thinking` / `acting` | 单行 spinner + 阶段文字 |
| `reasoning_delta` | 暗色输出（可 `/verbose` 关闭） |
| `content_delta` | 增量打印正文 |
| `tool_call` / `tool_result` | `→ tool_name(摘要)` / 截断结果；长结果落临时文件 |
| `permission_request` | 内联 `[y]允许 [n]拒绝 [a]本会话记住` → `POST /api/v1/permissions/{id}/answer` |
| `ask_user_question` | 编号选项 + "其他"自由输入 → `POST /api/v1/questions/{id}/answer` |
| `retry` / `heartbeat` | 重试提示；心跳不渲染（防 watchdog 误判） |
| `step_done` | 分隔线 + 迭代序号 |
| `done` / `failed` | 页脚：耗时 / tokens / `finish_reason`；失败显示结构化错误 |

交互细节：

- **Ctrl+C 语义**：首次 → `POST /api/v1/interrupt {stream_id}`，UI 标记"已中断"；再次 → 退出流但保留 REPL。
- **挂起补拉**：进入 REPL 或重连时，`GET /permissions/pending`、`GET /questions/pending` 补齐未回答请求，避免 agent 永久等待。
- **终端注入防护**：对模型输出做 ANSI/CSI/OSC 控制序列剥离（保留自身着色），抑制 prompt-injection 驱动的终端转义攻击；非 TTY 关闭着色。
- **历史与补全**：`readline`（POSIX）+ `<userData>/console-history`；Windows py38 无 readline 时退化为普通 `input()`，不引入非 stdlib 依赖。

### 6.5 智能修复引擎（核心补齐）

现有 doctor 只有 `fix_hint`。新增 `backend/services/rescue/remediation.py`：**按检查名注册可执行修复**，与检查实现解耦（不改每个 check 文件）。

```python
@dataclass(frozen=True)
class Remediation:
    check_name: str          # 对应 doctor CheckResult.name
    description: str
    run: Callable[..., dict] # 复用 backend.services.rescue.repair / config_wizard
    risk: str                # "low" | "data" | "system"
    requires_confirm: bool
```

首批动作：

| 检查 | 触发条件 | 修复动作 | 确认 |
|---|---|---|---|
| `port_backend` | 8765 被占 | `repair.kill_orphan_backend` | 是 |
| `log_dir_size` | WARN/CRITICAL | `repair.truncate_logs(max_mb)` | 是 |
| `config_integrity` | 坏 JSON | 备份后隔离到 `backups/quarantine/` | 是 |
| `sqlite_writable` | 目录不存在 | `mkdir` | 否 |
| `sqlite_writable` | 不可写 | 打印 `chmod` / 改 `SAGE_USER_DATA_DIR` | 仅提示 |
| `backend_health` | 不通 | 启动 headless 后端 | 否 |
| `llm_config` | 全部缺 key | 进入 `config_wizard` 交互配置 | 交互 |
| `heavy_deps` | 缺包 | 打印精确 `pip install` 命令 | 仅提示 |
| `conda_env` / `py_version_match` | 环境错 | 打印 `conda activate ...` | 仅提示 |
| `frontend_dist` | 产物缺失 | 打印 `npm run build` | 仅提示 |
| 崩溃连续 / 安全模式 | crash streak | 建议 `safe-mode set 0-3` | 是 |
| 管控软件检测 | 命中已知产品 | 转 `rescue security`（逐动作确认） | 是 |

`sage doctor --fix` 流程：

1. 跑全量检查；
2. 列出"可自动修复项"（动作、风险、是否需要确认）；
3. `--dry-run` 只打印计划；默认逐项确认；`--yes` 供脚本；
4. 执行前备份（DB / 配置 / 日志），执行后写 `rescue-actions.jsonl` 审计；
5. **复检受影响检查**，输出 before/after；退出码 0/1/2 与 doctor 一致。

`sage fix` 症状向导：
- "界面打不开/白屏" → `frontend_dist`、`port_backend`、`backend_health`、崩溃记录、安全模式、管控软件；
- "后端起不来" → `conda_env`、`heavy_deps`、`sqlite_writable`、`py_version_match`；
- "连不上模型" → `llm_config`、端点测试、网络策略；
- "被安全软件拦截" → `security detect` + 放行清单。
按症状只跑相关检查，输出"下一步做什么"的有序清单。

`--explain`（P2，可选）：把 doctor 摘要 + 日志尾部发给已配置的 LLM，生成通俗解释与建议；**只读建议，不自动执行**。脱敏（key/token）后截断发送。

### 6.6 功能范围

| 优先级 | 能力 |
|---|---|
| **P0** | REPL 启动协商（attach/spawn/degraded）；流式聊天；新建/列表/恢复会话；模型查看/切换；中断；工具审批与提问内联；`/help /new /sessions /resume /model /doctor /exit`；`sage chat -p --json`；历史记录；终端转义防护 |
| **P1** | `doctor --fix/--dry-run` + remediation 审计；`sage fix` 症状向导；`/skills`、`/jobs`、`/support`、`/web`、`/rescue`；`/compact`；附件 `@path`（复用 `chat_attachment_routes`）；`sage status` |
| **P2** | Markdown 渲染；命令/路径补全；多行编辑；`--explain` LLM 解释；可选 TUI（prompt_toolkit/Textual 仅在已安装时启用）；`--agent` 逐动作审批的智能修复 |

### 6.7 模块与文件

新增：

| 路径 | 职责 |
|---|---|
| `backend/cli/console.py` | 入口、argparse、子命令分发 |
| `backend/cli/console_server.py` | 端口选择、token、spawn/attach、`/health` 探活、回收 |
| `backend/cli/console_client.py` | HTTP/NDJSON 客户端、鉴权头、错误映射 |
| `backend/cli/console_events.py` | 事件 state 常量与渲染（ANSI 清洗、非 TTY） |
| `backend/cli/console_commands.py` | slash 命令实现 |
| `backend/cli/console_repl.py` | 交互循环、历史、提示符 |
| `backend/services/rescue/remediation.py` | 检查名 → 修复动作注册表 |
| `backend/tests/unit/cli/test_console_*.py` | 单测 |
| `backend/tests/integration/test_console_cli.py` | 起真实 uvicorn + fake LLM 的集成测试 |
| `resources/SageCLI.cmd`、`scripts/sage-cli.sh`、`scripts/sage-cli.bat` | 打包/源码启动器 |
| `docs/technical/<NN>-sage-console.md`、`docs/user-manual/<NN>-sage-console.md` | 完成后归档的文档 |

修改：

- `electron-builder.yml`（`extraFiles` 打包 `SageCLI.cmd`）
- `build/installer.nsh`（开始菜单「Sage 命令行模式」）
- `package.json`（可选 `sage:cli` 开发脚本）
- `docs/technical/README.md`

不改：`backend/cli/checks/*`（通过注册表关联，避免检查与修复耦合）。

### 6.8 安全设计

- 仅绑定 `127.0.0.1`；所有 `/api/*` 走 `LocalAuthMiddleware` Bearer 凭据。
- token 不落盘、不进 argv、不打印；子进程 env 传递；状态文件无 token。
- 审批默认"拒绝"；REPL 不提供自动全允许开关；`remember` 语义与前端完全一致（服务端校验）。
- 破坏性修复：确认 + 备份 + `rescue-actions.jsonl` 审计 + 可回滚信息。
- 终端注入：剥离 ESC/CSI/OSC 控制序列；输出长度截断并落盘。
- `--json`/非 TTY 模式不输出颜色与交互提示，避免污染脚本。

### 6.9 测试策略

| 层 | 覆盖 |
|---|---|
| 单测 | 参数解析、命令分发、事件渲染（golden NDJSON fixtures）、spawn/attach 状态机（fake 子进程与健康探测）、remediation 注册表（dry-run/确认/审计/复检） |
| 集成 | 启动真实 uvicorn（测试端口 + `SAGE_LOCAL_AUTH_TOKEN`）+ 既有 `mock_llm_ok` / `FakeLLM`；覆盖：建会话 → 流式消息 → 工具审批（参考 `test_agent_permission_flow.py`）→ 提问回答 → 中断 → 恢复会话 |
| 契约 | REPL 处理的 `AgentState` 集合与 `backend.core.legacy.agent_state.AgentState` 枚举对齐（防止后端新增事件静默丢弃） |
| 兼容 | `ruff`、py38 collect gate；CLI 无第三方依赖；Win7 cp936 控制台输出 |
| 手工 | 打包后 `SageCLI.cmd`；模拟 Electron 被禁（不启动桌面端）走完整链路；`doctor --fix` 注入三类故障（孤儿端口、超大日志、坏配置） |

### 6.10 打包与发布

- 安装包提供 `SageCLI.cmd`（内置 Python + `PYTHONPATH=resources/backend;resources/sage-core`，与 `SageDoctor.cmd` 同构）。
- 开始菜单新增「Sage 命令行模式」；`build/installer.nsh` 创建快捷方式。
- 源码环境提供 `scripts/sage-cli.sh` / `.bat`（要求 `conda activate sage-backend`）。
- 双分支：main 与 release/win7 共用实现；py38 差异见 §9。

---

## 7. 实施步骤（里程碑）

- [x] **M1 基础骨架（P0 前半）**：`console.py` 入口与子命令；`console_server` attach/spawn/探活/回收；token 与端口协商；会话新建/列表/消息；非流式单发；基础 REPL 循环与 `/help /new /sessions /exit`；单测与启动失败降级路径。
- [x] **M2 流式与交互（P0 后半）**：`/chat/stream` + NDJSON 渲染；Ctrl+C 中断；`permission_request` / `ask_user_question` 内联；`retry/heartbeat/step_done/done/failed`；`sage chat -p --json`；历史文件；终端转义清洗。
- [x] **M3 智能修复（P1 核心）**：`remediation.py` 注册表；`doctor --fix/--dry-run`；备份/审计/复检；`sage fix` 症状向导；启动失败自动 doctor → `--fix` → `rescue` 的完整降级链。
- [x] **M4 广度与打包（P1 后半）**：`/skills /jobs /support /web /rescue /compact`；`sage status`；`SageCLI.cmd` + installer 快捷方式；技术/用户手册；win7 cherry-pick 与 py38 验证（cherry-pick 待发布流程执行）。
- [ ] **M5 打磨（P2）**：Markdown 渲染、补全、多行编辑、`--explain`、可选 TUI、`--agent` 逐动作审批（附件 `@path` 亦未接入）。

依赖关系：M1 → M2 → M3/M4 可并行；M5 可延后。

---

## 8. 风险与依赖

| 风险 | 影响 | 缓解 |
|---|---|---|
| `/api/v1` 契约漂移（事件/字段新增） | REPL 静默丢事件 | 契约测试锁定 `AgentState` 集合；未知 state 默认打印一行而不是丢弃 |
| 多后端共享 SQLite | 调度/锁竞争 | 既有 leader lease；优先 attach；文档说明 |
| Win7 无 readline / cp936 控制台 | 交互退化/乱码 | stdlib 回退；复用 rescue 编码策略；真机烟测 |
| 长输出/超大工具结果 | 刷屏、卡顿 | 截断 + 落临时文件；分页提示 |
| 审批/提问挂起导致"假死" | 用户以为卡住 | 进 REPL 补拉 pending；明确提示等待人工 |
| 模型输出含终端控制序列 | 终端注入 | 强制剥离控制字符（保留自身样式） |
| EDR 同时拦截 Python | 兜底不可用 | 边界外：支持包 + 放行清单 + 人工路径 |
| 重复实现前端逻辑 | 维护成本/行为不一致 | 瘦客户端原则；业务能力只进 API |

依赖：现有 doctor/rescue/web 模块、`/api/v1` 聊天与会话契约、permission/question gate、Electron 打包链。

---

## 9. 双分支与兼容

- main（Python 3.10 / pydantic 2.x）与 release/win7（Python 3.8 / pydantic 1.x）共用同一实现，禁止使用 3.9+ 语法（`match`、运行期求值的 PEP 585 泛型等）；`from __future__ import annotations` 保持。
- CLI 只用 stdlib（`argparse`、`urllib`、`json`、`subprocess`、`readline` 可选），不新增 `rich`/`prompt_toolkit` 硬依赖；P2 TUI 仅"已安装则启用"。
- 完成后按双分支流程 cherry-pick，并分别跑 py38 / py310 测试与打包烟测。

---

## 10. 验收标准

1. 在不启动 Electron、不打开浏览器的干净终端里，`sage` 能自动拉起后端、新建会话、流式对话、切换模型、恢复历史会话、中断生成。
2. 工具审批与 AskUserQuestion 能在终端内完成；断线/重进能补拉挂起请求。
3. `sage doctor --fix` 对孤儿端口、超大日志、坏配置三类故障可修复并复检通过，全程有确认/备份/审计；无未确认的破坏性动作。
4. 后端 import 失败时，`sage` 自动展示 doctor 摘要并进入 rescue，退出码语义正确。
5. 事件契约测试通过；py38 collect gate 通过；CLI 无第三方依赖。
6. token 不出现在日志、状态文件、命令行参数中。
7. 安装包内含 `SageCLI.cmd` 与开始菜单入口，Win7 真机可用。

---

## 11. 实施记录（2026-12-12）

- 新增模块：`backend/cli/console{,_server,_client,_events,_repl,_commands,_doctor}.py`、`backend/services/rescue/remediation.py`。
- 打包：`resources/SageCLI.cmd`、`scripts/sage-cli.sh/.bat`、`electron-builder.yml` `extraFiles`、`build/installer.nsh` 开始菜单「Sage 终端模式」。
- 文档：[`../technical/214-sage-console.md`](../technical/214-sage-console.md)、[`../user-manual/67-sage-console.md`](../user-manual/67-sage-console.md)。
- 测试：新增 8 个测试文件（87 用例）全绿；`scripts/lint.sh check` 通过。
- 真实冒烟：隔离 `SAGE_USER_DATA_DIR` 下启动 headless 后端（端口 9097）→ 自动建会话 → REPL 进入 → `/exit` → 子进程回收、状态文件删除（`/health` 不再可达）。
- 未覆盖（M5）：Markdown 渲染、readline 历史/补全、多行编辑、`--explain`、可选 TUI、agentic 修复、附件 `@path`；release/win7 cherry-pick 待发布流程执行。
