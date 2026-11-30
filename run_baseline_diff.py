import argparse
from atlas.baseline_diff import (
    compute_diff_against_baseline,
    export_baseline_diff_reports,
    set_baseline_document,
)
from atlas.db import get_connection

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="INTELLECTUAL ATLAS — сравнение архива с эталонной диссертацией")
    parser.add_argument(
        "--baseline",
        type=str,
        default="116a45a3",
        help="Часть имени или хэша эталонного файла диссертации (по умолчанию 116a45a3)",
    )
    parser.add_argument(
        "--threshold",
        type=float,
        default=0.72,
        help="Порог сходства с диссертацией: всё что ниже — считается новым материалом для монографии (по умолчанию 0.72)",
    )
    args = parser.parse_args()

    with get_connection() as conn:
        base_row = set_baseline_document(conn, args.baseline)
        if not base_row:
            print(f"[ERR] Не найден файл по шаблону: {args.baseline}")
            raise SystemExit(1)

        print(f"[INFO] Эталонная диссертация зафиксирована: {base_row['file_name']}")
        diff_data = compute_diff_against_baseline(conn, novelty_threshold=args.threshold)
        report_file, obs_dir = export_baseline_diff_reports(diff_data)

    print(f"[OK] Проверено блоков: {diff_data['checked_other_blocks']}")
    print(f"[OK] Найдено фрагментов вне диссертации: {diff_data['novel_count']}")
    print(f"[OK] Сводный отчёт: {report_file}")
    print(f"[OK] Карточки для монографии в Obsidian: {obs_dir}")
