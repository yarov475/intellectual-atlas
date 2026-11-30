import argparse
from pathlib import Path
from atlas.citation_scanner import scan_all_citations, write_citations_report
from atlas.db import get_connection
from atlas.text_extractor import extract_all_documents

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="INTELLECTUAL ATLAS — извлечение цитат, сносок и ГОСТ")
    parser.add_argument(
        "--path",
        type=str,
        default="",
        help="Путь к конкретному файлу или папке для сканирования цитат (по умолчанию — весь раздел mine)",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        help="Сканировать вообще все файлы в базе (включая candidates и внешние книги)",
    )
    args = parser.parse_args()

    target = Path(args.path) if args.path else None

    with get_connection() as conn:
        extract_all_documents(conn)
        stats = scan_all_citations(conn, only_mine=not args.all, target_path=target)
        report = write_citations_report(conn, stats)

    print(f"[OK] Сканирование цитат завершено: {stats}")
    print(f"[OK] Отчёт с привязкой к оригиналам: {report}")
