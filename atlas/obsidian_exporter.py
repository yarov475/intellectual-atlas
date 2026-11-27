import datetime
import json
import os
import sqlite3
from pathlib import Path
from urllib.parse import quote

from atlas.ai_classifier import classify_document_with_ai
from atlas.config import BASE_DIR
from atlas.db import log_audit
from atlas.metadata_parser import extract_academic_meta, read_full_text_fast

OBSIDIAN_EXPORT_DIR = BASE_DIR / "exports" / "obsidian"


def init_classification_table(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS document_classifications (
            file_id INTEGER PRIMARY KEY,
            genre TEXT NOT NULL,
            topics_json TEXT NOT NULL,
            keywords_json TEXT NOT NULL,
            extracted_abstract TEXT,
            ai_summary TEXT,
            char_count INTEGER NOT NULL,
            classified_at TEXT NOT NULL,
            FOREIGN KEY(file_id) REFERENCES files(id)
        );
        """
    )
    conn.commit()


def _yaml_escape(val: str) -> str:
    return val.replace('"', '\\"').replace("\n", " ").strip()


def export_card_to_obsidian(
    rel_path: str,
    file_name: str,
    modified_at: str,
    genre: str,
    topics: list[str],
    keywords: list[str],
    extracted_abstract: str,
    ai_summary: str,
    char_count: int,
    create_symlink: bool = True,
) -> Path:
    genre_dir = OBSIDIAN_EXPORT_DIR / genre
    genre_dir.mkdir(parents=True, exist_ok=True)

    abs_original = (BASE_DIR / rel_path).resolve()
    file_uri = "file:///" + quote(str(abs_original).replace("\\", "/"), safe=":/")

    stem_clean = Path(file_name).stem[:85].strip()
    md_path = genre_dir / f"{stem_clean}.md"

    # Опционально создаём символическую ссылку на оригинал в подпапке _originals
    symlink_line = ""
    if create_symlink and abs_original.exists():
        sym_dir = genre_dir / "_originals"
        sym_dir.mkdir(parents=True, exist_ok=True)
        sym_path = sym_dir / abs_original.name
        if not sym_path.exists():
            try:
                os.symlink(abs_original, sym_path)
            except OSError:
                # На Windows без режима разработчика/прав админа симлинки могут быть запрещены — не падаем
                pass
        if sym_path.exists():
            symlink_line = f"- **Локальный симлинк:** [[_originals/{abs_original.name}]]\n"

    tags_yaml = ", ".join(f'"{_yaml_escape(t)}"' for t in (topics + keywords))
    topics_yaml = ", ".join(f'"{_yaml_escape(t)}"' for t in topics)
    kw_yaml = ", ".join(f'"{_yaml_escape(k)}"' for k in keywords)

    content = f"""---
genre: "{genre}"
topics: [{topics_yaml}]
keywords: [{kw_yaml}]
tags: [{tags_yaml}]
char_count: {char_count}
modified_at: "{modified_at}"
source_rel_path: "{_yaml_escape(rel_path)}"
---

# {Path(file_name).stem}

## Метаданные источника
- **Жанр / раздел:** `{genre}`
- **Объём:** {char_count:,} символов
- **Дата изменения файла:** {modified_at}
- **Открыть оригинал (со сносками):** [Открыть документ]({file_uri})
{symlink_line}
## Аннотация (из текста документа)
{extracted_abstract if extracted_abstract else "_Явный блок аннотации в начале текста не обнаружен._"}

## Выжимка ИИ (локальная модель)
{ai_summary if ai_summary else "_Нет описания._"}

## Ключевые слова и темы
- **Темы:** {", ".join(topics) if topics else "—"}
- **Ключевые слова:** {", ".join(keywords) if keywords else "—"}
"""
    md_path.write_text(content, encoding="utf-8")
    return md_path


def classify_and_export_mine(conn: sqlite3.Connection, only_mine: bool = True) -> int:
    init_classification_table(conn)

    query = """
        SELECT f.id, f.rel_path, f.file_name, f.modified_at
        FROM files f
        LEFT JOIN document_classifications dc ON f.id = dc.file_id
        WHERE dc.file_id IS NULL
          AND f.extension IN ('.docx', '.pdf', '.txt', '.md')
    """
    if only_mine:
        query += " AND f.rel_path LIKE '%harvested\\mine\\%'"

    rows = conn.execute(query).fetchall()
    if not rows:
        print("[INFO] Все подходящие документы уже классифицированы и экспортированы.")
        return 0

    print(f"[INFO] К классификации и экспорту в Obsidian: {len(rows)} документов...")
    now = datetime.datetime.now().isoformat(timespec="seconds")
    processed = 0

    for idx, r in enumerate(rows, 1):
        abs_path = BASE_DIR / r["rel_path"]
        if not abs_path.exists():
            continue

        full_text = read_full_text_fast(abs_path)
        char_count = len(full_text)
        if char_count < 150:
            continue

        meta = extract_academic_meta(full_text)
        try:
            ai_res = classify_document_with_ai(
                file_name=r["file_name"],
                char_count=char_count,
                text_sample=full_text,
                extracted_abstract=meta["extracted_abstract"],
                extracted_keywords=meta["extracted_keywords"],
            )
        except Exception as exc:
            print(f"  [WARN] Ошибка ИИ на файле {r['file_name']}: {exc}")
            continue

        conn.execute(
            """
            INSERT OR REPLACE INTO document_classifications
            (file_id, genre, topics_json, keywords_json, extracted_abstract, ai_summary, char_count, classified_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                r["id"],
                ai_res["genre"],
                json.dumps(ai_res["topics"], ensure_ascii=False),
                json.dumps(ai_res["keywords"], ensure_ascii=False),
                meta["extracted_abstract"],
                ai_res["summary"],
                char_count,
                now,
            ),
        )

        export_card_to_obsidian(
            rel_path=r["rel_path"],
            file_name=r["file_name"],
            modified_at=r["modified_at"] or "",
            genre=ai_res["genre"],
            topics=ai_res["topics"],
            keywords=ai_res["keywords"],
            extracted_abstract=meta["extracted_abstract"],
            ai_summary=ai_res["summary"],
            char_count=char_count,
            create_symlink=True,
        )
        processed += 1

        if idx % 10 == 0 or idx == len(rows):
            conn.commit()
            print(f"  -> обработано {idx}/{len(rows)} (последний: [{ai_res['genre']}] {r['file_name'][:45]})")

    log_audit(conn, "AI_CLASSIFY_EXPORT", "exports/obsidian", f"Классифицировано и экспортировано: {processed}")
    conn.commit()
    return processed
