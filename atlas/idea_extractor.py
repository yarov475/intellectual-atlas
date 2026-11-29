import datetime
import json
import sqlite3
import requests
from atlas.db import log_audit
from atlas.config import LLM_MODEL

OLLAMA_GENERATE_URL = "http://localhost:11434/api/generate"

IDEA_MODEL = LLM_MODEL


def init_ideas_table(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS extracted_ideas (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            block_id INTEGER UNIQUE NOT NULL,
            file_id INTEGER NOT NULL,
            idea_title TEXT NOT NULL,
            thesis TEXT NOT NULL,
            key_concepts_json TEXT NOT NULL,
            idea_type TEXT NOT NULL,
            extracted_at TEXT NOT NULL,
            FOREIGN KEY(block_id) REFERENCES text_blocks(id),
            FOREIGN KEY(file_id) REFERENCES files(id)
        );

        CREATE INDEX IF NOT EXISTS idx_ideas_file ON extracted_ideas(file_id);
        """
    )
    conn.commit()

def _extract_idea_from_block(content: str, section_title: str) -> dict | None:
    clean_content = (
        content[:2200]
        .encode("utf-8", errors="ignore")
        .decode("utf-8", errors="ignore")
    )

    prompt = f"""Ты — научный аналитик. Извлеки из фрагмента текста ОДНУ главную авторскую идею или научный тезис.
Если фрагмент носит чисто технический/формальный характер (оглавление, список литературы, общие вводные слова без конкретной мысли), верни {{"has_idea": false}}.

Раздел документа: {section_title}
Текст фрагмента:
---
{clean_content}
---

Верни строго JSON без пояснений:
{{
  "has_idea": true,
  "idea_title": "Короткий точный заголовок тезиса (3-7 слов)",
  "thesis": "Суть идеи автора в 1-2 чётких научных предложениях без воды",
  "concepts": ["понятие 1", "понятие 2", "понятие 3"],
  "idea_type": "концепция | аргумент | наблюдение | методология"
}}"""

    resp = requests.post(
        OLLAMA_GENERATE_URL,
        json={
            "model": IDEA_MODEL,
            "prompt": prompt,
            "format": "json",
            "stream": False,
            "options": {"temperature": 0.1, "num_ctx": 4096},
        },
        timeout=90,
    )
    resp.raise_for_status()
    data = json.loads(resp.json().get("response", "{}"))
    if not data.get("has_idea"):
        return None

    title = str(data.get("idea_title", "")).strip()
    thesis = str(data.get("thesis", "")).strip()
    if len(title) < 5 or len(thesis) < 20:
        return None

    concepts = [str(c).strip() for c in data.get("concepts", []) if str(c).strip()][:5]
    i_type = str(data.get("idea_type", "тезис")).strip()

    return {
        "title": title[:110],
        "thesis": thesis,
        "concepts": concepts,
        "type": i_type,
    }

def extract_ideas_from_unique_blocks(
    conn: sqlite3.Connection,
    limit: int = 100,
    only_mine: bool = True,
) -> int:
    init_ideas_table(conn)

    query = """
        SELECT tb.id, tb.file_id, tb.section_title, tb.content, f.file_name
        FROM text_blocks tb
        JOIN files f ON tb.file_id = f.id
        LEFT JOIN extracted_ideas ei ON tb.id = ei.block_id
        WHERE ei.id IS NULL
          AND tb.status = 'unique'
          AND tb.char_count >= 220
    """
    if only_mine:
        query += " AND (f.rel_path LIKE '%harvested\\mine\\%' OR f.source_container IN ('originals', 'media_archive'))"
    query += " ORDER BY CASE WHEN f.source_container = 'media_archive' THEN 0 ELSE 1 END, tb.id LIMIT ?"



    blocks = conn.execute(query, (limit,)).fetchall()
    if not blocks:
        print("[INFO] Новых уникальных блоков для извлечения идей не найдено.")
        return 0

    print(f"[INFO] Анализ уникальных фрагментов на идеи: {len(blocks)} блоков...")
    now = datetime.datetime.now().isoformat(timespec="seconds")
    saved = 0

    for idx, b in enumerate(blocks, 1):
        try:
            idea = _extract_idea_from_block(b["content"], b["section_title"] or "")
        except Exception as exc:
            print(f"  [WARN] Ошибка на блоке {b['id']}: {exc}")
            continue

        if idea:
            conn.execute(
                """
                INSERT OR IGNORE INTO extracted_ideas
                (block_id, file_id, idea_title, thesis, key_concepts_json, idea_type, extracted_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    b["id"],
                    b["file_id"],
                    idea["title"],
                    idea["thesis"],
                    json.dumps(idea["concepts"], ensure_ascii=False),
                    idea["type"],
                    now,
                ),
            )
            saved += 1

        if idx % 15 == 0 or idx == len(blocks):
            conn.commit()
            print(f"  -> проверено {idx}/{len(blocks)}, выделено идей: {saved}")

    log_audit(conn, "IDEAS_EXTRACTED", "extracted_ideas", f"Извлечено новых идей: {saved}")
    conn.commit()
    return saved
