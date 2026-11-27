import datetime
from atlas.config import REPORTS_DIR
from atlas.db import get_connection, init_text_tables
from atlas.text_extractor import extract_all_documents
from atlas.vectorizer import analyze_block_similarities


def write_uniqueness_report(conn, stats: dict[str, int]) -> None:
    report_file = REPORTS_DIR / "uniqueness_report.md"
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    unique_rows = conn.execute(
        """
        SELECT f.file_name, tb.locator, tb.section_title, tb.max_similarity, tb.content
        FROM text_blocks tb
        JOIN files f ON tb.file_id = f.id
        WHERE tb.status = 'unique'
        ORDER BY f.file_name, tb.block_index
        """
    ).fetchall()

    dup_rows = conn.execute(
        """
        SELECT sl.similarity, sl.relation_type,
               fa.file_name AS file_a, ba.locator AS loc_a, ba.content AS text_a,
               fb.file_name AS file_b, bb.locator AS loc_b, bb.content AS text_b
        FROM similarity_links sl
        JOIN text_blocks ba ON sl.block_a_id = ba.id
        JOIN files fa ON ba.file_id = fa.id
        JOIN text_blocks bb ON sl.block_b_id = bb.id
        JOIN files fb ON bb.file_id = fb.id
        ORDER BY sl.similarity DESC
        LIMIT 30
        """
    ).fetchall()

    lines = [
        "# INTELLECTUAL ATLAS 1.0 — Анализ уникальности и пересечений",
        "",
        f"**Дата:** {now}",
        f"**Всего смысловых блоков:** {stats['total']}",
        f"**Уникальные фрагменты (только в одном файле):** {stats['unique']}",
        f"**Переработанные фрагменты (сходство 0.78–0.92):** {stats['revised']}",
        f"**Повторы / самоцитирование (сходство >= 0.92):** {stats['duplicate']}",
        "",
        "---",
        "",
        "## 1. Пересечения между документами (топ-30 по сходству)",
        "",
    ]

    for r in dup_rows:
        lines.append(f"### [{r['relation_type'].upper()}] Сходство: {r['similarity']:.2f}")
        lines.append(f"- **Файл A:** `{r['file_a']}` ({r['loc_a']}) — {r['text_a'][:220]}...")
        lines.append(f"- **Файл B:** `{r['file_b']}` ({r['loc_b']}) — {r['text_b'][:220]}...")
        lines.append("")

    lines.extend(["---", "", "## 2. Уникальные фрагменты (не повторяются в других файлах)", ""])
    for r in unique_rows:
        lines.append(f"- **`{r['file_name']}`** ({r['locator']}, раздел: _{r['section_title']}_, макс. сходство: {r['max_similarity']:.2f}):")
        lines.append(f"  > {r['content']}")
        lines.append("")

    report_file.write_text("\n".join(lines), encoding="utf-8")
    print(f"[OK] Отчёт уникальности сохранён: {report_file}")


def main() -> None:
    with get_connection() as conn:
        init_text_tables(conn)
        new_blocks = extract_all_documents(conn)
        print(f"[OK] Извлечено новых текстовых блоков: {new_blocks}")
        stats = analyze_block_similarities(conn)
        print(f"[OK] Статистика блоков: {stats}")
        write_uniqueness_report(conn, stats)


if __name__ == "__main__":
    main()
