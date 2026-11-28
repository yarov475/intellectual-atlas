import argparse
from atlas.author_auditor import apply_audit_decisions, audit_mine_folder
from atlas.db import get_connection
import scaner

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="INTELLECTUAL ATLAS — аудит авторства в папке mine")
    parser.add_argument("--apply", action="store_true", help="Применить пометки BOOK из отчёта mine_audit_review.csv")
    args = parser.parse_args()

    with get_connection() as conn:
        if args.apply:
            moved = apply_audit_decisions(conn)
            print(f"[OK] Перенесено чужих файлов в библиотеку и очищено из идей: {moved}")
            if moved > 0:
                scaner.main()
        else:
            report = audit_mine_folder(conn)
            print(f"[OK] Список сомнительных файлов без слова 'Ярочкин' в имени сохранён в: {report}")
            print("Откройте его в Excel/блокноте, поставьте BOOK напротив чужих статей (вроде Kuznetsova) и запустите: python audit_mine.py --apply")
