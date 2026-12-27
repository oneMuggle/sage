"""P0 共享数据 → 用户实例数据目录的一次性迁移（拷贝，不修改源）。"""
from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path
from typing import Any, Dict, Optional


def migrate_p0_data(
    source_dir: Path,
    target_dir: Path,
    *,
    source_db: Optional[Path] = None,
) -> Dict[str, Any]:
    """把 P0 试点共享数据目录/主库复制到用户实例目录。

    目标目录必须不存在或为空（拒绝覆盖既有用户数据）；源主库（含 WAL 在途
    写入）用 sqlite3 backup API 一致性复制为 ``<target>/sage.db``；其余条目
    原样拷贝（跳过主库及其 -wal/-shm）。
    """
    source_dir = Path(source_dir).resolve()
    target_dir = Path(target_dir).resolve()
    if target_dir.exists() and not target_dir.is_dir():
        raise ValueError(f"目标路径不是目录: {target_dir}")
    if target_dir.exists() and any(target_dir.iterdir()):
        raise ValueError(f"目标目录非空，拒绝覆盖: {target_dir}")
    if not source_dir.is_dir():
        raise ValueError(f"源数据目录不存在: {source_dir}")
    try:
        target_dir.relative_to(source_dir)
    except ValueError:
        pass
    else:
        raise ValueError("目标目录不能位于源目录内")
    resolved_source_db = (
        Path(source_db).resolve() if source_db is not None else source_dir / "sage.db"
    )
    target_dir.mkdir(parents=True, exist_ok=True)
    copied = 0
    for item in source_dir.iterdir():
        if item.name == "sage.db" or item.name in ("sage.db-wal", "sage.db-shm"):
            continue
        if item.resolve() == resolved_source_db:
            continue
        destination = target_dir / item.name
        if item.is_dir():
            shutil.copytree(item, destination, symlinks=True)
        else:
            shutil.copy2(item, destination)
        copied += 1
    db_copied = resolved_source_db.is_file()
    if db_copied:
        with sqlite3.connect(str(resolved_source_db)) as src, sqlite3.connect(
            str(target_dir / "sage.db")
        ) as dst:
            src.backup(dst)
    return {
        "copied_entries": copied,
        "db_copied": db_copied,
        "source_dir": str(source_dir),
        "target_dir": str(target_dir),
    }


__all__ = ["migrate_p0_data"]
