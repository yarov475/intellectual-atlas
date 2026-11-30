import datetime
import hashlib
import os
import re
import shutil
import sqlite3
import subprocess
import zipfile
from collections import defaultdict
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent

DIRS = [
    BASE_DIR / "database",
    BASE_DIR / "inbox" / "ZIP_RAR",
    BASE_DIR / "storage" / "originals",
    BASE_DIR / "storage" / "extracted",
    BASE_DIR / "storage" / "scans",
    BASE_DIR / "storage" / "audio",
    BASE_DIR / "storage" / "video",
    BASE_DIR / "storage" / "snapshots",
    BASE_DIR / "index" / "text",
    BASE_DIR / "index" / "embeddings",
    BASE_DIR / "index" / "search",
    BASE_DIR / "reports",
    BASE_DIR / "logs",
    BASE_DIR / "exports" / "obsidian",
    BASE_DIR / "exports" / "zotero",
    BASE_DIR / "config",
]

DB_PATH = BASE_DIR / "database" / "archive.db"
REPORT_PATH = BASE_DIR / "reports" / "inventory_report.md"

MAX_UNPACK_SIZE_BYTES = 5 * 1024 * 1024 * 1024  # 5 ГБ лимит на один архив


def ensure_structure() -> None:
    for d in DIRS:
        d.mkdir(parents=True, exist_ok=True)


def init_db(conn: sqlite3.Connection) -> None:
    cur = conn.cursor()
    cur.executescript(
        """
        CREATE TABLE IF NOT EXISTS files (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            rel_path TEXT UNIQUE NOT NULL,
            file_name TEXT NOT NULL,
            extension TEXT NOT NULL,
            size_bytes INTEGER NOT NULL,
            sha256 TEXT NOT NULL,
            created_at TEXT,
            modified_at TEXT,
            source_container TEXT NOT NULL,
            normalized_stem TEXT NOT NULL,
            first_seen_at TEXT NOT NULL,
            last_seen_at TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_files_sha256 ON files(sha256);
        CREATE INDEX IF NOT EXISTS idx_files_norm ON files(normalized_stem);

        CREATE TABLE IF NOT EXISTS archives (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            rel_path TEXT UNIQUE NOT NULL,
            sha256 TEXT NOT NULL,
            status TEXT NOT NULL,
            entries_count INTEGER DEFAULT 0,
            unpacked_size_bytes INTEGER DEFAULT 0,
            notes TEXT,
            processed_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS audit_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp TEXT NOT NULL,
            action TEXT NOT NULL,
            target TEXT,
            details TEXT
        );
        """
    )
    conn.commit()


def log_audit(conn: sqlite3.Connection, action: str, target: str = "", details: str = "") -> None:
    now = datetime.datetime.now().isoformat(timespec="seconds")
    conn.execute(
        "INSERT INTO audit_log (timestamp, action, target, details) VALUES (?, ?, ?, ?)",
        (now, action, target, details),
    )


def compute_sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def normalize_stem(file_name: str) -> str:
    stem = Path(file_name).stem.lower()
    # Удаляем даты форматов 2023-10-26, 15.11.2024, 15 11 2024, 2024_11_15
    stem = re.sub(r"\b\d{1,4}[\s._-]\d{1,2}[\s._-]\d{1,4}\b", " ", stem)
    # Удаляем служебные пометки версий
    noise_words = [
        r"\bкопия\b",
        r"\bcopy\b",
        r"\bфинал\b",
        r"\bfinal\b",
        r"\bиспр\b",
        r"\bред\b",
        r"\bv\d+\b",
        r"\bверсия\s*\d*\b",
        r"\bпосле\b",
        r"\bпредз\b",
    ]
    for pattern in noise_words:
        stem = re.sub(pattern, " ", stem)
    stem = re.sub(r"[^a-zа-яё0-9]+", " ", stem)
    stem = re.sub(r"\s+", " ", stem).strip()
    return stem or Path(file_name).stem.lower()


def is_safe_member_path(base_extract_dir: Path, member_name: str) -> bool:
    if ".." in Path(member_name).parts:
        return False
    target = (base_extract_dir / member_name).resolve()
    try:
        target.relative_to(base_extract_dir.resolve())
        return True
    except ValueError:
        return False


def find_7z_executable() -> str | None:
    for candidate in ["7z", r"C:\Program Files\7-Zip\7z.exe", r"C:\Program Files (x86)\7-Zip\7z.exe"]:
        found = shutil.which(candidate) if candidate == "7z" else (candidate if Path(candidate).exists() else None)
        if found:
            return found
    return None


def safe_unpack_archives(conn: sqlite3.Connection) -> None:
    inbox_dir = BASE_DIR / "inbox" / "ZIP_RAR"
    extract_root = BASE_DIR / "storage" / "extracted"
    now = datetime.datetime.now().isoformat(timespec="seconds")

    for archive_path in sorted(inbox_dir.rglob("*")):
        if not archive_path.is_file():
            continue
        ext = archive_path.suffix.lower()
        if ext not in {".zip", ".rar", ".7z"}:
            continue

        rel_arch = str(archive_path.relative_to(BASE_DIR))
        arch_hash = compute_sha256_file(archive_path)

        row = conn.execute("SELECT sha256, status FROM archives WHERE rel_path = ?", (rel_arch,)).fetchone()
        if row and row[0] == arch_hash and row[1] == "extracted":
            continue

        target_dir = extract_root / f"{archive_path.stem}_{arch_hash[:8]}"

        if ext == ".zip":
            try:
                with zipfile.ZipFile(archive_path, "r") as zf:
                    bad_zip = zf.testzip()
                    if bad_zip is not None:
                        raise zipfile.BadZipFile(f"Повреждённый файл внутри архива: {bad_zip}")

                    infos = zf.infolist()
                    total_unpacked = sum(i.file_size for i in infos)
                    if total_unpacked > MAX_UNPACK_SIZE_BYTES:
                        raise ValueError(f"Превышен лимит размера распаковки: {total_unpacked} байт")

                    for info in infos:
                        if not is_safe_member_path(target_dir, info.filename):
                            raise ValueError(f"Небезопасный путь внутри архива: {info.filename}")

                    target_dir.mkdir(parents=True, exist_ok=True)
                    zf.extractall(target_dir)

                conn.execute(
                    """
                    INSERT INTO archives (rel_path, sha256, status, entries_count, unpacked_size_bytes, notes, processed_at)
                    VALUES (?, ?, 'extracted', ?, ?, 'OK', ?)
                    ON CONFLICT(rel_path) DO UPDATE SET
                        sha256=excluded.sha256, status='extracted', entries_count=excluded.entries_count,
                        unpacked_size_bytes=excluded.unpacked_size_bytes, notes='OK', processed_at=excluded.processed_at
                    """,
                    (rel_arch, arch_hash, len(infos), total_unpacked, now),
                )
                log_audit(conn, "ARCHIVE_EXTRACTED", rel_arch, f"Файлов: {len(infos)}")
            except Exception as exc:
                conn.execute(
                    """
                    INSERT INTO archives (rel_path, sha256, status, notes, processed_at)
                    VALUES (?, ?, 'error', ?, ?)
                    ON CONFLICT(rel_path) DO UPDATE SET
                        sha256=excluded.sha256, status='error', notes=excluded.notes, processed_at=excluded.processed_at
                    """,
                    (rel_arch, arch_hash, str(exc), now),
                )
                log_audit(conn, "ARCHIVE_ERROR", rel_arch, str(exc))

        elif ext in {".rar", ".7z"}:
            seven_zip = find_7z_executable()
            if not seven_zip:
                msg = "Для распаковки .rar/.7z установите 7-Zip (C:\\Program Files\\7-Zip\\7z.exe)"
                conn.execute(
                    """
                    INSERT INTO archives (rel_path, sha256, status, notes, processed_at)
                    VALUES (?, ?, 'skipped_no_tool', ?, ?)
                    ON CONFLICT(rel_path) DO UPDATE SET
                        sha256=excluded.sha256, status='skipped_no_tool', notes=excluded.notes, processed_at=excluded.processed_at
                    """,
                    (rel_arch, arch_hash, msg, now),
                )
                log_audit(conn, "ARCHIVE_SKIPPED", rel_arch, msg)
                continue

            try:
                target_dir.mkdir(parents=True, exist_ok=True)
                res = subprocess.run(
                    [seven_zip, "x", "-y", f"-o{target_dir}", str(archive_path)],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                if res.returncode != 0:
                    raise RuntimeError(res.stderr.strip() or res.stdout.strip())

                extracted_files = [p for p in target_dir.rglob("*") if p.is_file()]
                total_unpacked = sum(p.stat().st_size for p in extracted_files)

                conn.execute(
                    """
                    INSERT INTO archives (rel_path, sha256, status, entries_count, unpacked_size_bytes, notes, processed_at)
                    VALUES (?, ?, 'extracted', ?, ?, 'OK (7z)', ?)
                    ON CONFLICT(rel_path) DO UPDATE SET
                        sha256=excluded.sha256, status='extracted', entries_count=excluded.entries_count,
                        unpacked_size_bytes=excluded.unpacked_size_bytes, notes='OK (7z)', processed_at=excluded.processed_at
                    """,
                    (rel_arch, arch_hash, len(extracted_files), total_unpacked, now),
                )
                log_audit(conn, "ARCHIVE_EXTRACTED", rel_arch, f"Файлов (7z): {len(extracted_files)}")
            except Exception as exc:
                conn.execute(
                    """
                    INSERT INTO archives (rel_path, sha256, status, notes, processed_at)
                    VALUES (?, ?, 'error', ?, ?)
                    ON CONFLICT(rel_path) DO UPDATE SET
                        sha256=excluded.sha256, status='error', notes=excluded.notes, processed_at=excluded.processed_at
                    """,
                    (rel_arch, arch_hash, str(exc), now),
                )
                log_audit(conn, "ARCHIVE_ERROR", rel_arch, str(exc))
    conn.commit()


def scan_storage_directories(conn: sqlite3.Connection) -> int:
    scan_roots = [
        ("originals", BASE_DIR / "storage" / "originals"),
        ("extracted", BASE_DIR / "storage" / "extracted"),
        ("scans", BASE_DIR / "storage" / "scans"),
        ("audio", BASE_DIR / "storage" / "audio"),
        ("video", BASE_DIR / "storage" / "video"),
    ]

    now = datetime.datetime.now().isoformat(timespec="seconds")
    scanned_count = 0

    for source_label, root_dir in scan_roots:
        if not root_dir.exists():
            continue
        for file_path in sorted(root_dir.rglob("*")):
            if not file_path.is_file():
                continue
            rel_path = str(file_path.relative_to(BASE_DIR))
            stat = file_path.stat()
            size_bytes = stat.st_size
            created_at = datetime.datetime.fromtimestamp(stat.st_ctime).isoformat(timespec="seconds")
            modified_at = datetime.datetime.fromtimestamp(stat.st_mtime).isoformat(timespec="seconds")
            ext = file_path.suffix.lower() or "[без расширения]"
            sha256 = compute_sha256_file(file_path)
            norm_stem = normalize_stem(file_path.name)

            conn.execute(
                """
                INSERT INTO files (
                    rel_path, file_name, extension, size_bytes, sha256,
                    created_at, modified_at, source_container, normalized_stem,
                    first_seen_at, last_seen_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(rel_path) DO UPDATE SET
                    size_bytes=excluded.size_bytes,
                    sha256=excluded.sha256,
                    modified_at=excluded.modified_at,
                    normalized_stem=excluded.normalized_stem,
                    last_seen_at=excluded.last_seen_at
                """,
                (
                    rel_path,
                    file_path.name,
                    ext,
                    size_bytes,
                    sha256,
                    created_at,
                    modified_at,
                    source_label,
                    norm_stem,
                    now,
                    now,
                ),
            )
            scanned_count += 1

    log_audit(conn, "SCAN_COMPLETED", "storage/*", f"Проиндексировано файлов: {scanned_count}")
    conn.commit()
    return scanned_count


def format_size(num_bytes: int) -> str:
    size = float(num_bytes)
    for unit in ["Б", "КБ", "МБ", "ГБ"]:
        if size < 1024:
            return f"{size:.1f} {unit}" if unit != "Б" else f"{int(size)} Б"
        size /= 1024
    return f"{size:.1f} ТБ"


def generate_report(conn: sqlite3.Connection) -> None:
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    files = conn.execute(
        """
        SELECT rel_path, file_name, extension, size_bytes, sha256, modified_at, source_container, normalized_stem
        FROM files
        ORDER BY modified_at DESC
        """
    ).fetchall()
    archives = conn.execute(
        "SELECT rel_path, status, entries_count, unpacked_size_bytes, notes FROM archives ORDER BY id DESC"
    ).fetchall()

    total_files = len(files)
    total_size = sum(f[3] for f in files)

    ext_stats: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    by_hash: dict[str, list[tuple]] = defaultdict(list)
    by_norm: dict[str, list[tuple]] = defaultdict(list)

    for f in files:
        ext_stats[f[2]][0] += 1
        ext_stats[f[2]][1] += f[3]
        by_hash[f[4]].append(f)
        by_norm[f[7]].append(f)

    exact_duplicates = {h: group for h, group in by_hash.items() if len(group) > 1}
    version_candidates = {
        norm: group
        for norm, group in by_norm.items()
        if len(group) > 1 and len({item[4] for item in group}) > 1
    }

    lines = [
        "# INTELLECTUAL ATLAS 1.0 — Отчёт инвентаризации архива",
        "",
        f"Дата формирования: {now}",
        f"Всего файлов в каталоге: {total_files}",
        f"Общий объём: {format_size(total_size)}",
        f"Групп точных дубликатов (по SHA-256): {len(exact_duplicates)}",
        f"Групп возможных версий документов: {len(version_candidates)}",
        "",
        "---",
        "",
        "## 1. Статистика по форматам файлов",
        "",
        "| Формат | Количество | Общий размер |",
        "| :--- | :---: | :---: |",
    ]

    for ext, (cnt, sz) in sorted(ext_stats.items(), key=lambda x: x[1][1], reverse=True):
        lines.append(f"| {ext} | {cnt} | {format_size(sz)} |")

    lines.extend(["", "## 2. Обработанные архивы (inbox/ZIP_RAR)", ""])
    if archives:
        lines.append("| Архив | Статус | Файлов внутри | Объём | Примечание |")
        lines.append("| :--- | :---: | :---: | :---: | :--- |")
        for rel_path, status, cnt, sz, notes in archives:
            lines.append(f"| {rel_path} | {status} | {cnt} | {format_size(sz or 0)} | {notes} |")
    else:
        lines.append("Архивы в inbox/ZIP_RAR пока не добавлены.")

    lines.extend(["", "## 3. Точные дубликаты (совпадает SHA-256)", ""])
    if exact_duplicates:
        for idx, (sha, group) in enumerate(exact_duplicates.items(), 1):
            lines.append(f"### Группа дубликатов #{idx} ({sha[:12]}..., размер: {format_size(group[0][3])})")
            for item in group:
                lines.append(f"- {item[0]} (изменён: {item[5]})")
            lines.append("")
    else:
        lines.append("Точных дубликатов не обнаружено.")

    lines.extend(["", "## 4. Кандидаты на разные версии одного документа", ""])
    if version_candidates:
        for idx, (norm, group) in enumerate(version_candidates.items(), 1):
            lines.append(f"### Серия версий #{idx}: «{norm}»")
            for item in sorted(group, key=lambda x: x[5] or ""):
                lines.append(f"- {item[0]} — {format_size(item[3])}, изменён: {item[5]}, SHA: {item[4][:8]}")
            lines.append("")
    else:
        lines.append("Файлов с похожими названиями и разным содержимым пока не найдено.")

    lines.extend(
        [
            "",
            "## 5. Полный реестр обнаруженных файлов",
            "",
            "| Файл | Источник | Размер | Дата изменения | SHA-256 (начало) |",
            "| :--- | :---: | :---: | :---: | :---: |",
        ]
    )
    for rel_path, fname, ext, sz, sha, mod_at, src, norm in files:
        lines.append(f"| {rel_path} | {src} | {format_size(sz)} | {mod_at} | {sha[:10]} |")

    REPORT_PATH.write_text("\n".join(lines), encoding="utf-8")


def main() -> None:
    ensure_structure()
    with sqlite3.connect(DB_PATH) as conn:
        init_db(conn)
        safe_unpack_archives(conn)
        count = scan_storage_directories(conn)
        generate_report(conn)

    print(f"[OK] Инвентаризация завершена. Проиндексировано файлов: {count}")
    print(f"[OK] База данных: {DB_PATH}")
    print(f"[OK] Отчёт: {REPORT_PATH}")


if __name__ == "__main__":
    main()
