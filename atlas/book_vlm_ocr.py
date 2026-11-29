import base64
import datetime
import hashlib
import json
import re
import shutil
import sqlite3
from pathlib import Path
import requests

from atlas.config import BASE_DIR, LLM_MODEL
from atlas.db import log_audit
from atlas.doc_inspector import compute_file_sha256

SCANS_INBOX_DIR = BASE_DIR / "storage" / "scans" / "inbox"
SCANS_PROCESSED_DIR = BASE_DIR / "storage" / "scans" / "processed"
BOOKS_OBSIDIAN_DIR = BASE_DIR / "exports" / "obsidian" / "Выписки_из_книг"
OLLAMA_GENERATE_URL = "http://localhost:11434/api/generate"

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp"}


def init_book_ocr_tables(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS scanned_books (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            folder_slug TEXT UNIQUE NOT NULL,
            gost_citation TEXT NOT NULL,
            author TEXT,
            title TEXT,
            year TEXT,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS book_extractions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            book_id INTEGER NOT NULL,
            file_id INTEGER NOT NULL,
            page_number TEXT NOT NULL,
            extract_kind TEXT NOT NULL,
            verbatim_text TEXT NOT NULL,
            margin_note TEXT,
            extracted_at TEXT NOT NULL,
            FOREIGN KEY(book_id) REFERENCES scanned_books(id),
            FOREIGN KEY(file_id) REFERENCES files(id)
        );

        CREATE INDEX IF NOT EXISTS idx_book_ext_book ON book_extractions(book_id);
        """
    )
    conn.commit()


def _encode_image_b64(img_path: Path) -> str:
    return base64.b64encode(img_path.read_bytes()).decode("ascii")


def _analyze_page_with_vlm(img_path: Path) -> dict:
    prompt = """Ты — точный научный ассистент-оцифровщик книжных страниц.
Проанализируй фотографию страницы книги и верни СТРОГО валидный JSON без пояснений.

Правила распознавания разметки на странице:
1. Если на фото изображён титульный лист, обложка или оборот титула с выходными данными книги (автор, название, издательство, год, город, ISBN) — установи "is_title_page": true и составь полную библиографическую запись по ГОСТ 7.0.5-2008.
2. Номер страницы ("page_number"): ищи цифру, обведённую в рамку/прямоугольник, либо в треугольных скобках <45>, либо в колонтитуле страницы. Если номера нет, укажи "б/н".
3. "green_quotes": перепиши СЛОВО В СЛОВО (дословно, без пересказа и сокращений) все фрагменты текста, выделенные ЗЕЛЁНЫМ текстовыделителем (или подчёркнутые как прямая цитата).
4. "yellow_context": перепиши СЛОВО В СЛОВО (дословно, без пересказа) все фрагменты текста, выделенные ЖЁЛЫМ текстовыделителем или ограниченные на полях треугольными скобками < и >.
5. "margin_notes": перепиши рукописные заметки автора на полях (если есть).

Формат JSON:
{
  "is_title_page": false,
  "gost_citation": "",
  "author": "",
  "title": "",
  "year": "",
  "page_number": "45",
  "green_quotes": ["дословная зелёная цитата 1"],
  "yellow_context": ["дословный жёлтый контекст 1"],
  "margin_notes": ""
}"""

    resp = requests.post(
        OLLAMA_GENERATE_URL,
        json={
            "model": LLM_MODEL,
            "prompt": prompt,
            "images": [_encode_image_b64(img_path)],
            "format": "json",
            "stream": False,
            "options": {"temperature": 0.05, "num_ctx": 4096},
        },
        timeout=180,
    )
    resp.raise_for_status()
    return json.loads(resp.json().get("response", "{}"))


def process_scanned_books_inbox(conn: sqlite3.Connection) -> dict[str, int]:
    init_book_ocr_tables(conn)
    SCANS_INBOX_DIR.mkdir(parents=True, exist_ok=True)
    SCANS_PROCESSED_DIR.mkdir(parents=True, exist_ok=True)
    BOOKS_OBSIDIAN_DIR.mkdir(parents=True, exist_ok=True)

    stats = {"books": 0, "pages": 0, "green_quotes": 0, "yellow_context": 0}
    now = datetime.datetime.now().isoformat(timespec="seconds")

    book_folders = [d for d in sorted(SCANS_INBOX_DIR.iterdir()) if d.is_dir()]
    if not book_folders:
        print("[INFO] В storage/scans/inbox/ пока нет подпапок с фото книг.")
        return stats

    affected_book_ids: set[int] = set()

    for folder in book_folders:
        images = [p for p in sorted(folder.iterdir()) if p.is_file() and p.suffix.lower() in IMAGE_EXTS]
        if not images:
            continue

        slug = folder.name
        conn.execute(
            """
            INSERT OR IGNORE INTO scanned_books (folder_slug, gost_citation, author, title, year, updated_at)
            VALUES (?, ?, '', ?, '', ?)
            """,
            (slug, f"{slug} [выходные данные не загружены — добавьте фото титула]", slug, now),
        )
        conn.commit()
        book_row = conn.execute("SELECT id, gost_citation FROM scanned_books WHERE folder_slug = ?", (slug,)).fetchone()
        book_id = book_row["id"]
        stats["books"] += 1

        dest_folder = SCANS_PROCESSED_DIR / slug
        dest_folder.mkdir(parents=True, exist_ok=True)

        print(f"[INFO] Альбом/книга «{slug}»: найдено {len(images)} фото...")

        for img_path in images:
            sha = compute_file_sha256(img_path)
            target_img = dest_folder / f"{sha[:8]}__{img_path.name}"
            rel_p = str(target_img.relative_to(BASE_DIR))

            if conn.execute("SELECT 1 FROM files WHERE sha256 = ?", (sha,)).fetchone():
                if img_path.exists():
                    img_path.unlink()
                continue

            print(f"  -> VLM-анализ кадра: {img_path.name}...")
            try:
                vlm_data = _analyze_page_with_vlm(img_path)
            except Exception as exc:
                print(f"  [WARN] Ошибка VLM на {img_path.name}: {exc}")
                continue

            shutil.move(str(img_path), str(target_img))

            conn.execute(
                """
                INSERT OR IGNORE INTO files
                (rel_path, file_name, extension, size_bytes, sha256, source_container, normalized_stem, first_seen_at, last_seen_at)
                VALUES (?, ?, ?, ?, ?, 'book_scans', ?, ?, ?)
                """,
                (rel_p, target_img.name, target_img.suffix.lower(), target_img.stat().st_size, sha, slug.lower(), now, now),
            )
            conn.commit()
            file_id = conn.execute("SELECT id FROM files WHERE sha256 = ?", (sha,)).fetchone()["id"]

            if vlm_data.get("is_title_page") and vlm_data.get("gost_citation"):
                gost = str(vlm_data["gost_citation"]).strip()
                conn.execute(
                    """
                    UPDATE scanned_books
                    SET gost_citation = ?, author = ?, title = ?, year = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        gost,
                        str(vlm_data.get("author", "")).strip(),
                        str(vlm_data.get("title", "")).strip(),
                        str(vlm_data.get("year", "")).strip(),
                        now,
                        book_id,
                    ),
                )
                print(f"     [ГОСТ] Распознаны выходные данные: {gost}")

            page_num = str(vlm_data.get("page_number") or "б/н").strip()
            margin_note = str(vlm_data.get("margin_notes") or "").strip()

            current_gost = conn.execute("SELECT gost_citation FROM scanned_books WHERE id = ?", (book_id,)).fetchone()["gost_citation"]

            for q in vlm_data.get("green_quotes") or []:
                q_clean = re.sub(r"\s+", " ", str(q)).strip()
                if len(q_clean) < 10:
                    continue
                conn.execute(
                    """
                    INSERT INTO book_extractions (book_id, file_id, page_number, extract_kind, verbatim_text, margin_note, extracted_at)
                    VALUES (?, ?, ?, 'green_quote', ?, ?, ?)
                    """,
                    (book_id, file_id, page_num, q_clean, margin_note, now),
                )
                conn.execute(
                    """
                    INSERT INTO citations (file_id, citation_type, locator, quote_text, short_ref, full_gost_ref, context_snippet, extracted_at)
                    VALUES (?, 'book_green_quote', ?, ?, ?, ?, ?, ?)
                    """,
                    (file_id, f"стр. {page_num}", q_clean, f"{slug}, с. {page_num}", current_gost, margin_note, now),
                )
                t_sha = hashlib.sha256(q_clean.encode("utf-8")).hexdigest()
                conn.execute(
                    """
                    INSERT OR IGNORE INTO text_blocks
                    (file_id, block_index, locator, section_title, content, char_count, text_sha256, status, max_similarity, extracted_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, 'unique', 0.0, ?)
                    """,
                    (file_id, stats["green_quotes"] + 1, f"стр. {page_num} [зелёный]", f"Книга: {slug}", q_clean, len(q_clean), t_sha, now),
                )
                stats["green_quotes"] += 1

            for ctx in vlm_data.get("yellow_context") or []:
                c_clean = re.sub(r"\s+", " ", str(ctx)).strip()
                if len(c_clean) < 15:
                    continue
                conn.execute(
                    """
                    INSERT INTO book_extractions (book_id, file_id, page_number, extract_kind, verbatim_text, margin_note, extracted_at)
                    VALUES (?, ?, ?, 'yellow_context', ?, ?, ?)
                    """,
                    (book_id, file_id, page_num, c_clean, margin_note, now),
                )
                t_sha = hashlib.sha256(c_clean.encode("utf-8")).hexdigest()
                conn.execute(
                    """
                    INSERT OR IGNORE INTO text_blocks
                    (file_id, block_index, locator, section_title, content, char_count, text_sha256, status, max_similarity, extracted_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, 'unique', 0.0, ?)
                    """,
                    (file_id, 1000 + stats["yellow_context"], f"стр. {page_num} [жёлтый контекст]", f"Книга: {slug}", c_clean, len(c_clean), t_sha, now),
                )
                stats["yellow_context"] += 1
            stats["pages"] += 1
            affected_book_ids.add(book_id)
            conn.commit()

        if not any(folder.iterdir()):
            folder.rmdir()

    for bid in affected_book_ids:
        _export_single_book_to_obsidian(conn, bid)
    log_audit(conn, "BOOK_SCANS_OCR", "book_scans", str(stats))
    conn.commit()
    return stats


def _export_single_book_to_obsidian(conn: sqlite3.Connection, book_id: int) -> Path:
    book = conn.execute("SELECT * FROM scanned_books WHERE id = ?", (book_id,)).fetchone()
    rows = conn.execute(
        """
        SELECT be.page_number, be.extract_kind, be.verbatim_text, be.margin_note, f.rel_path
        FROM book_extractions be
        JOIN files f ON be.file_id = f.id
        WHERE be.book_id = ?
        ORDER BY CAST(be.page_number AS INTEGER), be.id
        """,
        (book_id,),
    ).fetchall()

    conn.execute(
        """
        UPDATE citations
        SET full_gost_ref = ?
        WHERE file_id IN (SELECT DISTINCT file_id FROM book_extractions WHERE book_id = ?)
        """,
        (book["gost_citation"], book_id),
    )

    lines = [
        "---",
        'genre: "Выписки из книги"',
        f'book_slug: "{book["folder_slug"]}"',
        'tags: ["выписки_из_книг", "цитаты", "гост"]',
        "---",
        "",
        f"# Конспект книги: {book['folder_slug']}",
        "",
        "## Библиографическое описание (ГОСТ)",
        f"> {book['gost_citation']}",
        "",
        "---",
        "",
    ]
    for r in rows:
        badge = "🟢 Прямая цитата (зелёный)" if r["extract_kind"] == "green_quote" else "🟡 Контекст слово в слово (жёлтый)"
        lines.append(f"### Стр. {r['page_number']} — {badge}")
        lines.append(f"- Скан страницы: {r['rel_path']}")
        if r["margin_note"]:
            lines.append(f"- Заметка на полях: {r['margin_note']}")
        lines.append(f"> {r['verbatim_text']}")
        lines.append("")

    safe_name = re.sub(r'[<>:"/|?*]', "", book["folder_slug"])[:85].strip()
    out_md = BOOKS_OBSIDIAN_DIR / f"{safe_name}.md"
    out_md.write_text("\n".join(lines), encoding="utf-8")
    return out_md
