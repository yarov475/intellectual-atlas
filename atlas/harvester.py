import csv
import datetime
import os
import shutil
import sqlite3
import string
from pathlib import Path

from atlas.archive_inspector import extract_archive_docs_temp, find_7z_executable
from atlas.config import (
    DB_PATH,
    HARVEST_ALLOWED_EXTS,
    HARVEST_ARCHIVE_EXTS,
    HARVEST_ROOT,
    MANIFEST_CSV,
    MIN_FILE_SIZE,
    SKIP_DIR_NAMES,
)
from atlas.doc_inspector import (
    classify_authorship,
    compute_file_sha256,
    extract_preview_and_author,
    normalize_and_hash_text,
)


def get_all_windows_drives() -> list[Path]:
    """Возвращает список всех доступных дисков в системе (C:\\, D:\\, E:\\ и др.)."""
    return [Path(f"{letter}:\\") for letter in string.ascii_uppercase if Path(f"{letter}:\\").exists()]


def _win_long_path(path: Path) -> str:
    """Преобразует путь в формат расширенной длины Windows (\\?\\) для обхода лимита в 260 символов."""
    resolved = str(path.resolve())
    if os.name == "nt" and not resolved.startswith("\\\\?\\"):
        return f"\\\\?\\{resolved}"
    return resolved


def _make_safe_filename(f_hash: str, original_name: str, max_stem_len: int = 90) -> str:
    """Формирует безопасное имя файла для сохранения, сохраняя префикс хэша и расширение."""
    p = Path(original_name)
    clean_stem = "".join(
        ch if ch.isprintable() and ch not in '<>:"/\\|?*' else "_"
        for ch in p.stem
    ).strip()
    if len(clean_stem) > max_stem_len:
        clean_stem = clean_stem[:max_stem_len].rstrip()
    if not clean_stem:
        clean_stem = "document"
    return f"{f_hash[:8]}__{clean_stem}{p.suffix.lower()}"


def _load_known_hashes() -> tuple[set[str], set[str]]:
    """Загружает уже известные хэши файлов и текстов из базы archive.db и папки harvested."""
    file_hashes: set[str] = set()
    text_hashes: set[str] = set()

    if DB_PATH.exists():
        with sqlite3.connect(DB_PATH) as conn:
            for query, target_set in [
                ("SELECT sha256 FROM files", file_hashes),
                ("SELECT text_sha256 FROM text_blocks", text_hashes),
            ]:
                try:
                    target_set.update(r[0] for r in conn.execute(query) if r[0])
                except sqlite3.OperationalError:
                    pass

    # Также учитываем файлы, которые уже лежат в harvested (если scaner.py ещё не запускался)
    if HARVEST_ROOT.exists():
        for existing_file in HARVEST_ROOT.rglob("*"):
            if existing_file.is_file():
                try:
                    file_hashes.add(compute_file_sha256(existing_file))
                except OSError:
                    pass

    return file_hashes, text_hashes


def _handle_candidate(
    file_path: Path,
    virtual_origin: str,
    known_f_hashes: set[str],
    known_t_hashes: set[str],
    author_markers: list[str],
    topic_markers: list[str],
    stats: dict[str, int],
    dry_run: bool,
    writer,
    now: str,
) -> None:
    try:
        size = file_path.stat().st_size
        if size < MIN_FILE_SIZE:
            return
        stats["scanned"] += 1
        if stats["scanned"] % 500 == 0:
            print(
                f"  ...проверено документов: {stats['scanned']} "
                f"(mine={stats['mine']}, candidates={stats['candidates']})"
            )
        f_hash = compute_file_sha256(file_path)
    except OSError:
        return

    if f_hash in known_f_hashes:
        stats["file_dup"] += 1
        return
    known_f_hashes.add(f_hash)

    raw_text, meta_author = extract_preview_and_author(file_path, size)
    cleaned_text, t_hash = normalize_and_hash_text(raw_text)

    if t_hash:
        if t_hash in known_t_hashes:
            stats["text_dup"] += 1
            return
        known_t_hashes.add(t_hash)

    category, reason = classify_authorship(
        Path(virtual_origin).name, cleaned_text, meta_author, author_markers, topic_markers
    )
    stats[category] += 1

    if not dry_run and writer is not None:
        safe_name = _make_safe_filename(f_hash, Path(virtual_origin).name)
        dst = HARVEST_ROOT / category / safe_name
        try:
            shutil.copy2(_win_long_path(file_path), _win_long_path(dst))
            writer.writerow([now, category, reason, f_hash, t_hash, safe_name, virtual_origin])
        except OSError as exc:
            print(f"  [WARN] Ошибка копирования {virtual_origin}: {exc}")


def run_harvest(
    paths: list[Path] | None,
    author_markers: list[str],
    topic_markers: list[str],
    include_archives: bool = True,
    dry_run: bool = False,
) -> None:
    for sub in ("mine", "candidates", "external_or_books"):
        (HARVEST_ROOT / sub).mkdir(parents=True, exist_ok=True)
    MANIFEST_CSV.parent.mkdir(parents=True, exist_ok=True)

    target_paths = [Path(p) for p in paths] if paths else get_all_windows_drives()
    seven_zip = find_7z_executable()
    known_f_hashes, known_t_hashes = _load_known_hashes()

    stats = {
        "scanned": 0,
        "archives": 0,
        "file_dup": 0,
        "text_dup": 0,
        "mine": 0,
        "candidates": 0,
        "external_or_books": 0,
    }

    print(f"[1/2] Старт обхода путей: {[str(p) for p in target_paths]}")
    if include_archives and not seven_zip:
        print("[INFO] 7-Zip не найден: будут проверены только .zip архивы (без .rar/.7z).")

    is_new = not MANIFEST_CSV.exists()
    now = datetime.datetime.now().isoformat(timespec="seconds")

    csv_file = MANIFEST_CSV.open("a", newline="", encoding="utf-8-sig") if not dry_run else None
    writer = csv.writer(csv_file, delimiter=";") if csv_file else None
    if writer and is_new:
        writer.writerow(
            ["copied_at", "category", "reason", "file_sha256", "text_sha256", "saved_name", "original_path"]
        )

    try:
        for root in target_paths:
            if not root.exists():
                print(f"  [WARN] Путь не найден: {root}")
                continue
            for current_root, dirs, files in os.walk(root, topdown=True):
                dirs[:] = [
                    d for d in dirs
                    if d.lower() not in SKIP_DIR_NAMES and not d.startswith(".")
                ]
                for fname in files:
                    p = Path(current_root) / fname
                    ext = p.suffix.lower()
                    if ext in HARVEST_ALLOWED_EXTS:
                        _handle_candidate(
                            p,
                            str(p),
                            known_f_hashes,
                            known_t_hashes,
                            author_markers,
                            topic_markers,
                            stats,
                            dry_run,
                            writer,
                            now,
                        )
                    elif include_archives and ext in HARVEST_ARCHIVE_EXTS:
                        stats["archives"] += 1
                        with extract_archive_docs_temp(p, seven_zip) as inner_docs:
                            for inner_path, v_origin in inner_docs:
                                _handle_candidate(
                                    inner_path,
                                    v_origin,
                                    known_f_hashes,
                                    known_t_hashes,
                                    author_markers,
                                    topic_markers,
                                    stats,
                                    dry_run,
                                    writer,
                                    now,
                                )
    finally:
        if csv_file:
            csv_file.close()

    print("\n=== ИТОГИ ХАРВЕСТЕРА ===")
    print(f"  Проверено документов: {stats['scanned']} | Архивов: {stats['archives']}")
    print(f"  Отсеяно дублей (байтовых / по тексту): {stats['file_dup']} / {stats['text_dup']}")
    print(
        f"  Отобрано: mine={stats['mine']}, candidates={stats['candidates']}, "
        f"external_or_books={stats['external_or_books']}"
    )
    if not dry_run:
        print(f"  Манифест сохранён: {MANIFEST_CSV}")
