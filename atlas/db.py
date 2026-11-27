import datetime
import sqlite3
from atlas.config import DB_PATH


def get_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_text_tables(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS text_blocks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            file_id INTEGER NOT NULL,
            block_index INTEGER NOT NULL,
            locator TEXT NOT NULL,
            section_title TEXT,
            content TEXT NOT NULL,
            text_sha256 TEXT NOT NULL,
            char_count INTEGER NOT NULL,
            status TEXT DEFAULT 'pending',
            max_similarity REAL DEFAULT 0.0,
            extracted_at TEXT NOT NULL,
            UNIQUE(file_id, block_index),
            FOREIGN KEY(file_id) REFERENCES files(id)
        );

        CREATE INDEX IF NOT EXISTS idx_blocks_file ON text_blocks(file_id);
        CREATE INDEX IF NOT EXISTS idx_blocks_sha ON text_blocks(text_sha256);

        CREATE TABLE IF NOT EXISTS similarity_links (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            block_a_id INTEGER NOT NULL,
            block_b_id INTEGER NOT NULL,
            similarity REAL NOT NULL,
            relation_type TEXT NOT NULL,
            UNIQUE(block_a_id, block_b_id)
        );
        """
    )
    conn.commit()


def log_audit(conn: sqlite3.Connection, action: str, target: str = "", details: str = "") -> None:
    now = datetime.datetime.now().isoformat(timespec="seconds")
    conn.execute(
        "INSERT INTO audit_log (timestamp, action, target, details) VALUES (?, ?, ?, ?)",
        (now, action, target, details),
    )
