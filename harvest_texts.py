from pathlib import Path
from atlas.harvester import run_harvest
import scaner

if __name__ == "__main__":
    # Укажите вручную нужные папки или диски.
    # Если оставить список пустым ([]), харвестер автоматически обойдёт ВСЕ диски ПК.
    MANUAL_PATHS = [
        Path(r"D:\Архив_диссертации"),
        Path.home() / "Desktop",
        Path.home() / "Documents",
    ]

    AUTHOR_MARKERS = [
        "Ярочкин",
        "Yarochkin",
    ]

    TOPIC_MARKERS = [
        "музыкальная инструменталистика",
        "антропология музыки",
        "бубен",
        "бубнов",
        "документы"
    ]

    run_harvest(
        paths=MANUAL_PATHS,
        author_markers=AUTHOR_MARKERS,
        topic_markers=TOPIC_MARKERS,
        include_archives=True,
        dry_run=False,
    )

    print("\n[2/2] Обновление каталога archive.db и отчёта...")
    scaner.main()
