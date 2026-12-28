"""
文件工具 - 文件系统操作

M1 工具安全加固（移植 claw-code file_ops.rs 的边界/限额设计）:

- 读写非对称: WRITE 操作强制 workspace 边界（resolve 后前缀比对，同时拦
  ``../`` 穿越与符号链接逃逸）；READ 操作**不做**边界检查——与 claw-code
  的 read-vs-write asymmetry 一致，工作区外只读保持可用。
- 硬限额: 读 > 5 MiB / 写 > 10 MiB 直接报错（命名常量，不再静默截断到内存）。
- 二进制检测: 读取前嗅探首 8 KiB 的 NUL 字节，二进制文件报错而非返回乱码；
  但带 UTF-16 / UTF-8 BOM 的文件（如 Windows .reg 导出，Win7 用户常见）
  天然含 NUL 字节，先识别 BOM 按文本放行并按对应编码解码。

2026-09-17 allowed_paths 扩展:

- READ 操作在 ``enforce_workspace`` 模式下，除了检查 workspace 内，还检查
  当前项目的 ``allowed_paths``（路径规则列表）。
- 路径规则语法类 .gitignore（``~/Documents/**``、``/tmp/*`` 等）。
- 匹配失败默认拒绝（fail-closed）。
"""

import logging
import os
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from backend.data import artifact_repo, workspace_events
from backend.domain.risk import RiskClass
from backend.domain.tool_policy import ToolPolicy
from backend.office.allowed_paths import get_session_allowed_paths, is_allowed
from backend.tools.context import current_tool_context
from backend.tools.path_resolver import is_within_roots, resolve_tool_path

from .base import BaseTool, ToolResult, ToolSchema
from .file_guard import (
    atomic_write,
    check_expected_version,
    check_sensitive_path,
    compute_file_version,
    file_write_lock,
)
from .result_hints import read_page_hints

logger = logging.getLogger(__name__)

# M1: 硬限额（claw-code file_ops.rs MAX_WRITE_SIZE 对应物）
MAX_READ_SIZE_BYTES = 5 * 1024 * 1024  # 5 MiB —— 超过报错，建议 offset/limit 分页
MAX_WRITE_SIZE_BYTES = 10 * 1024 * 1024  # 10 MiB —— 超过报错
BINARY_SNIFF_BYTES = 8 * 1024  # 8 KiB —— 二进制嗅探窗口

# P1-12: read_file 重复读取去重。同一 run 内对同 path/offset/limit 且文件
# 未变（mtime_ns + size + ino）的重复读取返回短 stub，避免重复占用上下文。
# 压缩后原文可能已被摘要丢弃，agent 会在压缩生效后调用 reset_read_dedup()。
READ_DEDUP_ENV = "SAGE_READ_DEDUP"
_READ_DEDUP_MAX_ENTRIES = 200
_READ_DEDUP_STUB = (
    "[重复读取已跳过] {path}（offset={offset}, limit={limit}）自上次读取后未修改；"
    "请直接引用上一次 read_file 的结果。"
)


def _read_dedup_enabled() -> bool:
    raw = os.environ.get(READ_DEDUP_ENV, "1").strip().lower()
    return raw not in ("0", "false", "off", "no")


def _same_file_stat(
    cached: Tuple[int, int, int, int, str], stat: os.stat_result
) -> bool:
    """P1-12: 缓存项与当前 stat 是否指向同一份未变内容。"""
    mtime_ns, size, ino, _total_lines, _version = cached
    if mtime_ns != stat.st_mtime_ns or size != stat.st_size:
        return False
    # st_ino 在部分文件系统 / Windows 兼容层可能为 0，此时跳过 inode 比对。
    if ino and stat.st_ino and ino != stat.st_ino:
        return False
    return True

# 写入目标扩展名黑名单（PR-4 of office CRUD completion）
# 写入路径无法做 NUL 嗅探（要写的内容已是 unicode 字符串），
# 所以只能按扩展名预检——避免 LLM 把 UTF-8 文本流写到二进制文件位置
# 产生半截字节序列损坏文件。LLM 应改用 office_create 等专用二进制工具。
_BINARY_WRITE_BLACKLIST = frozenset({
    # 图片
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".ico",
    # 文档/Office/PDF
    ".pdf", ".docx", ".xlsx", ".pptx", ".doc", ".xls", ".ppt",
    # 归档
    ".zip", ".tar", ".gz", ".tgz", ".bz2", ".7z", ".rar", ".xz",
    # 音视频
    ".mp3", ".mp4", ".mov", ".avi", ".mkv", ".flac", ".wav", ".ogg",
    # 可执行 / 编译产物
    ".exe", ".dll", ".so", ".dylib", ".class", ".jar", ".pyc", ".pyo",
    ".wasm", ".o", ".obj",
})

#: (BOM 字节序列, Python 编码名) —— NUL 嗅探之前先匹配 BOM。
#: UTF-16 文本（.reg / .ps1 / .csv 导出）每个 ASCII 字符后都跟 NUL 字节，
#: 不做 BOM 识别会被 NUL 启发式误判为二进制。"utf-16" 解码按 BOM 选字节序
#: 并吃掉 BOM；"utf-8-sig" 吃掉 UTF-8 BOM。
_BOM_ENCODINGS: Tuple[Tuple[bytes, str], ...] = (
    (b"\xef\xbb\xbf", "utf-8-sig"),  # 3 字节 UTF-8 BOM（先于 2 字节项匹配）
    (b"\xff\xfe", "utf-16"),  # UTF-16 LE BOM
    (b"\xfe\xff", "utf-16"),  # UTF-16 BE BOM
)

#: 压缩包扩展名（list_dir 摘要展示用，feat/archive-preview）
_ARCHIVE_EXTS = frozenset({".zip", ".jar", ".tar", ".gz", ".tgz", ".bz2", ".xz"})


def _get_archive_summary(path: Path) -> Optional[dict]:
    """获取压缩包摘要（条目数 + 解压大小）。失败返回 None（不阻断目录列表）。"""
    try:
        from backend.data import archive_reader
        info = archive_reader.read_archive_listing(path)
        return {
            "format": info.format,
            "entry_count": info.entry_count,
            "total_uncompressed": info.total_uncompressed,
        }
    except Exception:  # noqa: BLE001 — 摘要失败不应阻断 list_dir
        return None


def detect_bom_encoding(file_path: Path) -> Optional[str]:
    """嗅探文件头 BOM；命中返回对应 Python 编码名，否则 ``None``。"""
    try:
        with open(file_path, "rb") as f:
            head = f.read(4)
    except OSError:
        return None
    for bom, encoding in _BOM_ENCODINGS:
        if head.startswith(bom):
            return encoding
    return None


def _path_within_workspace(target: str, workspace_root: str) -> bool:
    """WRITE 边界判定: realpath(target) 必须等于或位于 realpath(root) 之下。

    用 ``os.path.realpath`` 而非字符串前缀:

    - 先解析符号链接 → 工作区内指向外部的 symlink 写入会被拦下（claw-code
      file_ops.rs ``is_symlink_escape`` 的等价语义）;
    - ``startswith(root + os.sep)`` 避免 ``/foo/bar2`` 误匹配 ``/foo/bar``;
    - 允许等于 root 本身（极端情况: 直接操作根目录节点）。
    """
    resolved_target = os.path.realpath(str(Path(target).expanduser()))
    resolved_root = os.path.realpath(str(Path(workspace_root).expanduser()))
    return resolved_target == resolved_root or resolved_target.startswith(
        resolved_root + os.sep
    )


def _contains_binary_marker(file_path: Path) -> bool:
    """嗅探文件首 8 KiB 是否含 NUL 字节（二进制文件启发式）。

    BOM 短路: 带 UTF-16 / UTF-8 BOM 的文件按文本放行——UTF-16 编码的
    文本天然含大量 NUL 字节（如 Windows .reg 导出），NUL 启发式对它们
    必然误报。无 BOM 的真二进制（PE / 图片等）仍被 NUL 检查拦下。
    """
    try:
        with open(file_path, "rb") as f:
            head = f.read(BINARY_SNIFF_BYTES)
    except OSError:
        return False
    for bom, _encoding in _BOM_ENCODINGS:
        if head.startswith(bom):
            return False
    return b"\x00" in head


def detect_artifact_kind(path: str) -> str:  # noqa: PLR0911
    """根据文件扩展名检测产物类型。"""
    ext = Path(path).suffix.lower()
    if ext in (".md", ".markdown"):
        return "markdown"
    if ext in (".py", ".js", ".ts", ".tsx", ".jsx", ".json", ".css", ".sh"):
        return "code"
    if ext in (".html", ".htm"):
        return "html"
    if ext in (".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp"):
        return "image"
    if ext in (".pdf", ".docx", ".xlsx", ".pptx"):
        # F11 (round4 批次 D): PDF data_url 内嵌预览;
        # C-2 (round5 批次 C): office 三件套后端转换 HTML 内嵌预览
        return ext.lstrip(".")
    if ext in (".csv", ".tsv"):
        return "csv"
    return "text"


def _record_artifact_safely(
    resolved_path: str,
    size: int,
    workspace_path: Optional[str] = None,
    format_spec: Optional[str] = None,
    *,
    session_id: Optional[str] = None,
    tool_call_id: Optional[str] = None,
    conn: Any = None,
) -> None:
    """写入成功后记录产物;失败仅记 warning,不影响写入结果。"""
    try:
        ctx = current_tool_context()
        sid = session_id or (ctx.session_id if ctx is not None else None)
        if not sid:
            logger.warning("_record_artifact_safely: session_id 缺失,跳过记录 path=%s", resolved_path)
            return
        p = Path(resolved_path)
        artifact_repo.record_artifact(
            session_id=sid,
            path=str(p),
            name=p.name,
            kind=detect_artifact_kind(resolved_path),
            size=size,
            tool_call_id=tool_call_id,
            workspace_path=workspace_path,
            format_spec=format_spec,
            conn=conn,
        )
    except Exception:  # noqa: BLE001 — 记录产物失败绝不阻断写入
        logger.warning("_record_artifact_safely: 记录产物失败 path=%s", resolved_path, exc_info=True)


def _notify_workspace_changed_safely(path: str, change_kind: str) -> None:
    """写盘成功后广播 workspace_changed（右侧变更面板事件驱动刷新）;失败静默。

    edit_tool / patch_tool 复用本函数,保证三个写文件工具的降级口径一致。
    """
    try:
        ctx = current_tool_context()
        if ctx is None or not ctx.session_id:
            return
        workspace_events.notify_workspace_changed(ctx.session_id, path, change_kind)
    except Exception:  # noqa: BLE001 — 事件广播失败绝不阻断写入
        logger.debug("%s: workspace_changed 广播失败", change_kind, exc_info=True)


def _pre_read_checks(file_path: Path, original_bytes: int) -> Optional[ToolResult]:
    """M1 读取前置检查: 硬限额 + 二进制嗅探。

    返回 ``ToolResult(success=False)`` 表示拒绝（调用方直接返回）；
    返回 ``None`` 表示放行。拆成独立函数以保持 ``execute()`` 扁平。
    """
    if original_bytes > MAX_READ_SIZE_BYTES:
        return ToolResult(
            success=False,
            error=(
                f"file_too_large: 文件大小 {original_bytes} 字节超过读取上限 "
                f"{MAX_READ_SIZE_BYTES} 字节 (5 MiB)，请使用 offset/limit 参数分页读取"
            ),
        )
    if _contains_binary_marker(file_path):
        return ToolResult(
            success=False,
            error="binary_file: 检测到二进制文件，不支持读取文本内容",
        )
    return None


def _check_read_access(
    path: str,
    workspace_root: Optional[str],
    enforce_workspace: bool,
    extra_roots: Tuple[str, ...] = (),
) -> Optional[ToolResult]:
    """检查 READ 路径权限（workspace + writable_roots + allowed_paths）。

    2026-09-17 allowed_paths 扩展: 路径不在 workspace 内时，检查当前 session
    绑定项目的 allowed_paths 规则。匹配任一规则 → 放行；否则拒绝。
    M5 (2026-12-26): 额外读根 ``extra_roots``（如子代理的可写 scratch）与
    workspace_root 同等放行；包含判断统一走 ``is_within_roots``（严格
    relative_to，消解符号链接）。
    """
    if not enforce_workspace:
        return None

    # 情况 1: 路径在 workspace（或额外读根）内 → 放行
    if workspace_root and is_within_roots(path, (workspace_root, *extra_roots)):
        return None

    # 情况 2: 检查 allowed_paths
    ctx = current_tool_context()
    session_id = ctx.session_id if ctx else None
    allowed_paths = get_session_allowed_paths(session_id)

    if allowed_paths and is_allowed(path, allowed_paths):
        logger.debug(
            "read access granted via allowed_paths: %s (session=%s)",
            path, session_id,
        )
        return None

    # 拒绝（空 allowed_paths 时给可行动提示）
    if workspace_root:
        hint = "" if allowed_paths else "（该工作区未登记为 project，allowed_paths 为空）"
        return ToolResult(success=False, error=f"path_outside_workspace: resolved path is not under {workspace_root} and not in project allowed_paths{hint}")
    return None


class ReadFileTool(BaseTool):
    """读取文件工具"""

    def __init__(self, policy: Optional[ToolPolicy] = None, *, enforce_workspace: bool = False) -> None:
        super().__init__(policy=policy)
        self._enforce_read_workspace = enforce_workspace
        # P1-12: (resolved_path, offset, limit) → (mtime_ns, size, ino,
        # total_lines, version)。dict 插入序淘汰（命中不刷序；淘汰最多导致
        # 一次全量重读，fail-open）。
        self._read_dedup: Dict[Tuple[str, int, int], Tuple[int, int, int, int, str]] = {}

    def reset_read_dedup(self) -> None:
        """P1-12: 清空重复读取去重状态（新 run / 上下文压缩后调用）。"""
        self._read_dedup.clear()

    def _record_read_dedup(
        self,
        key: Tuple[str, int, int],
        stat: os.stat_result,
        total_lines: int,
        version: str,
    ) -> None:
        """登记一次成功读取；超上限时按插入序淘汰最旧项。"""
        self._read_dedup.pop(key, None)
        self._read_dedup[key] = (
            stat.st_mtime_ns,
            stat.st_size,
            stat.st_ino,
            total_lines,
            version,
        )
        while len(self._read_dedup) > _READ_DEDUP_MAX_ENTRIES:
            self._read_dedup.pop(next(iter(self._read_dedup)))

    def _build_schema(self) -> ToolSchema:
        return ToolSchema(
            name="read_file",
            description=(
                "读取文件内容。支持文本文件和代码文件。返回 version（sha256），"
                "修改该文件时可将其作为 expected_version 传给 write_file / "
                "edit_file / apply_patch，防止覆盖他人的并发改动。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "文件路径"},
                    "offset": {"type": "integer", "description": "起始行号 (默认 1)"},
                    "limit": {"type": "integer", "description": "读取行数 (默认 500)"},
                },
                "required": ["path"],
            },
        )

    def _is_safe_path(self, path: str, allowed_base: str) -> bool:  # noqa: F811 — 保留为外部 API
        """历史 API：保留给外部调用方；M1 起 READ 不再强制 workspace 边界。"""
        from .base import _is_safe_path as _base_is_safe_path

        return _base_is_safe_path(path, allowed_base)

    def execute(  # noqa: PLR0911 — legacy read path keeps explicit early-return guards
        self, path: str, offset: int = 1, limit: int = 500, **kwargs
    ) -> ToolResult:
        """
        读取文件

        Args:
            path: 文件路径。压缩包内条目用 ``archive.zip::internal/path`` 语法。
            offset: 起始行号
            limit: 读取行数

        M1: READ 不做 workspace 边界检查（读写非对称，claw-code 设计）;
            超过 ``MAX_READ_SIZE_BYTES`` 直接报错并建议 offset/limit;
            首 8 KiB 含 NUL → 二进制文件报错（带 UTF-16/UTF-8 BOM 的
            文本文件例外，按 BOM 编码解码）。
        M2: ``policy.max_read_bytes`` 字节上限（≤ 5 MiB 的文件）——超限时
            **流式**读取（先于行切片）并标记 ``truncated=True``。
        2026-09-17: ``enforce_workspace`` 模式下，路径不在 workspace 内时
            检查当前项目的 ``allowed_paths`` 规则。
        2026-11-15: 压缩包内条目读取（feat/archive-preview）。
        """
        # P5 文件引用：权限检查前先把项目内虚拟路径翻译成真实目标
        path, via_reference = self._translate_virtual_path(path)

        # 压缩包内条目语法: archive.zip::internal/path (feat/archive-preview)
        if "::" in path:
            return self._read_archive_entry(path, offset, limit)

        # M5: 相对路径按声明的 workspace_root 解析（不再用进程 CWD）；
        # allowed_paths 扩展：使用统一的读取权限检查。
        if not via_reference:
            path = resolve_tool_path(path, self._policy.workspace_root)
        blocked = (
            None
            if via_reference
            else _check_read_access(
                path, self._policy.workspace_root, self._enforce_read_workspace, self._policy.writable_roots
            )
        )
        if blocked is not None:
            return blocked

        # LocalBridge P0: 凭据路径守卫（.env / 私钥 / 证书等）
        blocked = check_sensitive_path(path, "读取")
        if blocked is not None:
            return blocked

        if self._policy.workspace_root:
            logger.debug(
                "read_file: workspace_root 已设置; enforced=%s: %s",
                self._enforce_read_workspace,
                path,
            )
        try:
            file_path = Path(path).expanduser()

            if not file_path.exists():
                return ToolResult(
                    success=False,
                    error=f"文件不存在: {path}",
                    error_info={"code": "not_found", "retryable": False},
                )

            if not file_path.is_file():
                return ToolResult(success=False, error=f"不是文件: {path}")

            # 检查权限
            if not os.access(file_path, os.R_OK):
                return ToolResult(success=False, error="无读取权限")

            file_stat = file_path.stat()
            original_bytes = file_stat.st_size
            # 注意：stat 先于读取采集。若文件在 stat→读取 窗口内变化，缓存
            # 的是旧 stat + 新内容 → 下次 stat 变化必然 miss（只会漏去重，
            # 不会误去重）。

            # M1: 硬限额 + 二进制嗅探（拒绝时返回错误 ToolResult）
            blocked = _pre_read_checks(file_path, original_bytes)
            if blocked is not None:
                return blocked

            max_bytes = self._policy.max_read_bytes
            truncated = original_bytes > max_bytes

            # P1-12: 重复读取未变化文件 → 短 stub（仅普通、未截断、非引用路径）。
            dedup_key = (str(file_path.resolve()), int(offset), int(limit))
            if not truncated and not via_reference and _read_dedup_enabled():
                cached = self._read_dedup.get(dedup_key)
                if cached is not None and _same_file_stat(cached, file_stat):
                    return ToolResult(
                        success=True,
                        content={
                            "total_lines": cached[3],
                            "content": _READ_DEDUP_STUB.format(
                                path=dedup_key[0],
                                offset=offset,
                                limit=limit,
                            ),
                            "path": dedup_key[0],
                            "truncated": False,
                            "original_bytes": original_bytes,
                            "max_read_bytes": None,
                            "version": cached[4],
                            "deduped": True,
                        },
                        display={
                            "kind": "read",
                            "summary": f"{cached[3]} 行",
                            "details": {
                                "total_lines": cached[3],
                                "truncated": False,
                            },
                        },
                    )

            # BOM 识别: UTF-16/UTF-8 BOM 按对应编码解码（吃掉 BOM）；无 BOM 维持 utf-8。
            encoding = detect_bom_encoding(file_path) or "utf-8"

            if truncated:
                # 流式读取：仅读 max_bytes 字节到内存
                with open(file_path, "rb") as f:
                    raw_bytes = f.read(max_bytes)
                content = raw_bytes.decode(encoding, errors="replace")
            else:
                content = file_path.read_text(encoding=encoding, errors="replace")

            lines = content.split("\n")

            # 处理分页
            start = max(0, offset - 1)
            end = min(len(lines), start + limit)
            selected_content = "\n".join(lines[start:end])
            _hint_total = len(lines) - (1 if lines and lines[-1] == "" else 0)  # M1: 剔除尾随幻影行
            _read_changed = not truncated and not via_reference and _read_dedup_enabled() and self._read_dedup.get(dedup_key) is not None  # 仅同 key · dedup 开启 · 未截断
            next_offset, page_hint = read_page_hints(start, end, _hint_total, truncated, max_bytes, changed=_read_changed)
            version = compute_file_version(str(file_path))
            if not truncated and not via_reference and _read_dedup_enabled():
                self._record_read_dedup(dedup_key, file_stat, len(lines), version)

            return ToolResult(
                success=True,
                content={
                    "total_lines": len(lines),
                    "content": selected_content,
                    "path": str(file_path.resolve()),
                    "truncated": truncated,
                    "original_bytes": original_bytes,
                    "max_read_bytes": max_bytes if truncated else None,
                    # LocalBridge P0: 整文件原始字节版本（与分页/截断无关）
                    "version": version,
                    "next_offset": next_offset, **({"hint": page_hint} if page_hint else {}),
                },
                display={
                    "kind": "read",
                    "summary": f"{len(lines)} 行",
                    "details": {
                        "total_lines": len(lines),
                        "truncated": truncated,
                    },
                },
            )

        except Exception as e:
            return ToolResult(success=False, error=str(e))

    def _read_archive_entry(  # noqa: PLR0911 — 每个 return 对应一种错误分支
        self, path: str, offset: int, limit: int
    ) -> ToolResult:
        """读取压缩包内条目（feat/archive-preview）。

        路径语法: ``/path/to/archive.zip::internal/entry/path``
        安全约束复用 ``archive_reader``（路径穿越防护 + 大小限额）。
        """
        from backend.data import archive_reader

        parts = path.split("::", 1)
        if len(parts) != 2 or not parts[0] or not parts[1]:
            return ToolResult(
                success=False,
                error="archive_path_invalid: 压缩包路径格式错误，应为 archive.zip::entry/path",
            )

        archive_path, entry_name = parts
        archive_file = Path(archive_path).expanduser()

        if not archive_file.exists():
            return ToolResult(success=False, error=f"文件不存在: {archive_path}")
        if not archive_file.is_file():
            return ToolResult(success=False, error=f"不是文件: {archive_path}")

        try:
            data = archive_reader.read_archive_entry(archive_file, entry_name)
        except ValueError as exc:
            return ToolResult(success=False, error=f"archive_read_error: {exc}")

        # 二进制检测（与常规文件同口径）
        if b"\x00" in data[:BINARY_SNIFF_BYTES]:
            return ToolResult(
                success=False,
                error=f"binary_file: 压缩包内条目 {entry_name} 是二进制文件",
            )

        # 大小限额
        if len(data) > MAX_READ_SIZE_BYTES:
            return ToolResult(
                success=False,
                error=(
                    f"file_too_large: 条目 {entry_name} 大小 {len(data)} 字节超过"
                    f"读取上限 {MAX_READ_SIZE_BYTES} 字节 (5 MiB)"
                ),
            )

        try:
            content = data.decode("utf-8", errors="replace")
        except Exception as exc:
            return ToolResult(success=False, error=f"decode_error: {exc}")

        lines = content.split("\n")
        start = max(0, offset - 1)
        end = min(len(lines), start + limit)
        selected = "\n".join(lines[start:end])

        return ToolResult(
            success=True,
            content={
                "total_lines": len(lines),
                "content": selected,
                "path": entry_name,
                "archive_source": str(archive_file.resolve()),
                "truncated": False,
                "original_bytes": len(data),
            },
        )


class WriteFileTool(BaseTool):
    _record_artifact_safely = staticmethod(_record_artifact_safely)
    """写入文件工具"""

    # A1: 修改工作区文件 — 路径受限 + 模式门禁
    risk = RiskClass.WRITE_LOCAL

    def _build_schema(self) -> ToolSchema:
        return ToolSchema(
            name="write_file",
            description=(
                "写入内容到文件。如果文件存在则覆盖；append=true 为追加模式。"
                "写入整文件或大段文本时优先使用本工具（大文本可分多次 append），"
                "不要用 bash 的 cat > file <<EOF 重定向。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "文件路径"},
                    "content": {"type": "string", "description": "文件内容"},
                    "append": {"type": "boolean", "description": "是否追加模式 (默认 false)"},
                    "expected_version": {
                        "type": "string",
                        "description": (
                            "可选乐观锁：覆盖已有文件时传 read_file 返回的 version；"
                            "仅创建新文件传 'new'；省略则不校验"
                        ),
                    },
                },
                "required": ["path", "content"],
            },
        )

    def execute(  # noqa: PLR0911 — 守卫式早返回
        self,
        path: str,
        content: str,
        append: bool = False,
        expected_version: Optional[str] = None,
        **kwargs,
    ) -> ToolResult:
        """
        写入文件

        Args:
            path: 文件路径
            content: 文件内容
            append: 是否追加模式

        M1: workspace 边界强制（realpath 前缀比对，拦 ``../`` 穿越 + symlink
            逃逸）；未绑定 workspace 时不检查（保留当前行为）+ debug 日志。
            内容超过 ``MAX_WRITE_SIZE_BYTES`` (10 MiB) 直接报错。
        A15: 写入 .py 文件后自动检查语法（verify after modify）。
        LocalBridge P0: 凭据路径拒写；``expected_version`` 乐观锁校验。
        """
        root = self._policy.workspace_root
        writable = tuple(self._policy.writable_roots)
        if writable or root:
            path = resolve_tool_path(path, writable[0] if writable else root)
            allowed_roots = writable or (root,)
            if not any(_path_within_workspace(path, r) for r in allowed_roots):
                return ToolResult(
                    success=False,
                    error=(
                        f"path_outside_workspace: 写入目标 resolve 后 ({path}) 不在 "
                        f"可写根 {list(allowed_roots)} 之内，拒绝写入"
                    ),
                )
        else:
            logger.debug("write_file: 未绑定 workspace_root，跳过边界检查: %s", path)

        # PR-4: 二进制扩展名预检。write_file 不会写二进制内容 (content 是
        # unicode 字符串)，落到已知二进制扩展名上等于把 UTF-8 文本流写进去
        # 损坏文件——一律早返回拒绝。
        ext = Path(path).suffix.lower()
        if ext in _BINARY_WRITE_BLACKLIST:
            return ToolResult(
                success=False,
                error=(
                    f"binary_extension_blocked: 目标路径扩展名 {ext!r} 是已知二进制格式，"
                    f"write_file 仅支持文本/源代码写入；如需生成二进制请用专用工具（"
                    f"office_create / 后续 binary 工具），不要让 LLM 直接写文本到二进制扩展名"
                ),
            )

        blocked = check_sensitive_path(path, "写入", write=True)
        if blocked is not None:
            return blocked

        with file_write_lock([path]) as busy:
            if busy is not None:
                return busy
            blocked = check_expected_version(str(Path(path).expanduser()), expected_version)
            if blocked is not None:
                return blocked
            return self._write_locked(path, content, append, expected_version)

    def _write_locked(  # noqa: PLR0911 — 守卫式早返回
        self, path: str, content: str, append: bool, expected_version: Optional[str]
    ) -> ToolResult:
        """持有写锁、版本已校验后的写入主流程。"""
        try:
            # M1: 写入硬限额（按 UTF-8 编码后字节数计）
            content_bytes = len(content.encode("utf-8"))
            if content_bytes > MAX_WRITE_SIZE_BYTES:
                return ToolResult(
                    success=False,
                    error=(
                        f"content_too_large: 内容 {content_bytes} 字节超过写入上限 {MAX_WRITE_SIZE_BYTES} 字节 (10 MiB)"
                    ),
                )

            file_path = Path(path).expanduser()

            # 检查目录是否存在
            file_path.parent.mkdir(parents=True, exist_ok=True)

            mode = "a" if append else "w"
            if append:
                with open(file_path, mode, encoding="utf-8") as f:
                    f.write(content)
            else:
                # LocalBridge P0: 临时文件 + 替换前复核 + 原子 rename（文本模式
                # 写临时文件，换行翻译行为与旧的直接 open("w") 一致）
                def _write_temp(temp: str) -> None:
                    with open(temp, "w", encoding="utf-8") as f:
                        f.write(content)

                failed = atomic_write(str(file_path), _write_temp, expected_version)
                if failed is not None:
                    return failed

            # A15: Auto syntax check for Python files
            syntax_error = None
            if path.endswith(".py") and not append:
                import py_compile
                try:
                    py_compile.compile(str(file_path), doraise=True)
                except py_compile.PyCompileError as e:
                    syntax_error = str(e)

            result = {
                "path": str(file_path.resolve()),
                "bytes_written": content_bytes,
                "mode": mode,
            }
            try:
                # 按落盘字节计算（Windows 文本模式会做换行翻译，不能用 content 推算）
                result["version"] = compute_file_version(str(file_path))
            except OSError:
                logger.debug("write_file: 计算写后版本失败", exc_info=True)
            if syntax_error:
                result["syntax_error"] = syntax_error

            # 记录产物(供 Chat 右侧 Artifacts 面板展示)
            _record_artifact_safely(result["path"], content_bytes)
            # right-panel R5: 广播 workspace_changed(变更面板事件驱动刷新)
            _notify_workspace_changed_safely(result["path"], "write")

            # G8 (2026-09-06): Python 文件写后语法诊断 —— 失败不影响写入结果
            from .write_diagnostics import attach_diagnostics

            # TDD 审计:违规时返回一句非阻塞提醒,随 content 传给 LLM。
            nudge = self._observe_write(result["path"])
            if nudge:
                result["tdd_nudge"] = nudge

            return ToolResult(
                success=True,
                content=attach_diagnostics(result, result.get("path", "")),
            )

        except Exception as e:
            return ToolResult(success=False, error=str(e))


class ListDirTool(BaseTool):
    """列出目录工具"""

    def __init__(self, policy: Optional[ToolPolicy] = None, *, enforce_workspace: bool = False) -> None:
        super().__init__(policy=policy)
        self._enforce_read_workspace = enforce_workspace

    def _build_schema(self) -> ToolSchema:
        return ToolSchema(
            name="list_dir",
            description="列出目录内容",
            parameters={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "目录路径"},
                    "all": {"type": "boolean", "description": "是否显示隐藏文件 (默认 true)"},
                },
                "required": ["path"],
            },
        )

    def execute(self, path: str, all: bool = True, **kwargs) -> ToolResult:
        """
        列出目录

        Args:
            path: 目录路径
            all: 是否显示隐藏文件

        M1: list_dir 属 READ 能力——不做 workspace 边界检查（读写非对称）。
        M2: ``policy.max_result_items`` 条数上限——超限时截断 ``items``；
            content 含 ``truncated``/``total_items``。
        2026-09-17: ``enforce_workspace`` 模式下，路径不在 workspace 内时
            检查当前项目的 ``allowed_paths`` 规则。
        """
        # P5 文件引用：权限检查前先把项目内虚拟路径翻译成真实目标
        path, via_reference = self._translate_virtual_path(path)

        # M5: 相对路径按声明的 workspace_root 解析（不再用进程 CWD）；
        # allowed_paths 扩展：使用统一的读取权限检查。
        if not via_reference:
            path = resolve_tool_path(path, self._policy.workspace_root)
        blocked = (
            None
            if via_reference
            else _check_read_access(
                path, self._policy.workspace_root, self._enforce_read_workspace, self._policy.writable_roots
            )
        )
        if blocked is not None:
            return blocked

        if self._policy.workspace_root:
            logger.debug(
                "list_dir: workspace_root 已设置; enforced=%s: %s",
                self._enforce_read_workspace,
                path,
            )
        try:
            dir_path = Path(path)

            if not dir_path.exists():
                return ToolResult(success=False, error=f"目录不存在: {path}")

            if not dir_path.is_dir():
                return ToolResult(success=False, error=f"不是目录: {path}")

            items = []
            for item in dir_path.iterdir():
                if not all and item.name.startswith("."):
                    continue
                entry = {
                    "name": item.name,
                    "type": "dir" if item.is_dir() else "file",
                    "size": item.stat().st_size if item.is_file() else None,
                }
                # 压缩包摘要（feat/archive-preview）：列出条目数 + 解压大小
                # 便于文件清理场景快速判断压缩包内容
                if item.is_file() and item.suffix.lower() in _ARCHIVE_EXTS:
                    summary = _get_archive_summary(item)
                    if summary:
                        entry["archive_summary"] = summary
                items.append(entry)

            total_items = len(items)
            max_items = self._policy.max_result_items
            truncated = total_items > max_items

            # 排序：目录在前，文件在后，按名称排序
            items.sort(key=lambda x: (x["type"] != "dir", x["name"]))
            if truncated:
                items = items[:max_items]

            return ToolResult(
                success=True,
                content={
                    "path": str(dir_path.resolve()),
                    "items": items,
                    "truncated": truncated,
                    "total_items": total_items,
                },
            )

        except Exception as e:
            return ToolResult(success=False, error=str(e))
