# 66. 终端模式（Sage Console）

> 桌面端打不开、浏览器也被限制时，在终端里继续使用 Sage。

---

## 66.1 什么时候用

- 双击 Sage 后闪退 / 白屏，或安全软件拦截了 Electron；
- `SageWeb.cmd` 网页模式也无法使用（没有兼容浏览器、无图形界面、SSH 远程）；
- 想快速体检并修复启动问题（孤儿端口、超大日志、损坏配置）。

终端模式下可以：聊天（流式）、恢复历史会话、切换模型、响应工具审批与提问、查看/执行技能、查看/取消后台任务、生成支持包。

## 66.2 启动

### 安装版（Windows）

- 开始菜单 → 「Sage 终端模式」；
- 或双击安装目录下的 `SageCLI.cmd`。

### 源码环境

```bash
# Linux / macOS（需先 conda activate sage-backend）
scripts/sage-cli.sh

# Windows
scripts\sage-cli.bat
```

或直接：

```bash
python -m backend.cli.console
```

首次启动会自动拉起一个本地后端（端口 8765 起顺延），退出时自动关闭。

## 66.3 常用操作

进入后直接输入文字即可聊天。输入 `/` 开头的命令：

| 命令 | 作用 |
|---|---|
| `/help` | 查看全部命令 |
| `/new 标题` | 新建会话 |
| `/sessions` | 列出最近会话 |
| `/resume <id>` | 恢复会话（会显示最近消息） |
| `/model` / `/model 模型名` | 查看 / 切换会话模型 |
| `/status` | 查看后端、会话、挂起请求 |
| `/doctor` | 环境体检 |
| `/doctor fix` | 体检并执行可自动修复项 |
| `/doctor explain` | 体检并输出解释与建议处理顺序 |
| `/doctor agent` | 把体检结果交给修复顾问（需配置模型） |
| `/fix agent [症状]` | 启动带逐动作审批的修复顾问会话 |
| `/markdown` / `/markdown off` | 查看 / 关闭 Markdown 渲染 |
| `/compact` | 压缩当前会话上下文 |
| `/skills` / `/skills run 名称` | 查看 / 执行技能 |
| `/jobs` / `/jobs cancel <id>` | 查看 / 取消后台任务 |
| `/support` | 生成支持包（发给 IT/支持） |
| `/rescue` | 进入修复工具 |
| `/exit` | 退出 |

单发消息（不进入交互）：

```bash
python -m backend.cli.console chat "帮我总结今天的待办"
python -m backend.cli.console chat --json "..."   # 脚本用，输出 NDJSON 事件
```

### 66.3.1 附件、多行与补全

- **附件**：在消息中写 `@文件路径`（路径含空格时写 `@"我的 文件.pdf"`）；发送前会自动上传，回复可见 `📎 已附加`。上传失败会保留原文并提示原因。
- **多行**：一行结尾写 `\` 可继续下一行；或先输入 `"""`，逐行输入，再单独输入 `"""` 结束。
- **补全**：Tab 补全 `/` 命令和 `@` 路径（Windows 无 readline 时不支持，属正常降级）。
- **Markdown**：回复默认渲染标题/列表/代码块等；`/markdown off` 或启动参数 `--no-markdown` 可关闭。

## 66.4 工具审批与提问

- Agent 要执行敏感工具时，终端会显示审批卡片：输入 `y` 允许、`n` 拒绝、`a` 允许并记住（仅本会话）。
- Agent 向你提问时，会列出编号选项：输入编号（可逗号多选），或直接输入自定义回答；直接回车 = 按默认值继续。
- 非交互模式（如 `chat --json`）下审批默认拒绝、提问按默认值继续，不会卡住。

## 66.5 修复启动问题

```bash
python -m backend.cli.console doctor            # 体检
python -m backend.cli.console doctor --dry-run  # 只查看可修复项
python -m backend.cli.console doctor --fix      # 逐项确认后修复
python -m backend.cli.console doctor --explain  # 输出解释与建议处理顺序
python -m backend.cli.console doctor --agent    # 交给修复顾问做智能诊断（需配置模型）
python -m backend.cli.console fix --agent 界面白屏  # 进入修复顾问会话，逐动作审批
python -m backend.cli.console fix               # 按症状引导（白屏/后端起不来/连不上模型/被拦截）
```

可自动修复的事项：孤儿端口进程（Windows）、超大日志、损坏的配置文件、缺失的用户数据目录。其他问题会给出具体命令提示。

修复动作会：
1. 执行前要求确认；
2. 备份相关文件；
3. 写入 `diagnostics/rescue-actions.jsonl` 审计；
4. 修复后自动复检。

## 66.6 功能范围

| 功能 | 终端模式 |
|---|---|
| 聊天 / 流式输出 / 中断 | ✅ |
| 会话列表 / 恢复 / 压缩 | ✅ |
| 模型查看 / 切换 | ✅ |
| 工具审批 / Agent 提问 | ✅ |
| 技能 / 后台任务 | ✅ |
| 文件选择器 / Office 导入 / 窗口管理 / 桌宠 | ❌ 仅桌面端 |

## 66.7 安全与常见问题

- 后端只监听 `127.0.0.1`，本地凭据随机生成，不写入文件、不打印。
- 终端模式和桌面端共用同一份数据；如果桌面端正在运行，终端会使用另一个端口并共享数据库。
- 输入 `/exit` 或 Ctrl+D 退出；退出时会关闭终端自己拉起的后端。桌面端启动的后端不会被关闭。
- 如果连 Python 都无法运行（安全软件拦截），请使用 `SageDoctor.cmd` 生成支持包，或运行 `Sage 修复工具` 的放行清单功能交给 IT。
