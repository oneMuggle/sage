"""用户级 Sage 主目录（``~/.sage``）解析器。

历史上用户级状态（skills、personas、SAGE.md 全局规则、文献缓存等）以
``Path.home() / ".sage"`` 硬编码散落在 ~27 个模块里。安装器支持自定义
用户数据目录后，Electron 启动引导会注入 ``SAGE_HOME=<custom>\\.sage``；
本模块是该覆盖的唯一入口。

优先级：

1. ``SAGE_HOME`` 环境变量（显式覆盖；打包桌面端自定义数据目录时由
   ``electron/bootstrapUserData.ts`` 注入）；
2. ``Path.home() / ".sage"``（默认，行为与历史完全一致）。

部分站点历史上以 ``SAGE_USER_DATA_DIR`` 为第一优先（打包桌面端指向
Electron userData）。这些站点改用 :func:`sage_user_root`，保持原链条并在
最前面叠加 ``SAGE_HOME``：

    SAGE_HOME > SAGE_USER_DATA_DIR > ~/.sage
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Mapping, Optional

ENV_VAR = "SAGE_HOME"
DEFAULT_DIR_NAME = ".sage"


def sage_home(environ: Optional[Mapping[str, str]] = None) -> Path:
    """解析用户级 Sage 主目录（不含 ``.sage`` 后缀语义的历史路径拼接）。"""
    env = os.environ if environ is None else environ
    override = (env.get(ENV_VAR) or "").strip()
    if override:
        return Path(override).expanduser()
    return Path.home() / DEFAULT_DIR_NAME


def sage_user_root(environ: Optional[Mapping[str, str]] = None) -> Path:
    """带 ``SAGE_USER_DATA_DIR`` 历史回退的用户级根目录。

    供历史上「``SAGE_USER_DATA_DIR`` 优先、否则 ``~/.sage``」的站点使用。
    """
    env = os.environ if environ is None else environ
    override = (env.get(ENV_VAR) or "").strip()
    if override:
        return Path(override).expanduser()
    legacy = (env.get("SAGE_USER_DATA_DIR") or "").strip()
    if legacy:
        return Path(legacy).expanduser()
    return Path.home() / DEFAULT_DIR_NAME
