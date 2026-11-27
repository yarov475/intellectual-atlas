from pathlib import Path
from atlas.harvester import run_harvest

if __name__ == "__main__":
    ROOTS_TO_SCAN = [
        Path.home() / "Desktop",
        Path.home() / "Documents",
        Path.home() / "Downloads",
        Path("E:\\"),
        Path("D:\\"),
        Path("D:\\"),
        Path("I:\\"),
    ]

    # Маркеры вашего авторства (фамилия, инициалы, никнеймы)
    AUTHOR_MARKERS = [
        "Ярочкин",
        "Yarochkin",
    ]

    # Тематические маркеры вашей диссертации и статей (для отбора кандидатов)
    TOPIC_MARKERS = [
        "музыкальная инструменталистика",
        "антропология музыки",
        "бубен",
        "бубнов",
    ]

    # Поставьте True для пробного прогона без копирования, False — для реального сбора
    run_harvest(
        roots=ROOTS_TO_SCAN,
        author_markers=AUTHOR_MARKERS,
        topic_markers=TOPIC_MARKERS,
        dry_run=True,
    )
