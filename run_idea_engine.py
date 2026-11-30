import argparse
from atlas.db import get_connection
from atlas.idea_extractor import extract_ideas_from_unique_blocks
from atlas.idea_graph_exporter import export_ideas_graph_to_obsidian

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="INTELLECTUAL ATLAS — извлечение идей и граф связей в Obsidian")
    parser.add_argument("--limit", type=int, default=100, help="Сколько уникальных блоков обработать за один прогон")
    args = parser.parse_args()

    with get_connection() as conn:
        new_ideas = extract_ideas_from_unique_blocks(conn, limit=args.limit, only_mine=True)
        total_cards = export_ideas_graph_to_obsidian(conn)

    print(f"[OK] Извлечено новых идей за прогон: {new_ideas}")
    print(f"[OK] Обновлено карточек идей и связей в Obsidian: {total_cards}")
