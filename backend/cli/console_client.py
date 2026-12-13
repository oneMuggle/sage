# ruff: noqa: T201
"""Sage Console 的 HTTP/NDJSON 客户端。

只依赖 stdlib（urllib），供 ``backend.cli.console`` / ``console_repl`` 使用。
所有请求走 ``Authorization: Bearer <SAGE_LOCAL_AUTH_TOKEN>``；token 不落盘、
不打印。
"""
from __future__ import annotations

import json
import mimetypes
import secrets
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Optional, Union


class ConsoleClientError(RuntimeError):
    """后端不可达 / HTTP 错误 / 响应格式错误。"""

    def __init__(
        self,
        message: str,
        *,
        status: Optional[int] = None,
        detail: Any = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.detail = detail


def _decode_error_body(raw: bytes) -> Any:
    if not raw:
        return None
    try:
        return json.loads(raw.decode("utf-8", errors="replace"))
    except json.JSONDecodeError:
        return raw.decode("utf-8", errors="replace").strip()


def _http_error_message(status: int, raw: bytes) -> str:
    detail = _decode_error_body(raw)
    message = ""
    if isinstance(detail, dict):
        value = detail.get("detail") or detail.get("message")
        if isinstance(value, dict):
            message = str(value.get("message") or value.get("type") or "")
        elif value:
            message = str(value)
    elif detail:
        message = str(detail)
    return f"HTTP {status}: {message}" if message else f"HTTP {status}"


def _quote(value: str) -> str:
    return urllib.parse.quote(str(value), safe="")


def _query(**params: Any) -> str:
    pairs = [(key, value) for key, value in params.items() if value is not None]
    return "?" + urllib.parse.urlencode(pairs) if pairs else ""


def attachment_media_id(payload: Dict[str, Any]) -> str:
    """从附件上传响应中取出 ``media_ref.id``。"""
    ref = payload.get("media_ref") if isinstance(payload, dict) else None
    media_id = ref.get("id") if isinstance(ref, dict) else None
    if not media_id:
        raise ConsoleClientError("附件上传响应缺少 media_ref.id")
    return str(media_id)


class ConsoleClient:
    """本地 Sage 后端的薄客户端。"""

    def __init__(self, base_url: str, token: str, *, timeout: float = 10.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.timeout = timeout

    # ── 传输层（测试可覆写这两个方法）────────────────────────────────────

    def _url(self, path: str) -> str:
        return self.base_url + path

    def _auth_headers(self) -> Dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}

    def _request_json(
        self,
        method: str,
        path: str,
        body: Optional[Dict[str, Any]] = None,
        *,
        timeout: Optional[float] = None,
    ) -> Any:
        headers = self._auth_headers()
        data = None
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(
            self._url(path), data=data, headers=headers, method=method
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout or self.timeout) as response:
                raw = response.read()
        except urllib.error.HTTPError as exc:
            raise ConsoleClientError(
                _http_error_message(exc.code, exc.read()), status=exc.code
            ) from exc
        except urllib.error.URLError as exc:
            raise ConsoleClientError(f"无法连接后端 {self.base_url}：{exc.reason}") from exc
        except OSError as exc:
            raise ConsoleClientError(f"请求后端失败：{exc}") from exc

        if not raw:
            return None
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ConsoleClientError(f"后端响应不是合法 JSON：{exc}") from exc

    def _request_raw(
        self,
        method: str,
        path: str,
        data: bytes,
        content_type: str,
        *,
        timeout: Optional[float] = None,
    ) -> Any:
        headers = self._auth_headers()
        headers["Content-Type"] = content_type
        request = urllib.request.Request(
            self._url(path), data=data, headers=headers, method=method
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout or self.timeout) as response:
                raw = response.read()
        except urllib.error.HTTPError as exc:
            raise ConsoleClientError(
                _http_error_message(exc.code, exc.read()), status=exc.code
            ) from exc
        except urllib.error.URLError as exc:
            raise ConsoleClientError(f"无法连接后端 {self.base_url}：{exc.reason}") from exc
        except OSError as exc:
            raise ConsoleClientError(f"请求后端失败：{exc}") from exc
        if not raw:
            return None
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ConsoleClientError(f"后端响应不是合法 JSON：{exc}") from exc

    def _stream_lines(
        self,
        method: str,
        path: str,
        *,
        timeout: Optional[float] = None,
    ) -> Iterator[str]:
        request = urllib.request.Request(
            self._url(path), headers=self._auth_headers(), method=method
        )
        try:
            response = urllib.request.urlopen(request, timeout=timeout or self.timeout)
        except urllib.error.HTTPError as exc:
            raise ConsoleClientError(
                _http_error_message(exc.code, exc.read()), status=exc.code
            ) from exc
        except urllib.error.URLError as exc:
            raise ConsoleClientError(f"无法连接后端 {self.base_url}：{exc.reason}") from exc

        try:
            for raw in response:
                line = raw.decode("utf-8", errors="replace").strip()
                if line:
                    yield line
        finally:
            response.close()

    # ── 附件上传 ────────────────────────────────────────────────────────

    def upload_attachment(self, path: Union[str, Path]) -> Dict[str, Any]:
        """上传单个附件（multipart 字段 ``file``），返回后端响应。"""
        file_path = Path(path).expanduser()
        try:
            data = file_path.read_bytes()
        except OSError as exc:
            raise ConsoleClientError(f"读取附件失败 {file_path}: {exc}") from exc

        filename = file_path.name.replace('"', "%22")
        content_type = mimetypes.guess_type(file_path.name)[0] or "application/octet-stream"
        boundary = "----SageConsole" + secrets.token_hex(12)
        head = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'
            f"Content-Type: {content_type}\r\n\r\n"
        ).encode()
        tail = f"\r\n--{boundary}--\r\n".encode("ascii")
        body = head + data + tail

        result = self._request_raw(
            "POST",
            "/api/v1/chat/attachments",
            body,
            f"multipart/form-data; boundary={boundary}",
            timeout=max(self.timeout, 120.0),
        )
        if not isinstance(result, dict):
            raise ConsoleClientError("附件上传响应格式错误")
        return result

    # ── 健康 / 会话 ─────────────────────────────────────────────────────

    def health(self) -> Dict[str, Any]:
        return self._request_json("GET", "/health") or {}

    def create_session(self, title: str = "新对话") -> Dict[str, Any]:
        return self._request_json("POST", "/api/v1/sessions", {"title": title}) or {}

    def list_sessions(self, *, limit: int = 20, offset: int = 0) -> List[Dict[str, Any]]:
        return (
            self._request_json(
                "GET", "/api/v1/sessions" + _query(limit=limit, offset=offset)
            )
            or []
        )

    def get_messages(
        self, session_id: str, *, limit: int = 100, offset: int = 0
    ) -> List[Dict[str, Any]]:
        path = f"/api/v1/sessions/{_quote(session_id)}/messages" + _query(
            limit=limit, offset=offset
        )
        return self._request_json("GET", path) or []

    def get_session_model(self, session_id: str) -> Dict[str, Any]:
        return (
            self._request_json("GET", f"/api/v1/sessions/{_quote(session_id)}/model")
            or {}
        )

    def set_session_model(self, session_id: str, model: str) -> Dict[str, Any]:
        return (
            self._request_json(
                "PUT",
                f"/api/v1/sessions/{_quote(session_id)}/model",
                {"model": model},
            )
            or {}
        )

    def compact_session(self, session_id: str) -> Dict[str, Any]:
        return (
            self._request_json(
                "POST", f"/api/v1/sessions/{_quote(session_id)}/compact"
            )
            or {}
        )

    # ── 聊天 ────────────────────────────────────────────────────────────

    def start_chat_stream(
        self,
        session_id: str,
        message: str,
        *,
        agent_id: Optional[str] = None,
        model: Optional[str] = None,
        endpoint_id: Optional[str] = None,
        workspace_path: Optional[str] = None,
        client_message_id: Optional[str] = None,
        images: Optional[List[str]] = None,
        attachment_media_ids: Optional[List[str]] = None,
    ) -> str:
        payload: Dict[str, Any] = {"session_id": session_id, "message": message}
        optional = {
            "agent_id": agent_id,
            "model": model,
            "endpoint_id": endpoint_id,
            "workspace_path": workspace_path,
            "client_message_id": client_message_id,
            "images": images,
            "attachment_media_ids": attachment_media_ids,
        }
        for key, value in optional.items():
            if value is not None:
                payload[key] = value
        result = self._request_json("POST", "/api/v1/chat/stream", payload) or {}
        stream_id = result.get("streamId")
        if not stream_id:
            raise ConsoleClientError("创建聊天流失败：响应缺少 streamId")
        return str(stream_id)

    def stream_events(self, stream_id: str) -> Iterator[Dict[str, Any]]:
        path = f"/api/v1/chat/stream/{_quote(stream_id)}"
        for line in self._stream_lines("GET", path, timeout=600.0):
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(event, dict):
                yield event

    def interrupt(self, stream_id: Optional[str] = None) -> Dict[str, Any]:
        body: Dict[str, Any] = {}
        if stream_id:
            body["stream_id"] = stream_id
        return self._request_json("POST", "/api/v1/interrupt", body) or {}

    def chat_once(self, session_id: str, message: str, **kwargs: Any) -> Dict[str, Any]:
        payload: Dict[str, Any] = {"session_id": session_id, "message": message}
        payload.update({key: value for key, value in kwargs.items() if value is not None})
        return self._request_json("POST", "/api/v1/chat", payload) or {}

    # ── 审批 / 提问 ─────────────────────────────────────────────────────

    def pending_permissions(self) -> List[Dict[str, Any]]:
        return self._request_json("GET", "/api/v1/permissions/pending") or []

    def answer_permission(
        self,
        request_id: str,
        approved: bool,
        *,
        remember: bool = False,
        remember_duration: str = "permanent",
        reason: str = "",
    ) -> Dict[str, Any]:
        body: Dict[str, Any] = {
            "approved": bool(approved),
            "remember": bool(remember),
            "reason": reason,
        }
        if remember:
            body["remember_duration"] = remember_duration
        return (
            self._request_json(
                "POST", f"/api/v1/permissions/{_quote(request_id)}/answer", body
            )
            or {}
        )

    def pending_questions(self) -> List[Dict[str, Any]]:
        return self._request_json("GET", "/api/v1/questions/pending") or []

    def answer_question(
        self,
        request_id: str,
        answers: Iterable[str],
        *,
        custom: Optional[str] = None,
    ) -> Dict[str, Any]:
        return (
            self._request_json(
                "POST",
                f"/api/v1/questions/{_quote(request_id)}/answer",
                {"answers": list(answers), "custom": custom},
            )
            or {}
        )

    # ── 技能 / 任务 ─────────────────────────────────────────────────────

    def list_skills(self, *, session_id: Optional[str] = None) -> List[Dict[str, Any]]:
        path = "/api/v1/skills" + _query(session_id=session_id)
        return self._request_json("GET", path) or []

    def execute_skill(
        self,
        name: str,
        *,
        action: str = "",
        args: Optional[Dict[str, Any]] = None,
        session_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        path = f"/api/v1/skills/{_quote(name)}/execute" + _query(session_id=session_id)
        return (
            self._request_json(
                "POST", path, {"action": action, "args": args or {}}
            )
            or {}
        )

    def list_jobs(self, *, owner: Optional[str] = None) -> List[Dict[str, Any]]:
        path = "/api/v1/jobs" + _query(owner=owner)
        result = self._request_json("GET", path) or {}
        return result.get("jobs", []) if isinstance(result, dict) else []

    def cancel_job(self, job_id: str) -> Dict[str, Any]:
        return (
            self._request_json("POST", f"/api/v1/jobs/{_quote(job_id)}/cancel") or {}
        )
