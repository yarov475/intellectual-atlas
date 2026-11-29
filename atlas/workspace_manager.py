import datetime
import sqlite3
from pathlib import Path

from atlas.config import BASE_DIR
from atlas.db import log_audit
from atlas.text_extractor import extract_all_documents

WORKSPACES_OBSIDIAN_DIR = BASE_DIR / "exports" / "obsidian" / "Workspaces"


def init_workspace_tables(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS workspaces (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT UNIQUE NOT NULL,
            base_file_id INTEGER,
            base_rel_path TEXT,
            default_scope TEXT NOT NULL DEFAULT 'fresh',
            is_active INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            FOREIGN KEY(base_file_id) REFERENCES files(id)
        );
        """
    )
    # Автоматически создаём стандартное пространство "Монография" на базе эталонной PhD, если его ещё нет
    existing = conn.execute("SELECT COUNT(*) FROM workspaces").fetchone()
    if existing == 0:
        phd = conn.execute("SELECT id, rel_path FROM files WHERE is_baseline = 1 LIMIT 1").fetchone()
        now = datetime.datetime.now().isoformat(timespec="seconds")
        conn.execute(
            """
            INSERT INTO workspaces (name, base_file_id, base_rel_path, default_scope, is_active, created_at)
            VALUES ('Монография', ?, ?, 'fresh', 1, ?)
            """,
            (phd["id"] if phd else None, phd["rel_path"] if phd else "", now),
        )
    conn.commit()


def create_or_update_workspace(
    conn: sqlite3.Connection,
    name: str,
    base_file: Path | None = None,
    scope: str = "fresh",
) -> dict:
    """Создаёт новое рабочее пространство для статьи/книги и делает его активным."""
    init_workspace_tables(conn)
    now = datetime.datetime.now().isoformat(timespec="seconds")
    file_id = None
    rel_path = ""

    if base_file is not None:
        abs_p = base_file.resolve()
        try:
            rel_path = str(abs_p.relative_to(BASE_DIR))
        except ValueError:
            # Если файл лежит вне папки проекта, копируем его в storage/originals/workspaces/
            ws_store = BASE_DIR / "storage" / "originals" / "workspaces"
            ws_store.mkdir(parents=True, exist_ok=True)
            dest = ws_store / abs_p.name
            if not dest.exists():
                dest.write_bytes(abs_p.read_bytes())
            rel_path = str(dest.relative_to(BASE_DIR))

        row = conn.execute("SELECT id FROM files WHERE rel_path = ?", (rel_path,)).fetchone()
        if not row:
            from atlas.doc_inspector import compute_file_sha256
            full_p = BASE_DIR / rel_path
            sha = compute_file_sha256(full_p)
            conn.execute(
                """
                INSERT OR IGNORE INTO files
                (rel_path, file_name, extension, size_bytes, sha256, source_container, normalized_stem, first_seen_at, last_seen_at)
                VALUES (?, ?, ?, ?, ?, 'workspace_docs', ?, ?, ?)
                """,
                (rel_path, full_p.name, full_p.suffix.lower(), full_p.stat().st_size, sha, full_p.stem.lower(), now, now),
            )
            conn.commit()
            extract_all_documents(conn)
            row = conn.execute("SELECT id FROM files WHERE rel_path = ?", (rel_path,)).fetchone()
        if row:
            file_id = row["id"]

    conn.execute("UPDATE workspaces SET is_active = 0")
    conn.execute(
        """
        INSERT INTO workspaces (name, base_file_id, base_rel_path, default_scope, is_active, created_at)
        VALUES (?, ?, ?, ?, 1, ?)
        ON CONFLICT(name) DO UPDATE SET
            base_file_id = COALESCE(excluded.base_file_id, workspaces.base_file_id),
            base_rel_path = CASE WHEN excluded.base_rel_path != '' THEN excluded.base_rel_path ELSE workspaces.base_rel_path END,
            default_scope = excluded.default_scope,
            is_active = 1
        """,
        (name.strip(), file_id, rel_path, scope, now),
    )
    conn.commit()
    (WORKSPACES_OBSIDIAN_DIR / name.strip()).mkdir(parents=True, exist_ok=True)
    log_audit(conn, "WORKSPACE_ACTIVATED", name.strip(), f"base={rel_path}, scope={scope}")
    return get_active_workspace(conn)


def switch_workspace(conn: sqlite3.Connection, name: str) -> dict | None:
    init_workspace_tables(conn)
    row = conn.execute("SELECT id FROM workspaces WHERE LOWER(name) = LOWER(?)", (name.strip(),)).fetchone()
    if not row:
        return None
    conn.execute("UPDATE workspaces SET is_active = 0")
    conn.execute("UPDATE workspaces SET is_active = 1 WHERE id = ?", (row["id"],))
    conn.commit()
    return get_active_workspace(conn)


def get_active_workspace(conn: sqlite3.Connection) -> dict:
    init_workspace_tables(conn)
    row = conn.execute(
        """
        SELECT w.*, f.file_name
        FROM workspaces w
        LEFT JOIN files f ON w.base_file_id = f.id
        WHERE w.is_active = 1
        LIMIT 1
        """
    ).fetchone()
    if not row:
        row = conn.execute("SELECT w.*, f.file_name FROM workspaces w LEFT JOIN files f ON w.base_file_id = f.id LIMIT 1").fetchone()
    return dict(row) if row else {"id": 0, "name": "Монография", "base_file_id": None, "base_rel_path": "", "default_scope": "fresh", "file_name": ""}


def list_workspaces(conn: sqlite3.Connection) -> list[dict]:
    init_workspace_tables(conn)
    rows = conn.execute(
        """
        SELECT w.*, f.file_name
        FROM workspaces w
        LEFT JOIN files f ON w.base_file_id = f.id
        ORDER BY w.is_active DESC, w.id ASC
        """
    ).fetchall()
    return [dict(r) for r in rows]
