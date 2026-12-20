"""projects.path NOT NULL → nullable 的 SQLite 重建迁移测试。"""

from __future__ import annotations

from backend.data.database import Database


def test_existing_projects_path_becomes_nullable_and_children_survive(tmp_path) -> None:
    db = Database(str(tmp_path / "projects.db"))
    db.init_db()
    conn = db.get_connection()
    conn.execute(
        "INSERT INTO projects (id, path, name, created_at, last_opened_at) "
        "VALUES ('p1', '/tmp/old-project', 'Old', 1, 1)"
    )
    conn.execute(
        "INSERT INTO project_constraints "
        "(id, project_id, category, content, created_at, updated_at) "
        "VALUES ('c1', 'p1', 'x', 'y', 1, 1)"
    )
    conn.commit()

    # 模拟旧库：path 为 NOT NULL，其余列与当前 schema 一致。
    conn.execute("PRAGMA foreign_keys=OFF")
    conn.execute("DROP TABLE IF EXISTS projects_path_old")
    conn.execute(
        """
        CREATE TABLE projects_path_old (
            id TEXT PRIMARY KEY,
            path TEXT NOT NULL UNIQUE,
            name TEXT NOT NULL,
            created_at INTEGER NOT NULL,
            last_opened_at INTEGER NOT NULL,
            intent TEXT,
            description TEXT,
            instructions TEXT,
            allowed_paths TEXT DEFAULT '[]',
            project_sub_type TEXT,
            bootstrap_state TEXT,
            status TEXT NOT NULL DEFAULT 'active',
            project_type TEXT,
            project_stage TEXT,
            vcs_mode TEXT DEFAULT 'builtin',
            detected_type TEXT,
            playbook_state TEXT,
            parent_id TEXT,
            discovery_source TEXT
        )
        """
    )
    conn.execute(
        """
        INSERT INTO projects_path_old (
            id, path, name, created_at, last_opened_at, intent, description,
            instructions, allowed_paths, project_sub_type, bootstrap_state,
            status, project_type, project_stage, vcs_mode, detected_type,
            playbook_state, parent_id, discovery_source
        )
        SELECT id, path, name, created_at, last_opened_at, intent, description,
               instructions, allowed_paths, project_sub_type, bootstrap_state,
               status, project_type, project_stage, vcs_mode, detected_type,
               playbook_state, parent_id, discovery_source
        FROM projects
        """
    )
    conn.execute("DROP TABLE projects")
    conn.execute("ALTER TABLE projects_path_old RENAME TO projects")
    conn.commit()
    conn.execute("PRAGMA foreign_keys=ON")

    db.init_db()
    info = {row["name"]: row for row in conn.execute("PRAGMA table_info(projects)")}
    assert info["path"]["notnull"] == 0
    assert conn.execute(
        "SELECT path FROM projects WHERE id = 'p1'"
    ).fetchone()["path"] == "/tmp/old-project"
    assert conn.execute(
        "SELECT project_id FROM project_constraints WHERE id = 'c1'"
    ).fetchone()["project_id"] == "p1"
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []

    conn.execute(
        "INSERT INTO projects (id, path, name, created_at, last_opened_at) "
        "VALUES ('p2', NULL, 'Virtual', 1, 1)"
    )
    conn.execute(
        "INSERT INTO project_constraints "
        "(id, project_id, category, content, created_at, updated_at) "
        "VALUES ('c2', 'p2', 'x', 'z', 1, 1)"
    )
    conn.commit()
    assert conn.execute(
        "SELECT path FROM projects WHERE id = 'p2'"
    ).fetchone()["path"] is None
