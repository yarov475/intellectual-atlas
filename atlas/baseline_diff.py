import datetime
import sqlite3
from pathlib import Path
import numpy as np

from atlas.config import BASE_DIR, EMBEDDINGS_DIR, REPORTS_DIR
from atlas.db import log_audit

MONOGRAPH_EXPORT_DIR = BASE_DIR / "exports" / "obsidian" / "Для_монографии"


def init_baseline_column(conn: sqlite3.Connection) -> None:
    cols = [row["name"] for row in conn.execute("PRAGMA table_info(files)").fetchall()]
    if "is_baseline" not in cols:
        conn.execute("ALTER TABLE files ADD COLUMN is_baseline INTEGER NOT NULL DEFAULT 0")
        conn.commit()


def set_baseline_document(conn: sqlite3.Connection, name_pattern: str) -> sqlite3.Row | None:
    """Помечает выбранный файл как эталонную диссертацию (is_baseline = 1)."""
    init_baseline_column(conn)
    row = conn.execute(
        """
        SELECT id, file_name, rel_path
        FROM files
        WHERE (file_name LIKE ? OR rel_path LIKE ?)
          AND extension IN ('.docx', '.pdf', '.txt', '.md')
        ORDER BY size_bytes DESC
        LIMIT 1
        """,
        (f"%{name_pattern}%", f"%{name_pattern}%"),
    ).fetchone()

    if not row:
        return None

    conn.execute("UPDATE files SET is_baseline = 0")
    conn.execute("UPDATE files SET is_baseline = 1 WHERE id = ?", (row["id"],))
    log_audit(conn, "BASELINE_SET", row["rel_path"], f"Эталонная диссертация: {row['file_name']}")
    conn.commit()
    return row


def compute_diff_against_baseline(
    conn: sqlite3.Connection,
    novelty_threshold: float = 0.72,
    min_chars: int = 240,
) -> dict:
    """
    Сравнивает все ваши документы (mine) с эталонной диссертацией.
    Возвращает фрагменты, максимальное сходство которых с диссертацией ниже novelty_threshold.
    """
    baseline = conn.execute("SELECT id, file_name, rel_path FROM files WHERE is_baseline = 1 LIMIT 1").fetchone()
    if not baseline:
        raise RuntimeError("Эталонный файл диссертации не задан. Передайте --baseline.")

    base_id = baseline["id"]
    base_blocks = conn.execute(
        "SELECT id FROM text_blocks WHERE file_id = ? ORDER BY block_index",
        (base_id,),
    ).fetchall()

    base_vecs = []
    for b in base_blocks:
        vf = EMBEDDINGS_DIR / f"block_{b['id']}.npy"
        if vf.exists():
            base_vecs.append(np.load(vf))

    if not base_vecs:
        raise RuntimeError("Для эталонной диссертации не найдены векторы в index/embeddings. Запустите run_text_pipeline.py.")

    base_matrix = np.vstack(base_vecs)  # (M, 1024)

    # Берём все остальные подтверждённые ваши файлы (исключая саму диссертацию и её точные копии)
    other_blocks = conn.execute(
        """
        SELECT tb.id, tb.file_id, tb.locator, tb.section_title, tb.content, tb.char_count,
               f.file_name, f.rel_path, f.modified_at
        FROM text_blocks tb
        JOIN files f ON tb.file_id = f.id
        WHERE f.id != ?
          AND f.rel_path LIKE '%harvested\\mine\\%'
          AND tb.char_count >= ?
          AND tb.status != 'duplicate'
        ORDER BY f.file_name, tb.block_index
        """,
        (base_id, min_chars),
    ).fetchall()

    novel_items: list[dict] = []
    checked = 0

    for b in other_blocks:
        vf = EMBEDDINGS_DIR / f"block_{b['id']}.npy"
        if not vf.exists():
            continue
        checked += 1
        vec = np.load(vf)
        sims = base_matrix @ vec
        max_sim = float(sims.max())

        if max_sim < novelty_threshold:
            novel_items.append(
                {
                    "block_id": b["id"],
                    "file_name": b["file_name"],
                    "rel_path": b["rel_path"],
                    "modified_at": b["modified_at"] or "",
                    "locator": b["locator"],
                    "section_title": b["section_title"] or "",
                    "content": b["content"],
                    "sim_to_dissertation": round(max_sim, 3),
                }
            )

    return {
        "baseline_name": baseline["file_name"],
        "baseline_blocks": len(base_vecs),
        "checked_other_blocks": checked,
        "novel_count": len(novel_items),
        "items": novel_items,
    }


def export_baseline_diff_reports(diff_data: dict) -> tuple[Path, Path]:
    report_path = REPORTS_DIR / "monograph_candidates_report.md"
    MONOGRAPH_EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    # Группируем находки по исходным документам
    by_file: dict[str, list[dict]] = {}
    for item in diff_data["items"]:
        by_file.setdefault(item["file_name"], []).append(item)

    lines = [
        "# INTELLECTUAL ATLAS 1.0 — Материалы, НЕ вошедшие в эталонную диссертацию (Фонд монографии)",
        "",
        f"**Дата формирования:** {now}",
        f"**Эталонная диссертация (Baseline):** `{diff_data['baseline_name']}` ({diff_data['baseline_blocks']} блоков)",
        f"**Проверено уникальных блоков из других ваших работ:** {diff_data['checked_other_blocks']}",
        f"**Найдено фрагментов вне диссертации:** {diff_data['novel_count']} (в {len(by_file)} документах)",
        "",
        "---",
        "",
    ]

    for fname, items in sorted(by_file.items(), key=lambda x: -len(x[1])):
        lines.append(f"## Источник: `{fname}` (новых фрагментов: {len(items)})")
        lines.append(f"- **Путь к оригиналу:** `{next(iter(items))['rel_path']}`")
        lines.append("")

        obs_lines = [
            f"# Вне диссертации: {Path(fname).stem}",
            "",
            f"- **Исходный файл:** `{fname}`",
            f"- **Эталон сравнения:** `{diff_data['baseline_name']}`",
            f"- **Количество уникальных фрагментов:** {len(items)}",
            "",
            "---",
            "",
        ]

        for it in items:
            header = f"### {it['section_title']} ({it['locator']}) — сходство с диссертацией: `{it['sim_to_dissertation']}`"
            lines.append(header)
            lines.append(f"> {it['content']}")
            lines.append("")

            obs_lines.append(header)
            obs_lines.append(f"> {it['content']}")
            obs_lines.append("")

        safe_stem = Path(fname).stem[:80].strip()
        (MONOGRAPH_EXPORT_DIR / f"{safe_stem}__вне_диссертации.md").write_text(
            "\n".join(obs_lines), encoding="utf-8"
        )

    report_path.write_text("\n".join(lines), encoding="utf-8")
    return report_path, MONOGRAPH_EXPORT_DIR
