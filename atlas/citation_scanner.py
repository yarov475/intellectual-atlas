import datetime
import re
import sqlite3
from pathlib import Path

from atlas.bib_matcher import extract_bibliography_from_paragraphs, match_short_ref_to_gost
from atlas.config import BASE_DIR, REPORTS_DIR
from atlas.db import log_audit
from atlas.doc_inspector import compute_file_sha256
from atlas.docx_footnote_parser import parse_docx_with_footnotes
from atlas.quote_regex_parser import find_article_quotes_and_refs

TAM_ZHE_PATTERN = re.compile(r"^(?:там\s*же|ibid\.?)\b", flags=re.IGNORECASE)


def init_citations_table(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS bibliography_entries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            file_id INTEGER NOT NULL,
            entry_index INTEGER NOT NULL,
            full_gost_ref TEXT NOT NULL,
            author_key TEXT,
            FOREIGN KEY(file_id) REFERENCES files(id)
        );

        CREATE INDEX IF NOT EXISTS idx_bib_file ON bibliography_entries(file_id);

        CREATE TABLE IF NOT EXISTS citations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            file_id INTEGER NOT NULL,
            citation_type TEXT NOT NULL,
            locator TEXT NOT NULL,
            quote_text TEXT NOT NULL,
            short_ref TEXT,
            full_gost_ref TEXT,
            context_snippet TEXT,
            extracted_at TEXT NOT NULL,
            FOREIGN KEY(file_id) REFERENCES files(id)
        );

        CREATE INDEX IF NOT EXISTS idx_citations_file ON citations(file_id);
        CREATE INDEX IF NOT EXISTS idx_citations_type ON citations(citation_type);
        """
    )
    conn.commit()


def _save_bib_entries(
    conn: sqlite3.Connection,
    file_id: int,
    bib_entries: list[tuple[int, str, str]],
) -> int:
    for entry_idx, full_ref, a_key in bib_entries:
        conn.execute(
            "INSERT INTO bibliography_entries (file_id, entry_index, full_gost_ref, author_key) VALUES (?, ?, ?, ?)",
            (file_id, entry_idx, full_ref, a_key),
        )
    return len(bib_entries)


def _resolve_target_files(
    conn: sqlite3.Connection,
    only_mine: bool,
    target_path: Path | None,
    now: str,
) -> list[sqlite3.Row]:
    if target_path is not None:
        resolved = target_path.resolve()
        if resolved.is_file():
            try:
                rel = str(resolved.relative_to(BASE_DIR))
                files = conn.execute(
                    "SELECT id, rel_path, file_name, extension FROM files WHERE rel_path = ?",
                    (rel,),
                ).fetchall()
            except ValueError:
                files = []

            if not files and resolved.exists():
                sha = compute_file_sha256(resolved)
                rel_custom = str(resolved)
                conn.execute(
                    """
                    INSERT OR IGNORE INTO files
                    (rel_path, file_name, extension, size_bytes, sha256, source_container, normalized_stem, first_seen_at, last_seen_at)
                    VALUES (?, ?, ?, ?, ?, 'custom_path', ?, ?, ?)
                    """,
                    (
                        rel_custom,
                        resolved.name,
                        resolved.suffix.lower(),
                        resolved.stat().st_size,
                        sha,
                        resolved.stem.lower(),
                        now,
                        now,
                    ),
                )
                conn.commit()
                files = conn.execute(
                    "SELECT id, rel_path, file_name, extension FROM files WHERE rel_path = ?",
                    (rel_custom,),
                ).fetchall()
            return files

        if resolved.is_dir():
            try:
                rel_dir = str(resolved.relative_to(BASE_DIR))
                return conn.execute(
                    "SELECT id, rel_path, file_name, extension FROM files WHERE extension IN ('.docx', '.pdf', '.txt', '.md') AND rel_path LIKE ?",
                    (f"{rel_dir}%",),
                ).fetchall()
            except ValueError:
                return []
        return []

    query = "SELECT id, rel_path, file_name, extension FROM files WHERE extension IN ('.docx', '.pdf', '.txt', '.md')"
    if only_mine:
        query += " AND (rel_path LIKE '%harvested\\mine\\%' OR source_container = 'originals')"
    return conn.execute(query).fetchall()


def scan_all_citations(
    conn: sqlite3.Connection,
    only_mine: bool = True,
    target_path: Path | None = None,
) -> dict[str, int]:
    init_citations_table(conn)
    now = datetime.datetime.now().isoformat(timespec="seconds")

    files = _resolve_target_files(conn, only_mine, target_path, now)
    file_ids = [f["id"] for f in files]
    if file_ids:
        placeholders = ",".join("?" for _ in file_ids)
        conn.execute(f"DELETE FROM citations WHERE file_id IN ({placeholders})", file_ids)
        conn.execute(f"DELETE FROM bibliography_entries WHERE file_id IN ({placeholders})", file_ids)

    stats = {
        "files": len(files),
        "bib_entries": 0,
        "footnote": 0,
        "matched_gost": 0,
        "direct_quote": 0,
        "inline_ref": 0,
    }

    for f in files:
        file_id = f["id"]
        raw_rel = Path(f["rel_path"])
        abs_path = raw_rel if raw_rel.is_absolute() else (BASE_DIR / raw_rel)
        bib_entries: list[tuple[int, str, str]] = []

        if f["extension"] == ".docx" and abs_path.exists():
            paragraphs, linked_footnotes = parse_docx_with_footnotes(abs_path)
            bib_entries = extract_bibliography_from_paragraphs(paragraphs)
            stats["bib_entries"] += _save_bib_entries(conn, file_id, bib_entries)

            last_gost_match = ""
            for item in linked_footnotes:
                fn_clean = item["fn_text"].strip()
                if TAM_ZHE_PATTERN.match(fn_clean):
                    gost_match = f"{last_gost_match} [через «Там же»]" if last_gost_match else ""
                else:
                    gost_match = str(match_short_ref_to_gost(fn_clean, bib_entries) or "")
                    if gost_match:
                        last_gost_match = gost_match

                if gost_match:
                    stats["matched_gost"] += 1

                q_or_claim = item["quote_text"] if item["quote_text"] else item["context"][:350]
                conn.execute(
                    """
                    INSERT INTO citations (file_id, citation_type, locator, quote_text, short_ref, full_gost_ref, context_snippet, extracted_at)
                    VALUES (?, 'footnote', ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        file_id,
                        f"абз. {item['para_idx']}, сноска №{item['fn_id']}",
                        q_or_claim,
                        item["fn_text"],
                        gost_match,
                        item["context"][:400],
                        now,
                    ),
                )
                stats["footnote"] += 1

        blocks = conn.execute(
            "SELECT locator, section_title, content FROM text_blocks WHERE file_id = ? ORDER BY block_index",
            (file_id,),
        ).fetchall()

        if not bib_entries and blocks:
            bib_entries = extract_bibliography_from_paragraphs([b["content"] for b in blocks])
            stats["bib_entries"] += _save_bib_entries(conn, file_id, bib_entries)

        for b in blocks:
            loc = f"{b['locator']} ({b['section_title']})"
            for c_type, q_text, s_ref in find_article_quotes_and_refs(b["content"]):
                gost_match = str(match_short_ref_to_gost(s_ref, bib_entries) or "")
                if gost_match:
                    stats["matched_gost"] += 1
                conn.execute(
                    """
                    INSERT INTO citations (file_id, citation_type, locator, quote_text, short_ref, full_gost_ref, context_snippet, extracted_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (file_id, c_type, loc, q_text, s_ref, gost_match, b["content"][:400], now),
                )
                stats[c_type] += 1

    log_audit(conn, "CITATIONS_SCANNED", str(target_path or "mine"), str(stats))
    conn.commit()
    return stats


def write_citations_report(conn: sqlite3.Connection, stats: dict[str, int]) -> Path:
    report_path = REPORTS_DIR / "citations_report.md"
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    rows = conn.execute(
        """
        SELECT c.citation_type, c.locator, c.quote_text, c.short_ref, c.full_gost_ref, f.file_name, f.rel_path, f.sha256
        FROM citations c
        JOIN files f ON c.file_id = f.id
        WHERE c.citation_type = 'footnote'
        ORDER BY f.file_name, c.id
        LIMIT 300
        """
    ).fetchall()

    lines = [
        "# INTELLECTUAL ATLAS 1.0 — Реестр цитат, подстрочных сносок и источников по ГОСТ",
        "",
        f"**Дата формирования:** {now}",
        f"**Проверено документов:** {stats['files']}",
        f"**Извлечено записей из списков литературы (ГОСТ):** {stats['bib_entries']}",
        f"**Подстрочных сносок (с привязкой к абзацу):** {stats['footnote']}",
        f"**Прямых цитат в кавычках:** {stats['direct_quote']}",
        f"**Успешно сопоставлено с полным ГОСТ:** {stats['matched_gost']}",
        "",
        "---",
        "",
    ]

    for r in rows:
        lines.append(f"### `{r['file_name']}` — {r['locator']} (`{r['citation_type']}`)")
        lines.append(f"- **Оригинал:** `{r['rel_path']}` (SHA: `{r['sha256'][:8]}`)")
        if r["short_ref"]:
            lines.append(f"- **Краткая сноска / ссылка:** {r['short_ref']}")
        if r["full_gost_ref"]:
            lines.append(f"- **Полный источник (ГОСТ):** {r['full_gost_ref']}")
        else:

            lines.append("- **Полный источник (ГОСТ):** _не сопоставлено автоматически (проверить в списке литературы оригинала)_")
        lines.append(f"> {r['quote_text']}")
        lines.append("")

    report_path.write_text("\n".join(lines), encoding="utf-8")
    return report_path
