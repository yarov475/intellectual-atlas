import datetime
import hashlib
import re
import sqlite3
from pathlib import Path

import docx
import pymupdf as fitz

from atlas.config import BASE_DIR, MIN_BLOCK_CHARS, SUPPORTED_TEXT_EXTS
from atlas.db import log_audit


def _clean_text(text: str) -> str:
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def parse_docx(file_path: Path) -> list[tuple[str, str, str]]:
    doc = docx.Document(str(file_path))
    blocks: list[tuple[str, str, str]] = []
    current_section = "Без раздела"

    for idx, para in enumerate(doc.paragraphs, 1):
        text = _clean_text(para.text)
        if not text:
            continue
        style_name = (para.style.name or "").lower() if para.style else ""
        if "heading" in style_name or "заголовок" in style_name:
            current_section = text[:120]
            continue
        if len(text) >= MIN_BLOCK_CHARS:
            blocks.append((f"параграф {idx}", current_section, text))
    return blocks


def parse_pdf(file_path: Path) -> list[tuple[str, str, str]]:
    blocks: list[tuple[str, str, str]] = []
    with fitz.open(str(file_path)) as doc:
        for page_num, page in enumerate(doc, 1):
            raw = page.get_text("text")
            for p_idx, chunk in enumerate(raw.split("\n\n"), 1):
                text = _clean_text(chunk)
                if len(text) >= MIN_BLOCK_CHARS:
                    blocks.append((f"стр. {page_num}, блок {p_idx}", f"Страница {page_num}", text))
    return blocks


def parse_plain(file_path: Path) -> list[tuple[str, str, str]]:
    raw = file_path.read_text(encoding="utf-8", errors="replace")
    blocks: list[tuple[str, str, str]] = []
    current_section = "Основной текст"

    for idx, chunk in enumerate(raw.split("\n\n"), 1):
        text = _clean_text(chunk)
        if text.startswith("#"):
            current_section = text.lstrip("# ").strip()[:120]
            continue
        if len(text) >= MIN_BLOCK_CHARS:
            blocks.append((f"блок {idx}", current_section, text))
    return blocks


def extract_all_documents(conn: sqlite3.Connection) -> int:
    rows = conn.execute(
        "SELECT id, rel_path, extension FROM files WHERE extension IN ({})".format(
            ",".join("?" for _ in SUPPORTED_TEXT_EXTS)
        ),
        tuple(SUPPORTED_TEXT_EXTS),
    ).fetchall()

    now = datetime.datetime.now().isoformat(timespec="seconds")
    total_blocks = 0

    for row in rows:
        file_id, rel_path, ext = row["id"], row["rel_path"], row["extension"]
        existing = conn.execute("SELECT COUNT(*) FROM text_blocks WHERE file_id = ?", (file_id,)).fetchone()[0]
        if existing > 0:
            continue

        abs_path = BASE_DIR / rel_path
        if not abs_path.exists():
            continue

        if ext == ".docx":
            parsed = parse_docx(abs_path)
        elif ext == ".pdf":
            parsed = parse_pdf(abs_path)
        else:
            parsed = parse_plain(abs_path)

        for block_idx, (locator, section, content) in enumerate(parsed, 1):
            conn.execute(
                """
                INSERT OR IGNORE INTO text_blocks
                (file_id, block_index, locator, section_title, content, text_sha256, char_count, extracted_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (file_id, block_idx, locator, section, content, _sha256_text(content), len(content), now),
            )
            total_blocks += 1

    log_audit(conn, "TEXT_EXTRACTED", "text_blocks", f"Извлечено новых блоков: {total_blocks}")
    conn.commit()
    return total_blocks
