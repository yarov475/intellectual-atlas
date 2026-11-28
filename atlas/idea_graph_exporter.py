import json
import re
import sqlite3
from pathlib import Path
import numpy as np

from atlas.config import BASE_DIR, EMBEDDINGS_DIR

OBSIDIAN_DIR = BASE_DIR / "exports" / "obsidian"
IDEAS_DIR = OBSIDIAN_DIR / "Идеи"


def _safe_note_name(idea_id: int, title: str) -> str:
    clean = re.sub(r'[<>:"/\\|?*#\[\]]', "", title).strip()
    return f"IDEA-{idea_id:04d} — {clean[:75]}"


def export_ideas_graph_to_obsidian(conn: sqlite3.Connection, top_links: int = 5, min_sim: float = 0.72) -> int:
    IDEAS_DIR.mkdir(parents=True, exist_ok=True)

    rows = conn.execute(
        """
        SELECT ei.id, ei.block_id, ei.file_id, ei.idea_title, ei.thesis, ei.key_concepts_json, ei.idea_type,
               tb.locator, tb.section_title, tb.content,
               f.file_name, dc.genre
        FROM extracted_ideas ei
        JOIN text_blocks tb ON ei.block_id = tb.id
        JOIN files f ON ei.file_id = f.id
        LEFT JOIN document_classifications dc ON f.id = dc.file_id
        ORDER BY ei.id
        """
    ).fetchall()

    if not rows:
        print("[INFO] В базе пока нет извлечённых идей для экспорта.")
        return 0

    # Загружаем векторы блоков, связанных с идеями, чтобы построить граф смысловых связей
    valid_rows = []
    vectors = []
    for r in rows:
        vec_file = EMBEDDINGS_DIR / f"block_{r['block_id']}.npy"
        if vec_file.exists():
            valid_rows.append(r)
            vectors.append(np.load(vec_file))

    sim_matrix = None
    if len(vectors) > 1:
        mat = np.vstack(vectors)
        sim_matrix = mat @ mat.T

    note_names = {r["id"]: _safe_note_name(r["id"], r["idea_title"]) for r in valid_rows}
    ideas_by_doc: dict[str, list[str]] = {}

    for idx, r in enumerate(valid_rows):
        note_title = note_names[r["id"]]
        concepts = json.loads(r["key_concepts_json"])
        doc_stem = Path(r["file_name"]).stem[:85].strip()
        genre = r["genre"] or "Без_жанра"

        # Находим семантически близкие идеи из других блоков/документов
        related_links: list[str] = []
        if sim_matrix is not None:
            scores = sim_matrix[idx]
            neighbor_indices = np.argsort(-scores)
            for n_idx in neighbor_indices:
                if n_idx == idx:
                    continue
                score = float(scores[n_idx])
                if score < min_sim:
                    break
                target_r = valid_rows[int(n_idx)]
                target_note = note_names[target_r["id"]]
                related_links.append(f"- [[{target_note}]] _(сходство: {score:.2f}, источник: {target_r['file_name'][:40]})_")
                if len(related_links) >= top_links:
                    break

        concepts_yaml = ", ".join(f'"{c}"' for c in concepts)
        md_content = f"""---
type: "idea"
idea_type: "{r['idea_type']}"
concepts: [{concepts_yaml}]
tags: [{concepts_yaml}]
source_doc: "{doc_stem}"
---

# {r['idea_title']}

## Суть тезиса
{r['thesis']}

## Источник в архиве
- **Документ:** [[{genre}/{doc_stem}|{r['file_name']}]]
- **Раздел и место:** {r['section_title']} ({r['locator']})
- **Ключевые понятия:** {", ".join(concepts) if concepts else "—"}

## Связанные идеи в архиве (Граф связей)
{chr(10).join(related_links) if related_links else "_Пока не найдено близких идей выше порога 0.72 — появятся по мере обработки новых блоков._"}

## Исходный фрагмент текста
> {r['content']}
"""
        (IDEAS_DIR / f"{note_title}.md").write_text(md_content, encoding="utf-8")
        ideas_by_doc.setdefault(f"{genre}/{doc_stem}.md", []).append(f"- [[Идеи/{note_title}|{r['idea_title']}]] — {r['thesis']}")

    # Дописываем список извлечённых идей прямо в карточки исходных документов
    for rel_doc_md, idea_lines in ideas_by_doc.items():
        doc_md_path = OBSIDIAN_DIR / rel_doc_md
        if not doc_md_path.exists():
            continue
        existing_text = doc_md_path.read_text(encoding="utf-8")
        marker = "\n## Извлечённые идеи и тезисы\n"
        base_text = existing_text.split(marker)[0]
        updated_text = base_text + marker + "\n".join(idea_lines) + "\n"
        doc_md_path.write_text(updated_text, encoding="utf-8")

    return len(valid_rows)
