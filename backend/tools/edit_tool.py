"""
精确编辑工具 - 字符串替换式编辑（移植 claw-code file_ops.rs ``edit_file``）

与 ``write_file`` 的整文件覆写不同，``edit_file`` 只做局部替换：

- 文件必须已存在（创建是 ``write_file`` 的职责）；
- ``old_string`` 必须逐字符精确匹配（含空白）；
- 默认要求匹配唯一，多处匹配需显式 ``replace_all=true``；
- 复用 M1 加固设施：写 10 MiB 硬限额（``file_tool.MAX_WRITE_SIZE_BYTES``，
  读前按 ``st_size`` 预检，避免多 GB 文本全量入内存）、
  二进制嗅探（``file_tool._contains_binary_marker``）、BOM 识别
  （``file_tool.detect_bom_encoding``，UTF-16/.reg 类文件按原编码回写）；
- 行尾保留：以 ``newline=""`` 读取关闭通用换行转换，回写字节不做换行
  翻译——编辑片段之外的行尾原样保留（CRLF 文件不会被整体改写成 LF；
  Windows 优先产品，CRLF 是常态）；
- WRITE 能力工具：``BaseTool._enforce_workspace`` 在入口强制 workspace
  边界（与 file_tool 写路径同源的 resolve 前缀语义，拦 ``../`` 穿越 +
  symlink 逃逸）。
"""

import difflib
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .base import BaseTool, ToolResult, ToolSchema
from .file_guard import (
    atomic_write,
    check_expected_version,
    check_sensitive_path,
    compute_bytes_version,
    file_write_lock,
)
from .file_tool import MAX_WRITE_SIZE_BYTES, _contains_binary_marker, detect_bom_encoding

logger = logging.getLogger(__name__)


def _resolve_fuzzy_range(
    original: str, old_string: str
) -> Tuple[Optional[Tuple[int, int, str]], int]:
    """F-1 (round5 批次 F): 行级 trim 容错定位（精确匹配 0 命中后的兜底）。

    文件行与 old_string 行各自 strip 后做连续窗口匹配；命中恰好统计并返回
    ``(字符区间, 命中次数)``——区间为 ``(start, end, trailing_eol)``：
    end 含命中末行的行尾符，``trailing_eol`` 是该行尾（"\r\n" 或 "\n"），
    调用方在 new_string 缺尾行尾时补齐，防止与后续原文粘连。
    """
    raw_lines = original.splitlines(keepends=True)
    old_lines = [line.strip() for line in old_string.splitlines()]
    if not old_lines:
        return None, 0
    stripped = [line.strip() for line in raw_lines]
    m = len(old_lines)
    hits: List[int] = []
    for i in range(len(stripped) - m + 1):
        if stripped[i : i + m] == old_lines:
            hits.append(i)
    if not hits:
        return None, 0
    first = hits[0]
    last = first + m - 1
    start = sum(len(line) for line in raw_lines[:first])
    last_line = raw_lines[last]
    if last_line.endswith("\r\n"):
        trailing_eol = "\r\n"
    elif last_line.endswith("\n"):
        trailing_eol = "\n"
    else:
        trailing_eol = ""
    end = start + sum(len(line) for line in raw_lines[first : last + 1])
    # H-3 (round5 批次 H): 附命中起始行号（1-based）供结果透明化
    return (start, end, trailing_eol, first + 1), len(hits)


def _not_found_hint(text: str, old_string: str) -> str:
    """old_string 未命中时生成排查提示（空白差异优先，其次最近行）。

    返回拼在错误信息后的中文括号提示串；无可用线索时返回空串。
    """
    lines = text.splitlines()
    old_lines = old_string.splitlines()
    first_line = old_lines[0] if old_lines else ""

    # 线索 1: strip 后内容相同 → 几乎必然是空白/缩进差异
    stripped = first_line.strip()
    if stripped:
        for index, line in enumerate(lines, start=1):
            if line.strip() == stripped and line != first_line:
                return (
                    f"（疑似空白差异：第 {index} 行去除首尾空白后与 old_string 首行一致："
                    f"{stripped[:80]!r}，请检查缩进/行尾空格）"
                )

    # 线索 2: difflib 最近行（cutoff 0.6，避免噪音）
    nearest = difflib.get_close_matches(first_line, lines, n=1, cutoff=0.6)
    if nearest:
        return f"（最接近的行：{nearest[0][:80]!r}）"
    return ""


def _count_logical_lines(fragment: str) -> int:
    """片段占用的逻辑行数（空串记 0 行）。"""
    if not fragment:
        return 0
    return fragment.count("\n") + 1


def _validate_edit_call_shape(  # noqa: PLR0911 — 守卫式参数校验：一参数一分支，平铺胜于嵌套
    kwargs: Dict[str, Any],
    file_path: Optional[str],
    old_string: Optional[str],
    new_string: Optional[str],
) -> Optional[ToolResult]:
    """调用形态检查：未知参数 / 必需参数哨兵 / 类型；返回 None 表示放行。

    必需参数以 ``None`` 哨兵区分"未提供"与"空值"：漏传 ``new_string``
    若按默认空串走会**静默删除** old_string，故 ``None`` → 报错，
    显式空串 → 有意删除放行；未登记的 kwargs（拼错的参数名）同样报错。
    """
    if kwargs:
        names = ", ".join(sorted(kwargs))
        return ToolResult(
            success=False,
            error=(
                f"未知参数: {names}（合法参数: file_path, old_string, "
                "new_string, replace_all, expected_version）"
            ),
        )
    if not isinstance(file_path, str) or not file_path.strip():
        return ToolResult(success=False, error="缺少必需参数 file_path")
    if old_string is None:
        return ToolResult(success=False, error="缺少必需参数 old_string")
    if not isinstance(old_string, str):
        return ToolResult(success=False, error="old_string 必须是字符串")
    if new_string is None:
        return ToolResult(
            success=False,
            error="缺少必需参数 new_string（如需删除请显式传空字符串）",
        )
    if not isinstance(new_string, str):
        return ToolResult(success=False, error="new_string 必须是字符串")
    return None


def _validate_edit_params(old_string: str, new_string: str) -> Optional[ToolResult]:
    """参数级前置检查（与文件无关）；返回 None 表示放行。"""
    if old_string == new_string:
        return ToolResult(success=False, error="old_string 与 new_string 必须不同")
    if not old_string:
        return ToolResult(success=False, error="old_string 不能为空")
    return None


def _validate_target_file(target: Path, file_path: str) -> Optional[ToolResult]:
    """目标文件前置检查：存在 / 常规文件 / 尺寸 / 非二进制；返回 None 表示放行。

    尺寸检查（``st_size`` 与写限额比对）有意排在读文件与二进制嗅探之前：
    多 GB 文本不应为了报一个"太大"而全量读入内存。
    """
    if not target.exists():
        return ToolResult(
            success=False,
            error=f"文件不存在: {file_path}（edit_file 只编辑现有文件，创建请用 write_file）",
        )
    if not target.is_file():
        return ToolResult(success=False, error=f"不是文件: {file_path}")
    try:
        size = target.stat().st_size
    except OSError as exc:
        return ToolResult(success=False, error=f"无法获取文件尺寸: {exc}")
    if size > MAX_WRITE_SIZE_BYTES:
        return ToolResult(
            success=False,
            error=(
                f"file_too_large: 文件 {size} 字节超过编辑上限 "
                f"{MAX_WRITE_SIZE_BYTES} 字节 (10 MiB)"
            ),
        )
    if _contains_binary_marker(target):
        return ToolResult(success=False, error="binary_file: 检测到二进制文件，不支持精确编辑")
    return None


def _resolve_matches(
    original: str, old_string: str, replace_all: bool
) -> Tuple[Optional[int], Optional[ToolResult]]:
    """计算替换次数：0 处 → 带提示错误；多处且非 replace_all → 唯一性错误。

    返回 ``(次数, None)`` 放行或 ``(None, ToolResult)`` 拒绝。
    """
    match_count = original.count(old_string)
    if match_count == 0:
        hint = _not_found_hint(original, old_string)
        return None, ToolResult(success=False, error=f"old_string 未在文件中找到{hint}")
    if match_count > 1 and not replace_all:
        return None, ToolResult(
            success=False,
            error=f"匹配不唯一（{match_count} 处），请提供更多上下文或用 replace_all",
        )
    return match_count, None


class EditTool(BaseTool):
    """精确编辑工具 - 在现有文件中做精确字符串替换"""

    def _build_schema(self) -> ToolSchema:
        return ToolSchema(
            name="edit_file",
            description=(
                "精确编辑现有文件：用 new_string 替换 old_string。"
                "old_string 必须与文件内容逐字符一致（含空白与缩进）；"
                "默认要求匹配唯一，多处匹配时须显式 replace_all=true。"
                "文件不存在时报错（创建新文件请用 write_file）。"
                "小范围精确修改优先用本工具（可多次调用/用 replace_all），"
                "不要写临时 python 脚本做文本替换。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "file_path": {"type": "string", "description": "要编辑的文件路径（必须已存在）"},
                    "old_string": {
                        "type": "string",
                        "description": "要被替换的原文本（精确匹配，含空白）",
                    },
                    "new_string": {"type": "string", "description": "替换后的新文本（可为空串表示删除）"},
                    "replace_all": {
                        "type": "boolean",
                        "description": "替换全部匹配处 (默认 false，仅允许唯一匹配)",
                    },
                    "expected_version": {
                        "type": "string",
                        "description": (
                            "可选乐观锁：read_file 返回的 version；文件已被他人修改"
                            "则拒绝（version_conflict）。省略则不校验"
                        ),
                    },
                },
                "required": ["file_path", "old_string", "new_string"],
            },
        )

    def execute(  # noqa: PLR0911 — 守卫式早返回：一项检查一分支
        self,
        file_path: Optional[str] = None,
        old_string: Optional[str] = None,
        new_string: Optional[str] = None,
        replace_all: bool = False,
        expected_version: Optional[str] = None,
        **kwargs,
    ) -> ToolResult:
        """
        执行精确替换编辑

        Args:
            file_path:   目标文件路径（必须存在）
            old_string:  待替换原文本（精确匹配）
            new_string:  新文本（None=未提供 → 报错；空串=显式删除 → 允许）
            replace_all: 是否替换全部匹配

        Returns:
            ToolResult；content 含 path / replacements / lines_added /
            lines_removed / bytes_written 的变更摘要。

        必需参数用 ``None`` 哨兵区分"未提供"与"空值"：LLM 漏传
        ``new_string`` 时若按默认空串走会**静默删除** old_string，故
        ``new_string=None`` 报错、``new_string=""`` 才是有意删除。
        未登记的 kwargs（拼错的参数名）同样报错而非静默吞掉。
        """
        invalid_shape = _validate_edit_call_shape(kwargs, file_path, old_string, new_string)
        if invalid_shape is not None:
            return invalid_shape

        # M1: WRITE 能力 → workspace 边界强制（policy.workspace_root 绑定时）
        blocked = self._enforce_workspace(file_path)
        if blocked is not None:
            return blocked

        invalid = _validate_edit_params(old_string, new_string)
        if invalid is not None:
            return invalid

        # LocalBridge P0: 凭据路径拒写 + expected_version 乐观锁
        blocked = check_sensitive_path(file_path, "编辑", write=True)
        if blocked is not None:
            return blocked

        try:
            with file_write_lock([file_path]) as busy:
                if busy is not None:
                    return busy
                blocked = check_expected_version(
                    str(Path(file_path).expanduser()), expected_version
                )
                if blocked is not None:
                    return blocked
                return self._apply_edit(
                    file_path, old_string, new_string, bool(replace_all), expected_version
                )
        except Exception as e:  # noqa: BLE001 — 工具约定：错误走 ToolResult 不抛
            logger.error("edit_file 执行失败: %s", e)
            return ToolResult(success=False, error=f"编辑失败: {e}")

    def _apply_edit(  # noqa: PLR0911 — 读-匹配-写流程的守卫式早返回
        self,
        file_path: str,
        old_string: str,
        new_string: str,
        replace_all: bool,
        expected_version: Optional[str] = None,
    ) -> ToolResult:
        """参数校验通过后的读-匹配-替换-写主流程（保持 execute 扁平）。"""
        target = Path(file_path).expanduser()

        file_error = _validate_target_file(target, file_path)
        if file_error is not None:
            return file_error

        # BOM 识别：UTF-16/UTF-8 BOM 文件按原编码读写，回写保留 BOM
        encoding = detect_bom_encoding(target) or "utf-8"
        try:
            # newline="" 关闭通用换行转换：CRLF / CR / LF 在内存中原样保留，
            # 随后 write_bytes 按编码落盘、不做换行翻译——编辑片段之外的行尾
            # 不受影响（read_text 默认会把 \r\n 转 \n，回写即把整个 CRLF
            # 文件静默改写成 LF）
            with open(str(target), encoding=encoding, newline="") as handle:
                original = handle.read()
        except UnicodeDecodeError as exc:
            return ToolResult(success=False, error=f"文件解码失败（{encoding}）: {exc}")

        match_count, match_error = _resolve_matches(original, old_string, replace_all)
        fuzzy_result: Optional[Tuple[int, int, str, int]] = None
        fuzzy_hits = 0
        if match_error is not None and not replace_all:
            # F-1 (round5 批次 F): 精确匹配 0 命中 → 行级 trim 容错兜底。
            # 命中恰好 1 处才替换（多处/未命中维持原错误语义）。
            fuzzy_result, fuzzy_hits = _resolve_fuzzy_range(original, old_string)
            if fuzzy_result is not None and fuzzy_hits == 1:
                match_error = None
                match_count = 1
        if match_error is not None:
            return match_error

        replacements = match_count if replace_all else 1
        fuzzy_line: Optional[int] = None
        if fuzzy_result is not None:
            start, end, trailing_eol, fuzzy_line = fuzzy_result
            insert_new = new_string
            if "\r\n" in original and "\r\n" not in insert_new:
                # 替换块行尾跟随文件 CRLF 风格
                insert_new = insert_new.replace("\r\n", "\n").replace("\n", "\r\n")
            if (
                trailing_eol
                and insert_new
                and not insert_new.endswith(("\n", "\r\n"))
            ):
                # 命中区间含文件末行行尾——new_string 非空且缺尾行尾时补齐
                # 防粘连；纯删除（空）不补，连行尾一起删才是完整删行语义
                insert_new += trailing_eol
            updated = original[:start] + insert_new + original[end:]
        elif replace_all:
            updated = original.replace(old_string, new_string)
        else:
            updated = original.replace(old_string, new_string, 1)

        # M1: 写入硬限额（复用 file_tool 常量，按编码后字节数计）
        updated_bytes = updated.encode(encoding)
        if len(updated_bytes) > MAX_WRITE_SIZE_BYTES:
            return ToolResult(
                success=False,
                error=(
                    f"content_too_large: 编辑后内容 {len(updated_bytes)} 字节超过写入上限 "
                    f"{MAX_WRITE_SIZE_BYTES} 字节 (10 MiB)"
                ),
            )

        failed = atomic_write(
            str(target), lambda temp: Path(temp).write_bytes(updated_bytes), expected_version
        )
        if failed is not None:
            return failed

        # right-panel R5: 广播 workspace_changed（变更面板事件驱动刷新，失败静默）
        from .file_tool import _notify_workspace_changed_safely, _record_artifact_safely

        _notify_workspace_changed_safely(str(target.resolve()), "edit")

        # R5 (artifact panel): 刷新 artifact 记录（去重由 record_artifact 保证）
        _record_artifact_safely(
            resolved_path=str(target.resolve()),
            size=len(updated_bytes),
        )

        # G8 (2026-09-06): Python 文件编辑后语法诊断 —— 失败不影响编辑结果
        from .write_diagnostics import attach_diagnostics

        payload: Dict[str, Any] = {
            "path": str(target.resolve()),
            "fuzzy_matched": fuzzy_result is not None,
            # H-3 (round5 批次 H): 容错命中的起始行号（1-based）
            "fuzzy_line": fuzzy_line,
            "replacements": replacements,
            "lines_removed": _count_logical_lines(old_string) * replacements,
            "lines_added": _count_logical_lines(new_string) * replacements,
            "bytes_written": len(updated_bytes),
            # LocalBridge P0: 写后新版本，可直接用于下一次 expected_version
            "version": compute_bytes_version(updated_bytes),
        }

        # TDD 审计:违规时返回一句非阻塞提醒,随 content 传给 LLM。
        nudge = self._observe_write(payload["path"])
        if nudge:
            payload["tdd_nudge"] = nudge

        return ToolResult(
            success=True,
            content=attach_diagnostics(payload, str(target)),
        )
