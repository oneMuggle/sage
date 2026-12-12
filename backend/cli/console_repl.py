# ruff: noqa: T201, PLR0911
"""Sage Console 的交互式 REPL。

职责：会话管理、流式聊天消费、审批/提问内联应答、slash 命令循环。
业务逻辑全部走 ``ConsoleClient`` 的 HTTP 接口，本模块不直接把玩 Agent。
"""
from __future__ import annotations

import contextlib
import json
import sys
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, TextIO

from backend.cli.console_client import ConsoleClient, ConsoleClientError
from backend.cli.console_events import EventRenderer, RenderAction, format_event_json

_HELP_HINT = "输入 /help 查看命令，Ctrl+D 退出"


def _truncate(text: Any, limit: int = 200) -> str:
    value = "" if text is None else str(text)
    value = value.replace("\n", " ")
    return value if len(value) <= limit else value[: limit - 1] + "…"


class ConsoleApp:
    """交互式终端应用状态与动作。"""

    def __init__(
        self,
        client: ConsoleClient,
        *,
        output: Optional[TextIO] = None,
        input_fn: Optional[Callable[[], str]] = None,
        interactive: Optional[bool] = None,
        session_id: Optional[str] = None,
        agent_id: Optional[str] = None,
        verbose: bool = False,
        json_events: bool = False,
        history_path: Optional[Path] = None,
    ) -> None:
        self.client = client
        self.out: TextIO = output or sys.stdout
        self.input_fn: Callable[[], str] = input_fn or input
        if interactive is None:
            interactive = bool(getattr(sys.stdin, "isatty", lambda: False)())
        self.interactive = interactive
        self.session_id = session_id
        self.agent_id = agent_id
        self.verbose = verbose
        self.json_events = json_events
        self.history_path = history_path
        self.renderer = EventRenderer(self.out, verbose=verbose)
        self._stream_id: Optional[str] = None

    # ── I/O ─────────────────────────────────────────────────────────────

    def say(self, text: str = "") -> None:
        print(text, file=self.out)

    def ask(self, prompt: str, default: str = "") -> str:
        self.out.write(prompt)
        self.out.flush()
        value = self.input_fn()
        value = (value or "").strip()
        return value or default

    def confirm(self, prompt: str) -> bool:
        if not self.interactive:
            return False
        answer = self.ask(f"{prompt} [y/N]: ", default="n").lower()
        return answer in ("y", "yes", "是")

    # ── 会话 ────────────────────────────────────────────────────────────

    def ensure_session(self) -> str:
        if self.session_id:
            return self.session_id
        data = self.client.create_session("终端会话")
        session_id = data.get("id")
        if not session_id:
            raise ConsoleClientError("创建会话失败：响应缺少 id")
        self.session_id = str(session_id)
        return self.session_id

    def new_session(self, title: Optional[str] = None) -> None:
        try:
            data = self.client.create_session(title or "终端会话")
        except ConsoleClientError as exc:
            self.say(f"错误: {exc}")
            return
        session_id = data.get("id")
        if not session_id:
            self.say("错误: 创建会话响应缺少 id")
            return
        self.session_id = str(session_id)
        self.say(f"已新建会话: {self.session_id}")

    def list_sessions(self) -> None:
        try:
            sessions = self.client.list_sessions(limit=20)
        except ConsoleClientError as exc:
            self.say(f"错误: {exc}")
            return
        if not sessions:
            self.say("（暂无会话）")
            return
        for session in sessions:
            self.say(
                f"  {session.get('id')}  {_truncate(session.get('title'), 40)}  "
                f"msgs={session.get('message_count', 0)}  "
                f"updated={session.get('updated_at', '')}"
            )

    def resume_session(self, session_id: str) -> None:
        try:
            messages = self.client.get_messages(session_id, limit=20)
        except ConsoleClientError as exc:
            self.say(f"错误: {exc}")
            return
        self.session_id = session_id
        self.say(f"已恢复会话 {session_id}（最近 {len(messages)} 条消息）")
        for message in messages[-10:]:
            role = message.get("role") or "?"
            self.say(f"  [{role}] {_truncate(message.get('content'))}")

    def show_or_set_model(self, model: Optional[str] = None) -> None:
        try:
            session_id = self.ensure_session()
            if model:
                result = self.client.set_session_model(session_id, model)
                self.say(f"会话模型: {result.get('model')}")
            else:
                result = self.client.get_session_model(session_id)
                self.say(f"会话模型: {result.get('model') or '(跟随全局默认)'}")
        except ConsoleClientError as exc:
            self.say(f"错误: {exc}")

    def status(self) -> None:
        try:
            health = self.client.health()
        except ConsoleClientError as exc:
            self.say(f"错误: {exc}")
            return
        self.say(
            f"后端: {self.client.base_url} status={health.get('status')} "
            f"pid={health.get('pid')} build={health.get('buildId', '')}"
        )
        self.say(f"会话: {self.session_id or '(未创建)'}")
        if self.session_id:
            try:
                model = self.client.get_session_model(self.session_id).get("model")
                self.say(f"模型: {model or '(跟随全局默认)'}")
            except ConsoleClientError:
                pass
        try:
            permissions = len(self.client.pending_permissions())
            questions = len(self.client.pending_questions())
            self.say(f"挂起请求: 审批 {permissions} · 提问 {questions}")
        except ConsoleClientError:
            pass

    def compact(self) -> None:
        try:
            session_id = self.ensure_session()
            result = self.client.compact_session(session_id)
        except ConsoleClientError as exc:
            self.say(f"错误: {exc}")
            return
        self.say(json.dumps(result, ensure_ascii=False, indent=2))

    # ── 技能 / 任务 / 降级通道 ──────────────────────────────────────────

    def skills(self, args: List[str]) -> None:
        try:
            if args and args[0] == "run" and len(args) > 1:
                result = self.client.execute_skill(args[1], session_id=self.session_id)
                self.say(json.dumps(result, ensure_ascii=False, indent=2)[:4000])
                return
            skills = self.client.list_skills(session_id=self.session_id)
        except ConsoleClientError as exc:
            self.say(f"错误: {exc}")
            return
        if not skills:
            self.say("（暂无技能）")
            return
        for skill in skills[:50]:
            mark = "*" if skill.get("enabled", True) else " "
            self.say(f"  [{mark}] {skill.get('name')}  {_truncate(skill.get('description'), 60)}")

    def jobs(self, args: List[str]) -> None:
        try:
            if args and args[0] == "cancel" and len(args) > 1:
                self.say(json.dumps(self.client.cancel_job(args[1]), ensure_ascii=False))
                return
            jobs = self.client.list_jobs()
        except ConsoleClientError as exc:
            self.say(f"错误: {exc}")
            return
        if not jobs:
            self.say("（暂无后台任务）")
            return
        for job in jobs[:30]:
            self.say(
                f"  {job.get('job_id')}  {job.get('status')}  "
                f"owner={job.get('owner', '')}  {_truncate(job.get('description'), 60)}"
            )

    def support(self) -> None:
        from backend.cli import rescue

        rescue.main(["report"])

    def rescue(self) -> None:
        from backend.cli import rescue

        rescue.main(["shell"])

    def doctor(self, *, fix: bool = False, dry_run: bool = False) -> int:
        from backend.cli.console_doctor import run_doctor_with_fix

        return run_doctor_with_fix(
            fix=fix, dry_run=dry_run, out=self.out, confirm=self.confirm
        )

    # ── 聊天流 ──────────────────────────────────────────────────────────

    def send_message(self, text: str) -> int:
        """发送一条消息并消费流；返回 0 成功 / 1 失败或中断 / 2 客户端错误。"""
        try:
            session_id = self.ensure_session()
            stream_id = self.client.start_chat_stream(
                session_id, text, agent_id=self.agent_id
            )
        except ConsoleClientError as exc:
            self.say(f"错误: {exc}")
            return 2

        self._stream_id = stream_id
        interrupted = False
        reattach_budget = 2
        try:
            while True:
                try:
                    for event in self.client.stream_events(stream_id):
                        code = self._consume(event)
                        if code is not None:
                            return code
                    self.say("[流已结束]")
                    return 0
                except KeyboardInterrupt:
                    if interrupted:
                        raise
                    interrupted = True
                    reattach_budget -= 1
                    self.say("\n[正在中断… 再次 Ctrl+C 放弃等待]")
                    try:
                        self.client.interrupt(stream_id)
                    except ConsoleClientError as exc:
                        self.say(f"中断请求失败: {exc}")
                    if reattach_budget < 0:
                        return 1
                    continue
                except ConsoleClientError as exc:
                    if exc.status == 404:
                        self.say("[流已结束]")
                        return 0
                    self.say(f"错误: {exc}")
                    return 2
        except KeyboardInterrupt:
            self.say("\n[放弃等待本轮输出]")
            with contextlib.suppress(ConsoleClientError):
                self.client.interrupt(stream_id)
            return 1
        finally:
            self._stream_id = None

    def _consume(self, event: Dict[str, Any]) -> Optional[int]:
        state = event.get("state") or event.get("type") or ""
        if self.json_events:
            self.say(format_event_json(event))
            if state == "permission_request":
                payload = event.get("permission_request") or {}
                self._answer_denied(payload, reason="console: 非交互模式自动拒绝")
            elif state == "ask_user_question":
                payload = event.get("user_question") or {}
                self._answer_empty(payload)
        else:
            action = self.renderer.render(event)
            if action is not None:
                self.handle_action(action)
        if state == "done":
            return 0
        if state == "failed":
            return 1
        return None

    def handle_action(self, action: RenderAction) -> None:
        if action.kind == "permission":
            self.handle_permission(action.payload)
        elif action.kind == "question":
            self.handle_question(action.payload)

    # ── 审批 ────────────────────────────────────────────────────────────

    def _answer_denied(self, payload: Dict[str, Any], reason: str = "") -> None:
        request_id = payload.get("request_id")
        if not request_id:
            return
        try:
            self.client.answer_permission(request_id, False, reason=reason)
        except ConsoleClientError as exc:
            self.say(f"审批应答失败: {exc}")

    def handle_permission(self, payload: Dict[str, Any]) -> None:
        request_id = payload.get("request_id")
        if not request_id:
            return
        tool_name = payload.get("tool_name") or "tool"
        risk = payload.get("risk") or "unknown"
        self.say("")
        self.say(f"[工具审批] {tool_name}（风险: {risk}）")
        message = payload.get("message")
        if message:
            self.say(f"  {_truncate(message, 500)}")
        summary = payload.get("args_summary")
        if summary:
            self.say(f"  参数: {_truncate(summary, 800)}")
        diff_preview = payload.get("diff_preview")
        if diff_preview:
            self.say("  变更预览:")
            self.say(_truncate(diff_preview, 2000))

        if not self.interactive:
            self._answer_denied(payload, reason="console: 非交互模式自动拒绝")
            self.say("  → 非交互模式，已拒绝")
            return

        try:
            choice = self.ask(
                "允许执行？[y]允许 [n]拒绝 [a]允许并记住（本会话）: ", default="n"
            ).lower()
        except (EOFError, KeyboardInterrupt):
            self._answer_denied(payload, reason="console: 终端中断")
            return
        approved = choice in ("y", "yes", "是", "a", "always")
        remember = choice in ("a", "always")
        try:
            result = self.client.answer_permission(
                request_id,
                approved,
                remember=remember,
                remember_duration="session" if remember else "permanent",
                reason="" if approved else "用户在终端拒绝",
            )
        except ConsoleClientError as exc:
            self.say(f"审批应答失败: {exc}")
            return
        if not result.get("ok"):
            self.say(f"  ⚠ 应答未生效: {result.get('error')}")

    # ── 提问 ────────────────────────────────────────────────────────────

    def _answer_empty(self, payload: Dict[str, Any]) -> None:
        request_id = payload.get("request_id")
        if not request_id:
            return
        try:
            self.client.answer_question(request_id, [])
        except ConsoleClientError as exc:
            self.say(f"提问应答失败: {exc}")

    def handle_question(self, payload: Dict[str, Any]) -> None:
        request_id = payload.get("request_id")
        if not request_id:
            return
        question = payload.get("question") or ""
        self.say("")
        self.say(f"[提问] {_truncate(question, 800)}")
        options = payload.get("options") or []
        for index, option in enumerate(options, start=1):
            if not isinstance(option, dict):
                continue
            label = option.get("label") or ""
            description = option.get("description")
            suffix = f" — {_truncate(description, 120)}" if description else ""
            self.say(f"  [{index}] {label}{suffix}")

        if not self.interactive:
            self._answer_empty(payload)
            self.say("  → 非交互模式，按默认值继续")
            return

        try:
            raw = self.ask("选择编号（逗号分隔），或直接输入自定义回答: ")
        except (EOFError, KeyboardInterrupt):
            self._answer_empty(payload)
            return

        answers: List[str] = []
        custom: Optional[str] = None
        parts = [part.strip() for part in raw.split(",") if part.strip()]
        if parts and all(part.isdigit() for part in parts):
            indices = [int(part) for part in parts]
            answers = [
                str(options[index - 1].get("label") or "")
                for index in indices
                if 1 <= index <= len(options) and isinstance(options[index - 1], dict)
            ]
            if not payload.get("multi_select"):
                answers = answers[:1]
        elif raw:
            custom = raw

        try:
            result = self.client.answer_question(request_id, answers, custom=custom)
        except ConsoleClientError as exc:
            self.say(f"提问应答失败: {exc}")
            return
        if not result.get("ok"):
            self.say(f"  ⚠ 应答未生效: {result.get('error')}")

    def drain_pending(self) -> None:
        """补拉断线/重进时挂起的审批与提问。"""
        try:
            for request in self.client.pending_permissions():
                self.handle_permission(request)
            for question in self.client.pending_questions():
                self.handle_question(question)
        except ConsoleClientError:
            pass

    # ── 历史（POSIX readline；Win7 py38 无此模块时静默跳过）──────────────

    def _setup_history(self) -> None:
        if not self.interactive or not self.history_path:
            return
        try:
            import readline
        except ImportError:
            return
        with contextlib.suppress(OSError):
            readline.read_history_file(str(self.history_path))
        with contextlib.suppress(Exception):
            readline.set_history_length(1000)

    def _save_history(self) -> None:
        if not self.interactive or not self.history_path:
            return
        try:
            import readline
        except ImportError:
            return
        with contextlib.suppress(OSError):
            self.history_path.parent.mkdir(parents=True, exist_ok=True)
            readline.write_history_file(str(self.history_path))

    # ── 主循环 ──────────────────────────────────────────────────────────

    def run(self) -> int:
        self.say("Sage Console — 终端模式")
        self.say(f"后端: {self.client.base_url}")
        self.say(_HELP_HINT)
        try:
            session_id = self.ensure_session()
        except ConsoleClientError as exc:
            self.say(f"错误: {exc}")
            return 2
        self.say(f"会话: {session_id}")
        self.drain_pending()
        self._setup_history()

        try:
            while True:
                try:
                    line = self.ask("sage> ")
                except (EOFError, KeyboardInterrupt):
                    self.say("\n再见。")
                    return 0
                if not line.strip():
                    continue
                if line.startswith("/"):
                    from backend.cli.console_commands import dispatch_command

                    if dispatch_command(self, line):
                        return 0
                    continue
                self.send_message(line)
                self.drain_pending()
        finally:
            self._save_history()
