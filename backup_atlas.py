import argparse
from pathlib import Path
from atlas.backup_manager import create_atlas_backup

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="INTELLECTUAL ATLAS — резервное копирование базы и карточек")
    parser.add_argument(
        "--dest",
        type=str,
        default="",
        help="Папка для сохранения бэкапа (например, I:\\ATLAS_BACKUPS). По умолчанию — ./backups",
    )
    parser.add_argument(
        "--with-originals",
        action="store_true",
        help="Включить в архив папку storage/originals (увеличит размер архива)",
    )
    parser.add_argument(
        "--with-embeddings",
        action="store_true",
        help="Включить в архив кэш векторов index/embeddings",
    )
    args = parser.parse_args()

    dest_path = Path(args.dest) if args.dest else None
    archive_file = create_atlas_backup(
        backup_dir=dest_path,
        include_originals=args.with_originals,
        include_embeddings=args.with_embeddings,
    )
    size_mb = archive_file.stat().st_size / (1024 * 1024)
    print(f"[OK] Резервная копия создана: {archive_file} ({size_mb:.1f} МБ)")
