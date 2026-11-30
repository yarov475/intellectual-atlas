import datetime
import re
import sqlite3
import subprocess
from pathlib import Path
import os
import site
import hashlib

for sp in site.getsitepackages():
    for sub in ("nvidia\\cublas\\bin", "nvidia\\cudnn\\bin"):
        dll_dir = os.path.join(sp, sub)
        if os.path.isdir(dll_dir):
            os.add_dll_directory(dll_dir)
            os.environ["PATH"] = dll_dir + os.pathsep + os.environ.get("PATH", "")

from atlas.config import BASE_DIR, DB_PATH

INBOX_DIR = BASE_DIR / "inbox"
from atlas.db import log_audit
from atlas.doc_inspector import compute_file_sha256

AUDIO_DIR = BASE_DIR / "storage" / "audio"
VIDEO_DIR = BASE_DIR / "storage" / "video"
MEDIA_OBSIDIAN_DIR = BASE_DIR / "exports" / "obsidian" / "Медиаархив"
MEDIA_LINKS_FILE = INBOX_DIR / "media_links.txt"

SUPPORTED_MEDIA_EXTS = {".mp3", ".m4a", ".wav", ".ogg", ".flac", ".mp4", ".mkv", ".webm", ".mov"}


def _download_smotrim_audio(url: str) -> bool:
    """Загрузчик аудиовыпусков smotrim.ru через iframe-плеер ВГТРК."""
    import requests

    ep_id = re.sub(r"\D+", "", url)
    if not ep_id:
        return False

    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36",
        "Referer": "https://smotrim.ru/",
    }
    player_url = f"https://smotrim.ru{ep_id}"
    resp = requests.get(player_url, headers=headers, timeout=20)
    resp.raise_for_status()
    html = resp.text.replace("\\/", "/")

    media_urls = re.findall(r'https?://[^"\'\s<>]+?\.(?:mp3|m4a)(?:\?[^"\'\s<>]*)?', html)
    if not media_urls:
        return False

    audio_url = next(iter(media_urls))
    out_file = AUDIO_DIR / f"smotrim_{ep_id}.mp3"
    with requests.get(audio_url, headers=headers, stream=True, timeout=60) as r:
        r.raise_for_status()
        with out_file.open("wb") as f:
            for chunk in r.iter_content(chunk_size=65536):
                if chunk:
                    f.write(chunk)
    return out_file.exists() and out_file.stat().st_size > 10_000


def _format_ts(seconds: float) -> str:
    total_sec = int(seconds)
    h = total_sec // 3600
    m = (total_sec % 3600) // 60
    s = total_sec % 60
    return f"{h:02d}:{m:02d}:{s:02d}"


def _download_smotrim_audio(url: str) -> bool:
    """Резервный загрузчик аудиовыпусков smotrim.ru напрямую из метаданных страницы."""
    import requests

    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36",
        "Referer": "https://smotrim.ru/",
    }
    resp = requests.get(url, headers=headers, timeout=20)
    resp.raise_for_status()
    html = resp.text

    # Ищем прямую ссылку на mp3/m4a аудиофайл ВГТРК в коде страницы
    media_urls = re.findall(r'https?://[^"\'\s<>]+?\.(?:mp3|m4a)(?:\?[^"\'\s<>]*)?', html)
    if not media_urls:
        return False

    audio_url = media_urls.replace("\\/", "/")
    ep_id = re.sub(r"\D+", "", url) or "smotrim_audio"
    out_file = AUDIO_DIR / f"smotrim_{ep_id}.mp3"

    with requests.get(audio_url, headers=headers, stream=True, timeout=60) as r:
        r.raise_for_status()
        with out_file.open("wb") as f:
            for chunk in r.iter_content(chunk_size=65536):
                if chunk:
                    f.write(chunk)
    return out_file.exists() and out_file.stat().st_size > 10_000


def download_from_links_file(links_file: Path = MEDIA_LINKS_FILE, single_url: str = "") -> int:
    """Скачивает аудиодорожки по списку ссылок из inbox/media_links.txt или по одиночному URL."""
    AUDIO_DIR.mkdir(parents=True, exist_ok=True)
    urls: list[str] = []

    if single_url.strip():
        urls.append(single_url.strip())
    elif links_file.exists():
        for line in links_file.read_text(encoding="utf-8").splitlines():
            clean = line.strip()
            if clean and not clean.startswith("#") and clean.startswith("http"):
                urls.append(clean)

    if not urls:
        print("[INFO] Ссылок для загрузки не найдено.")
        return 0

    downloaded = 0
    for idx, url in enumerate(urls, 1):
        print(f"[{idx}/{len(urls)}] Загрузка аудио: {url}")

        # Специальный обход для аудиовыпусков smotrim.ru
        if "smotrim.ru/audio/" in url:
            try:
                if _download_smotrim_audio(url):
                    downloaded += 1
                    print("  [OK] Аудио со smotrim.ru сохранено в storage/audio/")
                    continue
            except Exception as exc:
                print(f"  [WARN] Прямой парсер smotrim.ru не сработал ({exc}), пробую yt-dlp...")

        cmd = [
            "yt-dlp",
            "-f",
            "bestaudio/best",
            "--no-playlist",
            "--restrict-filenames",
            "-o",
            str(AUDIO_DIR / "%(upload_date>%Y-%m-%d)s__%(title).80s.%(ext)s"),
            url,
        ]
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode == 0:
            downloaded += 1
            print("  [OK] Сохранено в storage/audio/")
        else:
            err_tail = (res.stderr or res.stdout).strip().splitlines()[-2:]
            print(f"  [WARN] Не удалось скачать ({url}): {' | '.join(err_tail)}")

    return downloaded


def transcribe_all_media(
        conn: sqlite3.Connection,
        model_size: str = "large-v3",
        device: str = "cuda",
        compute_type: str = "float16",
        language: str = "ru",
) -> int:
    """Расшифровывает все новые медиафайлы из storage/audio и storage/video и сохраняет в БД + Obsidian."""
    AUDIO_DIR.mkdir(parents=True, exist_ok=True)
    VIDEO_DIR.mkdir(parents=True, exist_ok=True)
    MEDIA_OBSIDIAN_DIR.mkdir(parents=True, exist_ok=True)

    media_files = [
        p
        for folder in (AUDIO_DIR, VIDEO_DIR)
        for p in sorted(folder.rglob("*"))
        if p.is_file() and p.suffix.lower() in SUPPORTED_MEDIA_EXTS
    ]

    if not media_files:
        print("[INFO] В папках storage/audio и storage/video нет медиафайлов.")
        return 0

    # Отбираем только те файлы, которые ещё не расшифрованы
    pending: list[tuple[Path, str, str]] = []
    for fpath in media_files:
        rel_p = str(fpath.relative_to(BASE_DIR))
        sha = compute_file_sha256(fpath)
        row = conn.execute("SELECT id FROM files WHERE sha256 = ? OR rel_path = ?", (sha, rel_p)).fetchone()
        if row:
            has_blocks = conn.execute("SELECT 1 FROM text_blocks WHERE file_id = ? LIMIT 1", (row["id"],)).fetchone()
            if has_blocks:
                continue
        pending.append((fpath, rel_p, sha))

    if not pending:
        print("[INFO] Все локальные медиафайлы уже расшифрованы и есть в базе.")
        return 0

    print(f"[INFO] Загрузка модели Whisper ({model_size} на {device}/{compute_type})...")
    from faster_whisper import WhisperModel

    model = WhisperModel(model_size, device=device, compute_type=compute_type)
    now = datetime.datetime.now().isoformat(timespec="seconds")
    processed_count = 0

    for fpath, rel_p, sha in pending:
        print(f"[INFO] Расшифровка: {fpath.name}...")
        segments, info = model.transcribe(
            str(fpath),
            language=language,
            beam_size=5,
            vad_filter=True,
        )

        # Регистрируем файл в таблице files
        conn.execute(
            """
            INSERT OR IGNORE INTO files
            (rel_path, file_name, extension, size_bytes, sha256, source_container, normalized_stem, modified_at, first_seen_at, last_seen_at)
            VALUES (?, ?, ?, ?, ?, 'media_archive', ?, ?, ?, ?)
            """,
            (
                rel_p,
                fpath.name,
                fpath.suffix.lower(),
                fpath.stat().st_size,
                sha,
                fpath.stem.lower(),
                datetime.datetime.fromtimestamp(fpath.stat().st_mtime).isoformat(timespec="seconds"),
                now,
                now,
            ),
        )
        conn.commit()
        file_row = conn.execute("SELECT id FROM files WHERE rel_path = ?", (rel_p,)).fetchone()
        file_id = file_row["id"]

        # Собираем сегменты в смысловые абзацы (~600-900 символов) с привязкой к начальному таймкоду
        blocks: list[tuple[str, str]] = []  # (timecode, text)
        buf_texts: list[str] = []
        buf_start = ""

        for seg in segments:
            txt = re.sub(r"\s+", " ", seg.text).strip()
            if not txt:
                continue
            if not buf_start:
                buf_start = _format_ts(seg.start)
            buf_texts.append(txt)
            joined = " ".join(buf_texts)
            if len(joined) >= 650:
                blocks.append((buf_start, joined))
                buf_texts = []
                buf_start = ""

        if buf_texts:
            blocks.append((buf_start, " ".join(buf_texts)))

        # Сохраняем в text_blocks (для общего поиска search и генератора идей ideas)
        for idx, (tc, b_text) in enumerate(blocks, 1):
            t_sha = hashlib.sha256(b_text.encode("utf-8")).hexdigest()
            conn.execute(
                """
                INSERT OR REPLACE INTO text_blocks
                (file_id, block_index, locator, section_title, content, char_count, text_sha256, status, max_similarity, extracted_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'unique', 0.0, ?)
                """,
                (file_id, idx, f"таймкод [{tc}]", f"Аудио/Видео: {fpath.stem}", b_text, len(b_text), t_sha, now),
            )

        # Выгружаем карточку расшифровки в Obsidian
        md_lines = [
            "---",
            'genre: "Медиаархив"',
            f'source_media: "{rel_p}"',
            f'language: "{info.language}"',
            f'duration_sec: {int(info.duration)}',
            'tags: ["медиаархив", "расшифровка", "выступление"]',
            "---",
            "",
            f"# Расшифровка: {fpath.stem}",
            "",
            f"- **Исходный медиафайл:** `{rel_p}` (SHA: `{sha[:8]}`)",
            f"- **Длительность:** `{_format_ts(info.duration)}`",
            f"- **Фрагментов в базе:** {len(blocks)}",
            "",
            "---",
            "",
        ]
        for tc, b_text in blocks:
            md_lines.append(f"### `[{tc}]`")
            md_lines.append(b_text)
            md_lines.append("")

        safe_name = re.sub(r'[<>:"/\\|?*]', "", fpath.stem)[:90].strip()
        (MEDIA_OBSIDIAN_DIR / f"{safe_name}.md").write_text("\n".join(md_lines), encoding="utf-8")

        log_audit(conn, "MEDIA_TRANSCRIBED", rel_p, f"Расшифровано блоков: {len(blocks)}")
        conn.commit()
        processed_count += 1
        print(f"  [OK] Готово: {len(blocks)} фрагментов с таймкодами -> Obsidian/Медиаархив/")

    return processed_count
