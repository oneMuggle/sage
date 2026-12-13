# ruff: noqa: T201, PLR0911
"""REPL 内的 slash 命令分发。

``dispatch_command(app, line)`` 返回 ``True`` 表示退出 REPL。
命令实现全部委托给 :class:`backend.cli.console_repl.ConsoleApp`，本模块只做解析。
"""
from __future__ import annotations

from typing import List

from backend.cli.console_repl import ConsoleApp

HELP_TEXT = """可用命令：
  /help                 显示本帮助
  /new [title]          新建会话
  /sessions             列出最近会话
  /resume <id>          恢复指定会话
  /model [name]         查看或切换会话模型
  /status               后端 / 会话 / 挂起请求状态
  /doctor [fix|dry-run|explain|agent] 环境自检；fix 执行修复，explain 输出解释，agent 交给修复顾问
  /fix agent [症状]     启动带逐动作审批的修复顾问
  /markdown [on|off]    切换 Markdown 渲染
  /compact              压缩当前会话上下文
  /skills [run <name>]  列出技能；run 执行技能
  /jobs [cancel <id>]   列出后台任务；cancel 取消任务
  /support              生成支持包（交 IT/支持）
  /rescue               进入修复工具（rescue REPL）
  /web                  提示网页模式启动方式
  /verbose [on|off]     切换调试事件输出
  /clear                清屏
  /exit                 退出

直接输入文本 = 发送聊天消息；Ctrl+C 中断生成，Ctrl+D 退出。
在消息中用 @路径（含空格时用 @"路径"）可附加文件；行尾反斜杠或三引号块可输入多行。"""

COMMAND_NAMES = (
    "/help",
    "/new",
    "/sessions",
    "/resume",
    "/model",
    "/status",
    "/doctor",
    "/markdown",
    "/compact",
    "/skills",
    "/jobs",
    "/support",
    "/rescue",
    "/web",
    "/verbose",
    "/clear",
    "/exit",
)


def command_names():
    """readline 补全使用的命令名列表。"""
    return COMMAND_NAMES


def _clear_screen(app: ConsoleApp) -> None:
    if app.interactive:
        app.out.write("\x1b[2J\x1b[H")
        app.out.flush()
    else:
        app.say("（非交互模式，忽略 /clear）")


def dispatch_command(app: ConsoleApp, line: str) -> bool:
    """解析并执行 slash 命令；返回 True 时退出 REPL。"""
    parts = line[1:].strip().split()
    if not parts:
        app.say("空命令；输入 /help 查看帮助。")
        return False

    command = parts[0].lower()
    args: List[str] = parts[1:]

    if command in ("exit", "quit", "q"):
        return True

    if command == "help":
        app.say(HELP_TEXT)
        return False

    if command == "new":
        app.new_session(" ".join(args) if args else None)
        return False

    if command == "sessions":
        app.list_sessions()
        return False

    if command == "resume":
        if not args:
            app.say("用法: /resume <session_id>")
            return False
        app.resume_session(args[0])
        return False

    if command == "model":
        app.show_or_set_model(" ".join(args) if args else None)
        return False

    if command == "status":
        app.status()
        return False

    if command == "doctor":
        if "agent" in args:
            rest = [arg for arg in args if arg != "agent"]
            app.agent_repair(" ".join(rest) or None)
            return False
        fix = "fix" in args
        dry_run = "dry-run" in args or "dry_run" in args
        explain = "explain" in args
        app.doctor(fix=fix, dry_run=dry_run, explain=explain)
        return False

    if command == "fix":
        if args and args[0] == "agent":
            app.agent_repair(" ".join(args[1:]) or None)
        else:
            app.say("用法: /fix agent [症状]")
        return False

    if command == "markdown":
        if args and args[0].lower() in ("on", "off"):
            app.renderer.set_markdown(args[0].lower() == "on")
            app.say(f"markdown: {args[0].lower()}")
        else:
            app.say(f"markdown: {'on' if app.renderer.markdown else 'off'}")
        return False

    if command == "compact":
        app.compact()
        return False

    if command == "skills":
        app.skills(args)
        return False

    if command == "jobs":
        app.jobs(args)
        return False

    if command == "support":
        app.support()
        return False

    if command == "rescue":
        app.rescue()
        return False

    if command == "web":
        app.say("网页模式：退出终端后运行 `sage web`（或安装目录的 SageWeb.cmd）。")
        return False

    if command == "verbose":
        if args and args[0].lower() in ("on", "off"):
            app.verbose = args[0].lower() == "on"
            app.renderer.verbose = app.verbose
            app.say(f"verbose: {'on' if app.verbose else 'off'}")
        else:
            app.say(f"verbose: {'on' if app.verbose else 'off'}")
        return False

    if command == "clear":
        _clear_screen(app)
        return False

    app.say(f"未知命令: /{command}（输入 /help 查看帮助）")
    return False
