from atlas.db import get_connection
from atlas.obsidian_exporter import classify_and_export_mine

if __name__ == "__main__":
    with get_connection() as conn:
        count = classify_and_export_mine(conn, only_mine=True)
    print(f"[OK] Экспорт в Obsidian завершён. Создано карточек: {count}")
