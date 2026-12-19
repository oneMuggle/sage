"""sessions.project_id 一次性回填迁移（2026-12-19）。"""

from __future__ import annotations

from backend.data.database import Database


def test_project_id_column_added_and_backfilled_once(tmp_path) -> None:
    db = Database(str(tmp_path / "membership.db"))
    db.init_db()
    conn = db.get_connection()

    # 模拟 2026-12-19 之前的旧库：sessions 没有 project_id 列。
    conn.execute("DROP INDEX IF EXISTS idx_sessions_project")
    conn.execute("ALTER TABLE sessions DROP COLUMN project_id")
    conn.execute(
        "INSERT INTO projects (id, path, name, created_at, last_opened_at) "
        "VALUES ('p1', '/tmp/membership-project', 'P1', 1, 1)"
    )
    conn.execute(
        "INSERT INTO sessions (id, title, created_at, updated_at) "
        "VALUES ('s1', 'Bound session', 1, 1)"
    )
    conn.execute(
        "INSERT INTO session_workspace_bindings "
        "(session_id, workspace_path, generation, activated_at, revoked_at) "
        "VALUES ('s1', '/tmp/membership-project', 1, 1, NULL)"
    )
    conn.commit()

    db.init_db()
    row = conn.execute("SELECT project_id FROM sessions WHERE id = 's1'").fetchone()
    assert row["project_id"] == "p1"

    # 列已存在时不再回填：用户显式移出项目后回到旧工作区不会被“吸回”。
    conn.execute("UPDATE sessions SET project_id = NULL WHERE id = 's1'")
    conn.commit()
    db.init_db()
    row = conn.execute("SELECT project_id FROM sessions WHERE id = 's1'").fetchone()
    assert row["project_id"] is None
