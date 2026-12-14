# ruff: noqa: T201, PLR0911
"""Sage Console 入口：`python -m backend.cli.console`。

单一入口 ``sage``：

- 无子命令 → 交互 REPL（自动 attach / 启动 headless 后端）；
- ``chat`` → 单发消息（支持 ``--json`` NDJSON）；
- ``doctor`` / ``fix`` → 自检与可执行修复；
- ``serve`` / ``attach`` → 后端生命周期；
- ``web`` / ``rescue`` / ``support`` → 降级通道。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from typing import Any, Dict, Optional, Sequence

from backend.cli.console_client import ConsoleClientError
from backend.cli.console_doctor import run_doctor_with_fix
from backend.cli.console_repl import ConsoleApp
from backend.cli.console_server import ServerManager, ServerStartError


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sage",
        description="Sage 终端模式（前端不可用时的兜底 REPL / CLI）",
    )
    parser.add_argument("--port", type=int, default=None, help="后端端口（默认 8765 起顺延）")
    parser.add_argument("--attach-url", default=None, help="attach 到已有后端（需 SAGE_LOCAL_AUTH_TOKEN）")
    parser.add_argument("--session", default=None, help="使用指定会话 ID")
    parser.add_argument("--agent", default=None, help="使用指定专家/agent ID")
    parser.add_argument("--verbose", action="store_true", help="输出未知/调试事件")
    parser.add_argument("--no-markdown", action="store_true", help="关闭 Markdown 渲染")

    sub = parser.add_subparsers(dest="command")

    p_chat = sub.add_parser("chat", help="发送一条消息后退出")
    p_chat.add_argument("message", nargs="+", help="消息内容")
    p_chat.add_argument("--json", action="store_true", help="输出 NDJSON 事件")
    p_chat.add_argument("--session", default=None, help="使用指定会话 ID")
    p_chat.add_argument("--agent", default=None, help="使用指定专家/agent ID")
    p_chat.add_argument("--model", default=None, help="会话模型覆盖")

    p_serve = sub.add_parser("serve", help="只启动 headless 后端")
    p_serve.add_argument("--keep", action="store_true", help="（兼容参数，当前总是前台运行）")

    p_doctor = sub.add_parser("doctor", help="环境自检")
    p_doctor.add_argument("--fix", action="store_true", help="执行已注册的安全修复")
    p_doctor.add_argument("--dry-run", action="store_true", dest="dry_run", help="只打印修复计划")
    p_doctor.add_argument("--json", action="store_true", dest="as_json", help="JSON 输出")
    p_doctor.add_argument("--yes", action="store_true", help="跳过逐项确认（脚本用）")
    p_doctor.add_argument("--explain", action="store_true", help="输出解释与处理建议")
    p_doctor.add_argument("--agent", action="store_true", help="交给修复顾问（需配置模型）")

    p_fix = sub.add_parser("fix", help="按症状引导修复")
    p_fix.add_argument("--yes", action="store_true", help="跳过逐项确认（脚本用）")
    p_fix.add_argument("--agent", action="store_true", help="启动带逐动作审批的修复顾问")
    p_fix.add_argument("symptom", nargs="*", help="症状描述（可选）")

    p_sessions = sub.add_parser("sessions", help="会话列表 / 新建 / 恢复")
    p_sessions.add_argument("action", choices=["list", "new", "resume"], nargs="?", default="list")
    p_sessions.add_argument("session_id", nargs="?", default=None)

    sub.add_parser("status", help="查看后端与会话状态")

    p_support = sub.add_parser("support", help="生成支持包")
    p_support.add_argument("args", nargs=argparse.REMAINDER)

    p_web = sub.add_parser("web", help="以浏览器模式启动（转调 backend.cli.web）")
    p_web.add_argument("args", nargs=argparse.REMAINDER)

    p_rescue = sub.add_parser("rescue", help="修复工具（转调 backend.cli.rescue）")
    p_rescue.add_argument("args", nargs=argparse.REMAINDER)

    return parser


# ── 后端连接 ────────────────────────────────────────────────────────────


def _manager(args: argparse.Namespace) -> ServerManager:
    return ServerManager(environ=os.environ)


def _client_for(
    args: argparse.Namespace,
    *,
    start: bool = True,
    manager: Optional[ServerManager] = None,
):
    manager = manager or _manager(args)
    attach_url = getattr(args, "attach_url", None)
    if attach_url:
        handle = manager.attach(
            base_url=attach_url,
            token=os.environ.get("SAGE_LOCAL_AUTH_TOKEN"),
        )
        if handle is None:
            raise ServerStartError("attach 需要设置 SAGE_LOCAL_AUTH_TOKEN 环境变量")
        return manager, manager.client()
    if start:
        manager.start(port=getattr(args, "port", None))
        return manager, manager.client()
    handle = manager.attach()
    if handle is None:
        raise ServerStartError("未发现运行中的后端")
    return manager, manager.client()


def _start_backend_action(port: Optional[int] = None) -> Dict[str, Any]:
    manager = ServerManager(environ=os.environ)
    try:
        handle = manager.start(port=port)
    except ServerStartError as exc:
        return {"ok": False, "error": str(exc)}
    return {
        "ok": True,
        "port": handle.port,
        "pid": handle.pid,
        "attached": handle.attached,
    }


# ── 子命令 ──────────────────────────────────────────────────────────────


def cmd_repl(args: argparse.Namespace) -> int:
    manager = _manager(args)
    try:
        manager.start(port=args.port)
    except ServerStartError as exc:
        print(f"后端启动失败: {exc}")
        if exc.log_tail:
            print("--- 后端日志尾部 ---")
            print(exc.log_tail)
        print()
        print("自动运行诊断：")
        try:
            run_doctor_with_fix(out=sys.stdout, port=args.port)
        except Exception as doctor_exc:  # noqa: BLE001 — 诊断失败不应掩盖启动失败
            print(f"诊断失败: {doctor_exc}")
        if sys.stdin.isatty():
            print()
            print("可运行 `sage doctor --fix` 修复，或 `sage web` 尝试浏览器模式。")
            print("正在进入修复工具（rescue）…")
            from backend.cli import rescue

            return rescue.main(["shell"])
        return 2

    history_path = None
    try:
        from backend.services.rescue.paths import resolve_user_data_dir

        history_path = resolve_user_data_dir() / "console-history"
    except Exception:  # noqa: BLE001 — 历史文件失败不影响 REPL
        history_path = None

    app = ConsoleApp(
        manager.client(),
        session_id=args.session,
        agent_id=args.agent,
        verbose=args.verbose,
        history_path=history_path,
        markdown=not getattr(args, "no_markdown", False),
    )
    try:
        return app.run()
    finally:
        manager.stop()


def cmd_chat(args: argparse.Namespace) -> int:
    try:
        manager, client = _client_for(args)
    except ServerStartError as exc:
        print(f"错误: {exc}")
        return 2

    app = ConsoleApp(
        client,
        session_id=args.session,
        agent_id=args.agent,
        verbose=args.verbose,
        json_events=args.json,
        interactive=(not args.json and sys.stdin.isatty()),
        markdown=not getattr(args, "no_markdown", False),
    )
    try:
        app.ensure_session()
        if args.model:
            client.set_session_model(app.session_id, args.model)
    except ConsoleClientError as exc:
        print(f"错误: {exc}")
        manager.stop()
        return 2
    try:
        return app.send_message(" ".join(args.message))
    finally:
        manager.stop()


def cmd_serve(args: argparse.Namespace) -> int:
    manager = _manager(args)
    try:
        handle = manager.start(port=args.port)
    except ServerStartError as exc:
        print(f"后端启动失败: {exc}")
        if exc.log_tail:
            print(exc.log_tail)
        return 2

    print(f"后端: {handle.base_url} (pid={handle.pid}, attached={handle.attached})")
    print(f"状态文件: {manager._state_path()}")  # noqa: SLF001 — 仅展示路径
    if handle.attached:
        print("已 attach 到外部后端；不接管其生命周期。")
        return 0
    print("按 Ctrl+C 停止。")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print()
    finally:
        manager.stop()
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    if args.agent:
        try:
            manager, client = _client_for(args)
        except ServerStartError as exc:
            print(f"后端启动失败: {exc}")
            print("回退确定性解释：")
            return run_doctor_with_fix(explain=True, out=sys.stdout)

        app = ConsoleApp(
            client, verbose=args.verbose, interactive=sys.stdin.isatty()
        )
        try:
            code = app.agent_repair()
        finally:
            manager.stop()
        if code != 0:
            print("修复顾问未完成（可能未配置模型端点）；回退确定性解释：")
            run_doctor_with_fix(explain=True, out=sys.stdout)
        return code

    return run_doctor_with_fix(
        fix=args.fix,
        dry_run=args.dry_run,
        yes=args.yes,
        as_json=args.as_json,
        explain=args.explain,
        out=sys.stdout,
        start_backend=lambda: _start_backend_action(args.port),
        port=args.port,
    )


_SYMPTOMS = (
    (
        "1",
        "界面打不开 / 白屏",
        (
            "frontend_dist",
            "port_backend",
            "backend_health",
            "config_integrity",
            "sqlite_writable",
        ),
    ),
    (
        "2",
        "后端起不来",
        (
            "conda_env",
            "py_version_match",
            "heavy_deps",
            "sqlite_writable",
            "port_backend",
            "config_integrity",
        ),
    ),
    ("3", "连不上模型", ("llm_config", "network")),
    ("4", "疑似被安全软件拦截（EDR / 管控）", ()),
)


def _prompt_symptom_title() -> Optional[str]:
    print("选择故障类型：")
    for key, title, _checks in _SYMPTOMS:
        print(f"  [{key}] {title}")
    try:
        choice = input("请选择 [1-4]: ").strip()
    except (EOFError, KeyboardInterrupt, OSError):
        print()
        return None
    selected = next((item for item in _SYMPTOMS if item[0] == choice), None)
    return selected[1] if selected else None


def cmd_fix(args: argparse.Namespace) -> int:
    if args.agent:
        symptom = " ".join(args.symptom).strip() or _prompt_symptom_title()
        if symptom is None:
            return 2
        try:
            manager, client = _client_for(args)
        except ServerStartError as exc:
            print(f"后端启动失败: {exc}")
            print("回退确定性解释：")
            return run_doctor_with_fix(explain=True, out=sys.stdout)

        app = ConsoleApp(
            client, verbose=args.verbose, interactive=sys.stdin.isatty()
        )
        try:
            code = app.agent_repair(symptom=symptom)
            if code == 0 and sys.stdin.isatty():
                return app.run()
            return code
        finally:
            manager.stop()

    print("选择故障类型：")
    for key, title, _checks in _SYMPTOMS:
        print(f"  [{key}] {title}")
    try:
        choice = input("请选择 [1-4]: ").strip()
    except (EOFError, KeyboardInterrupt, OSError):
        print()
        return 2
    selected = next((item for item in _SYMPTOMS if item[0] == choice), None)
    if selected is None:
        print("无效选择。")
        return 2

    _key, title, check_names = selected
    print()
    print(f"症状: {title}")
    if not check_names:
        print("建议运行 `sage rescue`，使用 [6] 处置遗留管控软件 / [5] 生成放行清单。")
        return 0

    from backend.cli import doctor as doctor_mod
    from backend.services.rescue import remediation

    doctor_mod._import_all_checks()
    results = [doctor_mod._run_one(cls) for cls in doctor_mod.ALL_CHECKS]
    filtered = [result for result in results if result.name in check_names]
    print(doctor_mod._format_text(filtered))

    registry = remediation.build_registry(
        port=args.port,
        start_backend=lambda: _start_backend_action(args.port),
    )
    entries = remediation.actionable(filtered, registry)
    if not entries:
        print()
        print("没有可自动修复项；按上面的 fix_hint 手动处理后重试。")
        return doctor_mod._exit_code(filtered)

    print()
    print("可自动修复项：")
    for result, item in entries:
        print(f"  - {result.name}: {item.description}（风险 {item.risk}）")

    if not args.yes:
        try:
            answer = input("执行上述可修复项？[y/N]: ").strip().lower()
        except (EOFError, KeyboardInterrupt, OSError):
            answer = ""
        if answer not in ("y", "yes", "是"):
            print("已取消。")
            return 1

    for entry in entries:
        outcome = remediation.execute(entry, yes=args.yes)
        mark = "✓" if outcome.get("ok") else "✗"
        print(f"  {mark} {outcome.get('check')}: {outcome.get('description', '')}")

    doctor_mod._import_all_checks()
    final_results = [doctor_mod._run_one(cls) for cls in doctor_mod.ALL_CHECKS]
    final_filtered = [
        result for result in final_results if result.name in check_names
    ]
    print()
    print("复检：")
    print(doctor_mod._format_text(final_filtered))
    return doctor_mod._exit_code(final_filtered)


def cmd_sessions(args: argparse.Namespace) -> int:
    try:
        manager, client = _client_for(args)
    except ServerStartError as exc:
        print(f"错误: {exc}")
        return 2
    app = ConsoleApp(client, interactive=False)
    try:
        if args.action == "new":
            app.new_session()
        elif args.action == "resume":
            if not args.session_id:
                print("用法: sage sessions resume <session_id>")
                return 2
            app.resume_session(args.session_id)
        else:
            app.list_sessions()
        return 0
    finally:
        manager.stop()


def cmd_status(args: argparse.Namespace) -> int:
    manager = _manager(args)
    handle = None
    if args.attach_url:
        handle = manager.attach(
            base_url=args.attach_url,
            token=os.environ.get("SAGE_LOCAL_AUTH_TOKEN"),
        )
    if handle is None:
        handle = manager.attach()
    if handle is None:
        print("未发现运行中的后端。直接运行 `sage` 会自动启动一个。")
        state_path = manager._state_path()  # noqa: SLF001 — 仅展示路径
        if state_path.is_file():
            try:
                payload = json.loads(state_path.read_text(encoding="utf-8"))
                print(json.dumps(payload, ensure_ascii=False, indent=2))
            except (OSError, json.JSONDecodeError):
                pass
        return 1

    try:
        health = manager.client().health()
    except Exception as exc:  # noqa: BLE001 — 状态命令展示任意错误
        print(f"后端不可用: {exc}")
        return 1
    print(f"后端: {handle.base_url} (attached={handle.attached})")
    print(json.dumps(health, ensure_ascii=False, indent=2))
    return 0


def cmd_support(args: argparse.Namespace) -> int:
    from backend.cli import rescue

    return rescue.main(["report", *args.args])


def cmd_web(args: argparse.Namespace) -> int:
    from backend.cli import web

    return web.main(args.args)


def cmd_rescue(args: argparse.Namespace) -> int:
    from backend.cli import rescue

    return rescue.main(list(args.args))


# ── 入口 ────────────────────────────────────────────────────────────────


_COMMANDS = {
    "repl": cmd_repl,
    "chat": cmd_chat,
    "serve": cmd_serve,
    "doctor": cmd_doctor,
    "fix": cmd_fix,
    "sessions": cmd_sessions,
    "status": cmd_status,
    "support": cmd_support,
    "web": cmd_web,
    "rescue": cmd_rescue,
}


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    command = args.command or "repl"
    handler = _COMMANDS.get(command)
    if handler is None:
        parser.print_help()
        return 2
    try:
        return handler(args)
    except KeyboardInterrupt:
        print("\n已取消。")
        return 130
    except ServerStartError as exc:
        print(f"错误: {exc}")
        return 2
    except ConsoleClientError as exc:
        print(f"错误: {exc}")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
