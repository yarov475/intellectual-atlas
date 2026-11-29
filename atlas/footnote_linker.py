import json
from pathlib import Path
import sqlite3
import xml.etree.ElementTree as ET
import zipfile
from docx import Document
from docx.oxml.ns import qn
import re


from atlas.config import BASE_DIR


def ensure_footnotes_column(conn: sqlite3.Connection) -> None:
    cols = [r["name"] for r in conn.execute("PRAGMA table_info(text_blocks)").fetchall()]
    if "footnotes_json" not in cols:
        conn.execute("ALTER TABLE text_blocks ADD COLUMN footnotes_json TEXT DEFAULT '[]'")
        conn.commit()


def _read_docx_footnotes_map(docx_path: Path) -> dict[str, str]:
    """Читает word/footnotes.xml из архива .docx и возвращает словарь {id_сноски: текст_сноски}."""
    notes: dict[str, str] = {}
    try:
        with zipfile.ZipFile(docx_path, "r") as zf:
            if "word/footnotes.xml" not in zf.namelist():
                return notes
            xml_bytes = zf.read("word/footnotes.xml")
        root = ET.fromstring(xml_bytes)
        ns = {"w": "http://openxmlformats.org"}
        for fn in root.findall("w:footnote", ns):
            fn_id = fn.attrib.get(f"{{{ns['w']}}}id", "")
            fn_type = fn.attrib.get(f"{{{ns['w']}}}type", "")
            if fn_type in ("separator", "continuationSeparator") or not fn_id:
                continue
            texts = [t.text for t in fn.findall(".//w:t", ns) if t.text]
            full_note = "".join(texts).strip()
            if full_note:
                notes[fn_id] = full_note
    except Exception:
        pass
    return notes

def backfill_docx_footnotes_to_blocks(conn: sqlite3.Connection) -> int:
    """
    Привязывает готовые сноски и ГОСТ-ссылки из таблицы citations напрямую к text_blocks.footnotes_json
    по совпадению file_id и контекстного фрагмента (context_snippet).
    """
    ensure_footnotes_column(conn)
    cits = conn.execute(
        """
        SELECT id, file_id, quote_text, full_gost_ref, context_snippet
        FROM citations
        WHERE citation_type = 'footnote' AND quote_text != ''
        """
    ).fetchall()

    by_file: dict[int, list[sqlite3.Row]] = {}
    for c in cits:
        by_file.setdefault(c["file_id"], []).append(c)

    updated_blocks = 0
    for fid, file_cits in by_file.items():
        blocks = conn.execute(
            "SELECT id, content FROM text_blocks WHERE file_id = ?",
            (fid,),
        ).fetchall()
        if not blocks:
            continue

        for b in blocks:
            b_norm = re.sub(r"\s+", " ", b["content"]).strip().lower()
            matched_items: list[dict] = []
            for c in file_cits:
                ctx_norm = re.sub(r"\s+", " ", (c["context_snippet"] or "")).strip().lower()
                # Проверяем точное вхождение фрагмента контекста или пересечение слов
                if ctx_norm and (ctx_norm[:50] in b_norm or b_norm[:50] in ctx_norm):
                    matched_items.append(
                        {
                            "id": str(c["id"]),
                            "text": (c["quote_text"] or "").strip(),
                            "gost": (c["full_gost_ref"] or "").strip(),
                        }
                    )
                else:
                    c_words = set(re.findall(r"[а-яёa-z]{5,}", ctx_norm))
                    b_words = set(re.findall(r"[а-яёa-z]{5,}", b_norm))
                    if len(c_words) >= 3 and len(c_words & b_words) >= 3:
                        matched_items.append(
                            {
                                "id": str(c["id"]),
                                "text": (c["quote_text"] or "").strip(),
                                "gost": (c["full_gost_ref"] or "").strip(),
                            }
                        )

            if matched_items:
                # Убираем дубли по тексту сноски
                seen: set[str] = set()
                unique_items: list[dict] = []
                for it in matched_items:
                    if it["text"] not in seen:
                        seen.add(it["text"])
                        unique_items.append(it)
                conn.execute(
                    "UPDATE text_blocks SET footnotes_json = ? WHERE id = ?",
                    (json.dumps(unique_items, ensure_ascii=False), b["id"]),
                )
                updated_blocks += 1

    conn.commit()
    return updated_blocks
