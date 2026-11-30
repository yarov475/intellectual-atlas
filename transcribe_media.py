import argparse
from atlas.db import get_connection
from atlas.media_transcriber import download_from_links_file, transcribe_all_media

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="INTELLECTUAL ATLAS — загрузка и расшифровка медиаархива")
    parser.add_argument("--download", action="store_true", help="Скачать аудио по ссылкам из inbox/media_links.txt")
    parser.add_argument("--url", type=str, default="", help="Скачать конкретную ссылку на видео/эфир")
    parser.add_argument("--model", type=str, default="large-v3", help="Модель Whisper (по умолчанию large-v3)")
    args = parser.parse_args()

    if args.download or args.url:
        download_from_links_file(single_url=args.url)

    with get_connection() as conn:
        cnt = transcribe_all_media(conn, model_size=args.model)
    print(f"[OK] Расшифровано новых записей: {cnt}")
