import csv
import re
import shutil
import sqlite3
from pathlib import Path
from atlas.config import BASE_DIR, HARVEST_ROOT, REPORTS_DIR

CV_LIST_FILE = BASE_DIR / "config" / "cv_publications.txt"
AUDIT_CSV = REPORTS_DIR / "mine_audit_review.csv"


def load_cv_titles() -> list[str]:
    if not CV_LIST_FILE.exists():
        return []
    return [line.strip() for line in CV_LIST_FILE.read_text(encoding="utf-8").splitlines() if len(line.strip()) > 10]


def _matches_cv(file_name: str, head_text: str, cv_titles: list[str]) -> str:
    haystack = f"{file_name} {head_text[:600]}".lower()
    for title in cv_titles:
        words = [w for w in re.findall(r"[а-яёa-z]{5,}", title.lower())]
        if len(words) >= 3 and sum(1 for w in words if w in haystack) >= max(3, int(len(words) * 0.7)):
            return title
    return ""


def audit_mine_folder(conn: sqlite3.Connection) -> Path:
    """
    Проверяет все файлы в harvested/mine:
    - Подтверждённые (есть 'Ярочкин'/'дис' в имени или совпадение с CV) оставляет.
    - Сомнительные (где в имени чужая фамилия или нет маркера автора) выносит в отчёт mine_audit_review.csv.
    """
    mine_dir = HARVEST_ROOT / "mine"
    cv_titles = load_cv_titles()
    rows_for_review: list[list[str]] = []

    for f in sorted(mine_dir.glob("*")):
        if not f.is_file():
            continue
        fname_lower = f.name.lower()
        # Явно ваши файлы по имени
        if any(k in fname_lower for k in ("ярочкин", "yarochkin", "дис", "автореф", "отзыв")):
            continue

        # Проверяем, совпадает ли с публикациями из CV
        rel_p = str(f.relative_to(BASE_DIR))
        block = conn.execute(
            "SELECT tb.content FROM text_blocks tb JOIN files fi ON tb.file_id = fi.id WHERE fi.rel_path = ? ORDER BY tb.block_index LIMIT 1",
            (rel_p,),
        ).fetchone()
        head = block["content"] if block else ""
        cv_match = _matches_cv(f.name, head, cv_titles)
        if cv_match:
            continue

        rows_for_review.append([f.name, round(f.stat().st_size / 1024, 1), head[:180].replace("\n", " "), "KEEP_OR_MOVE"])

    with AUDIT_CSV.open("w", newline="", encoding="utf-8-sig") as csv_f:
        writer = csv.writer(csv_f, delimiter=";")
        writer.writerow(["file_name", "size_kb", "first_lines", "action (оставьте KEEP или впишите BOOK для переноса)"])
        writer.writerows(rows_for_review)

    return AUDIT_CSV


def apply_audit_decisions(conn: sqlite3.Connection) -> int:
    """
    Читает mine_audit_review.csv (независимо от разделителя Excel ';' или ','),
    переносит строки с меткой BOOK в external_or_books, а служебные бумаги (согласия/билеты) — в admin_docs,
    очищая их из таблицы extracted_ideas.
    """
    if not AUDIT_CSV.exists():
        return 0
    mine_dir = HARVEST_ROOT / "mine"
    books_dir = HARVEST_ROOT / "external_or_books"
    admin_dir = HARVEST_ROOT / "admin_docs"
    books_dir.mkdir(parents=True, exist_ok=True)
    admin_dir.mkdir(parents=True, exist_ok=True)

    moved_count = 0
    lines = AUDIT_CSV.read_text(encoding="utf-8-sig").splitlines()

    for line in lines[1:]:
        if not line.strip():
            continue
        # Имя файла всегда стоит первым до точки с запятой
        parts = line.split(";")
        fname = parts[0].strip().strip('"')
        if not fname:
            continue

        # Проверяем, есть ли в хвосте строки слово BOOK (в любом столбце после сохранения из Excel)
        tail_upper = ";".join(parts[1:]).upper()
        has_book_mark = bool(re.search(r"\bBOOK\b", tail_upper))

        # Автоматически распознаём служебные документы (согласия членов совета, билеты, протоколы)
        fname_l = fname.lower()
        is_admin = any(
            k in fname_l
            for k in ("согласие", "consent", "kvitanciya", "квитанц", "бронирован", "протокол", "договор", "направление")
        )

        target_dir = None
        if has_book_mark:
            target_dir = books_dir
        elif is_admin:
            target_dir = admin_dir

        if target_dir is not None:
            src = mine_dir / fname
            if src.exists():
                rel_old = str(src.relative_to(BASE_DIR))
                shutil.move(str(src), str(target_dir / fname))
                file_row = conn.execute("SELECT id FROM files WHERE rel_path = ?", (rel_old,)).fetchone()
                if file_row:
                    fid = file_row["id"]
                    conn.execute("DELETE FROM extracted_ideas WHERE file_id = ?", (fid,))
                    conn.execute("DELETE FROM text_blocks WHERE file_id = ?", (fid,))
                    conn.execute("DELETE FROM files WHERE id = ?", (fid,))
                moved_count += 1
                print(f"  -> перенесено в {target_dir.name}/: {fname}")

    conn.commit()
    return moved_count

