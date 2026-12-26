"""工具路径解析单一事实源（M5，2026-12-26）。

会话 f62999e2 复盘暴露的三套互不一致的路径语义：

- scout 子代理：空 tmp 工区 + 读也校验 → 读项目目录一律 path_outside_workspace；
- 编排 lane 子代理：读不设界（WriteFileTool 才校验），且**相对路径按后端
  进程 CWD 解析**（后端 cwd 恰为 /home/fz/project/sage）—— writer 因此
  偶然读通仓库、`../` 穿越也未拦；
- 主控 bash：无路径围栏。

本模块统一为：相对路径一律相对**声明的工作区根**解析（无声明才回落 CWD），
绝对路径 expanduser + resolve（消解 `..` 与符号链接）；根包含判断走
``relative_to`` 严格比对。参考 opencode ``FileAccess.resolve`` 与 openclaw
``path-containment.ts``。
"""

from __future__ import annotations

from pathlib import Path
from typing import Iterable, Optional

__all__ = ["resolve_tool_path", "is_within_roots"]


def resolve_tool_path(path: str, base_dir: Optional[str] = None) -> str:
    """把工具入参路径解析为规范化绝对路径。

    - 绝对路径（含 ``~``）：expanduser 后 resolve；
    - 相对路径：相对声明的工作区根 ``base_dir`` 解析（无 base_dir 时回落
      进程 CWD —— 仅保留给未绑定工作区的旧调用方）。
    """
    raw = str(path)
    p = Path(raw).expanduser()
    if not p.is_absolute() and base_dir:
        p = Path(str(base_dir)).expanduser() / p
    try:
        return str(p.resolve())
    except OSError:
        return str(p)


def is_within_roots(target: str, roots: Iterable[Optional[str]]) -> bool:
    """``target`` resolve 后是否落在任一非空 root 之内（严格 relative_to）。"""
    try:
        resolved = Path(str(target)).expanduser().resolve()
    except OSError:
        return False
    for root in roots:
        if not root:
            continue
        try:
            root_path = Path(str(root)).expanduser().resolve()
        except OSError:
            continue
        try:
            resolved.relative_to(root_path)
            return True
        except ValueError:
            continue
    return False
