import datetime
import shutil
import sqlite3
import tempfile
import zipfile
from pathlib import Path

from atlas.config import BASE_DIR, DB_PATH

DEFAULT_BACKUP_DIR = BASE_DIR / "backups"

# Папки, которые обязательно включаем в лёгкий бэкап ядра
CORE_DIRS_TO_BACKUP = [
    "reports",
    "exports/obsidian",
    "config",
    "atlas",
]


def _backup_sqlite_safely(src_db: Path, dst_db: Path) -> None:
    """Создаёт горячую консистентную копию базы SQLite и гарантированно освобождает дескриптор файла."""
    src_conn = sqlite3.connect(src_db)
    dst_conn = sqlite3.connect(dst_db)
    try:
        src_conn.backup(dst_conn)
    finally:
        dst_conn.close()
        src_conn.close()



def create_atlas_backup(
    backup_dir: Path | None = None,
    include_originals: bool = False,
    include_embeddings: bool = False,
    keep_last: int = 10,
) -> Path:
    target_root = Path(backup_dir) if backup_dir else DEFAULT_BACKUP_DIR
    target_root.mkdir(parents=True, exist_ok=True)

    timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    zip_path = target_root / f"atlas_backup_{timestamp}.zip"

    dirs_to_pack = list(CORE_DIRS_TO_BACKUP)
    if include_originals:
        dirs_to_pack.append("storage/originals")
    if include_embeddings:
        dirs_to_pack.append("index/embeddings")

    with tempfile.TemporaryDirectory(prefix="atlas_bkp_") as tmp_dir:
        tmp_path = Path(tmp_dir)
        tmp_db = tmp_path / "archive.db"
        if DB_PATH.exists():
            _backup_sqlite_safely(DB_PATH, tmp_db)

        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            if tmp_db.exists():
                zf.write(tmp_db, arcname="database/archive.db")

            # Добавляем корневые .py скрипты и README
            for root_file in BASE_DIR.glob("*.py"):
                zf.write(root_file, arcname=root_file.name)
            readme = BASE_DIR / "README.md"
            if readme.exists():
                zf.write(readme, arcname="README.md")

            # Добавляем выбранные папки
            for rel_dir in dirs_to_pack:
                abs_dir = BASE_DIR / rel_dir
                if not abs_dir.exists():
                    continue
                for file_path in abs_dir.rglob("*"):
                    if file_path.is_file() and "__pycache__" not in file_path.parts:
                        arcname = str(file_path.relative_to(BASE_DIR))
                        zf.write(file_path, arcname=arcname)

    # Ротация старых бэкапов (удаляем самые старые сверх лимита keep_last)
    existing_backups = sorted(target_root.glob("atlas_backup_*.zip"))
    if len(existing_backups) > keep_last:
        for old_bkp in existing_backups[:-keep_last]:
            try:
                old_bkp.unlink()
            except OSError:
                pass

    return zip_path
