# ruff: noqa: T201
"""网关 CLI：``python -m backend.auth_gateway <command>``.

命令：serve（启动网关）、add-user、reset-password、disable、enable、
list-users、list-instances、migrate-data（P0 共享数据迁移到用户实例目录）。
"""
from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
from pathlib import Path
from typing import Optional

from backend.auth_gateway.auth import hash_password
from backend.auth_gateway.store import DuplicateUsernameError, GatewayStore
from backend.auth_gateway.supervisor import GatewaySettings, InstanceSupervisor


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m backend.auth_gateway",
        description="Sage 认证网关与每用户实例管理",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    serve = sub.add_parser("serve", help="启动网关（登录/会话/账号管理/实例反代）")
    serve.add_argument(
        "--host", default=os.environ.get("SAGE_GATEWAY_HOST", "127.0.0.1")
    )
    serve.add_argument(
        "--port", type=int, default=int(os.environ.get("SAGE_GATEWAY_PORT", "8443"))
    )

    add = sub.add_parser("add-user", help="创建账号")
    add.add_argument("username")
    add.add_argument(
        "--password",
        help="口令（不安全：会进入 shell 历史与进程表；建议留空改为交互输入）",
    )
    add.add_argument("--display-name")
    add.add_argument("--admin", action="store_true", help="创建为管理员账号")

    reset = sub.add_parser("reset-password", help="重置口令（旧会话失效）")
    reset.add_argument("username")
    reset.add_argument(
        "--password",
        help="新口令（不安全：会进入 shell 历史与进程表；建议留空改为交互输入）",
    )

    for name, help_text in (("disable", "禁用账号"), ("enable", "启用账号")):
        cmd = sub.add_parser(name, help=help_text)
        cmd.add_argument("username")

    sub.add_parser("list-users", help="列出账号")
    sub.add_parser("list-instances", help="列出实例登记")
    restart = sub.add_parser(
        "restart-instance",
        help="清除失败/停用状态，由运行中的网关重新拉起该用户实例",
    )
    restart.add_argument("username")

    migrate = sub.add_parser(
        "migrate-data", help="把 P0 共享数据目录/主库迁移到某用户的实例目录"
    )
    migrate.add_argument("username")
    migrate.add_argument("--source-dir", required=True, help="P0 共享数据目录")
    migrate.add_argument("--source-db", help="P0 主库路径（缺省 <source-dir>/sage.db）")
    return parser


def _prompt_password(provided: Optional[str]) -> str:
    if provided:
        return provided
    first = getpass.getpass("口令: ")
    second = getpass.getpass("再次输入: ")
    if first != second:
        raise SystemExit("两次输入不一致")
    return first


def main(argv=None) -> int:  # noqa: PLR0911 — CLI 子命令分发逐分支早退
    os.umask(0o077)  # gateway.db / audit / 用户数据目录默认 0700·0600
    args = _build_parser().parse_args(argv)
    settings = GatewaySettings.from_env()
    store = GatewayStore(settings.db_path)

    if args.command == "serve":
        import uvicorn

        from backend.auth_gateway.app import create_app

        app = create_app(store=store, settings=settings)
        uvicorn.run(app, host=args.host, port=args.port, log_config=None)
        return 0

    if args.command == "add-user":
        try:
            account = store.create_account(
                args.username,
                hash_password(_prompt_password(args.password)),
                display_name=args.display_name,
                role="admin" if args.admin else "user",
            )
        except (DuplicateUsernameError, ValueError) as exc:
            print(f"错误: {exc}", file=sys.stderr)
            return 1
        print(json.dumps(account, ensure_ascii=False))
        return 0

    if args.command == "reset-password":
        account = store.get_account_row_by_username(args.username)
        if account is None:
            print(f"错误: 账号不存在: {args.username}", file=sys.stderr)
            return 1
        try:
            password_hash = hash_password(_prompt_password(args.password))
        except ValueError as exc:
            print(f"错误: {exc}", file=sys.stderr)
            return 1
        store.set_password_hash(account["id"], password_hash)
        store.delete_sessions_for_account(account["id"])
        print(f"已重置 {args.username} 的口令（旧会话已失效）")
        return 0

    if args.command in ("disable", "enable"):
        account = store.get_account_row_by_username(args.username)
        if account is None:
            print(f"错误: 账号不存在: {args.username}", file=sys.stderr)
            return 1
        disabled = args.command == "disable"
        store.update_account(account["id"], disabled=disabled)
        if disabled:
            store.delete_sessions_for_account(account["id"])
            InstanceSupervisor(store, settings).stop_instance(account["id"])
        action = "禁用" if disabled else "启用"
        print(f"已{action}账号 {args.username}")
        return 0

    if args.command == "list-users":
        for account in store.list_accounts():
            print(json.dumps(account, ensure_ascii=False))
        return 0

    if args.command == "list-instances":
        for row in store.list_instances():
            print(json.dumps(row, ensure_ascii=False))
        return 0

    if args.command == "restart-instance":
        account = store.get_account_row_by_username(args.username)
        if account is None:
            print(f"错误: 账号不存在: {args.username}", file=sys.stderr)
            return 1
        row = store.get_instance(account["id"])
        if row is None:
            print(f"错误: 该用户尚未登记实例: {args.username}", file=sys.stderr)
            return 1
        store.update_instance(account["id"], state="running", pid=None)
        print(
            f"已将 {args.username} 的实例标记为待拉起；运行中的网关将在下次巡检"
            "（≤ 监控间隔）或用户请求时重新启动（优先用 admin restart-instance 端点"
            "以清除内存退避状态；若网关未运行且有残留进程请按文档清理）"
        )
        return 0

    if args.command == "migrate-data":
        from backend.auth_gateway.migrate import migrate_p0_data

        account = store.get_account_row_by_username(args.username)
        if account is None:
            print(f"错误: 账号不存在: {args.username}", file=sys.stderr)
            return 1
        supervisor = InstanceSupervisor(store, settings)
        row = supervisor.register_instance(account["id"])
        if row["state"] in ("running", "starting"):
            print(
                "错误: 该用户实例正在运行/启动中，请先停止后再迁移数据",
                file=sys.stderr,
            )
            return 1
        source_db = Path(args.source_db) if args.source_db else None
        try:
            result = migrate_p0_data(
                Path(args.source_dir), Path(row["data_dir"]), source_db=source_db
            )
        except ValueError as exc:
            print(f"错误: {exc}", file=sys.stderr)
            return 1
        print(json.dumps(result, ensure_ascii=False))
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
