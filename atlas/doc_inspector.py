import hashlib
import re
from pathlib import Path

import docx
import pymupdf as fitz

from atlas.config import MAX_PDF_INSPECT_BYTES

fitz.TOOLS.mupdf_display_errors(False)
fitz.TOOLS.mupdf_display_warnings(False)


def compute_file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def normalize_and_hash_text(raw_text: str) -> tuple[str, str]:
    safe = raw_text.encode("utf-8", errors="ignore").decode("utf-8", errors="ignore")
    cleaned = re.sub(r"\s+", " ", safe).strip().lower()
    if len(cleaned) < 50:
        return "", ""
    return cleaned, hashlib.sha256(cleaned.encode("utf-8")).hexdigest()


def extract_preview_and_author(path: Path, size_bytes: int) -> tuple[str, str]:
    ext = path.suffix.lower()
    meta_author = ""
    parts: list[str] = []

    try:
        if ext == ".docx":
            doc = docx.Document(str(path))
            meta_author = f"{doc.core_properties.author or ''} {doc.core_properties.last_modified_by or ''}".strip()
            parts = [p.text for p in doc.paragraphs if p.text.strip()]
        elif ext == ".pdf":
            if size_bytes > MAX_PDF_INSPECT_BYTES:
                return "", ""
            with fitz.open(str(path)) as doc:
                meta_author = (doc.metadata.get("author") or "").strip()
                pages = list(range(min(15, len(doc))))
                if len(doc) > 15:
                    pages.extend(range(max(15, len(doc) - 3), len(doc)))
                parts = [doc[i].get_text("text") for i in pages]
        elif ext in {".txt", ".md"}:
            parts = [path.read_text(encoding="utf-8", errors="replace")]
    except Exception:
        return "", ""

    return "\n".join(parts), meta_author


def classify_authorship(
    virtual_name: str,
    cleaned_text: str,
    meta_author: str,
    author_markers: list[str],
    topic_markers: list[str],
) -> tuple[str, str]:
    name_lower = virtual_name.lower()
    meta_zone = f"{virtual_name} {meta_author}".lower()
    text_zone = f"{cleaned_text[:3000]} {cleaned_text[-2000:]}".lower()

    # 1. Если фамилия автора стоит прямо в имени файла — это 100% ваш текст (даже если PDF большой)
    for marker in author_markers:
        if marker.lower() in name_lower:
            return "mine", f"маркер автора в имени файла ({marker})"

    # 2. Защита от чужих книг и многотомников: большой объём без полного ФИО в начале/конце -> в библиотеку
    if len(cleaned_text) > 180_000 and "ярочкин дмитрий" not in text_zone:
        return "external_or_books", "крупная книга / монография другого автора"

    # 3. Проверка метаданных и начала/конца текста
    for marker in author_markers:
        m = marker.lower()
        if m in meta_zone:
            return "mine", f"автор в метаданных ({marker})"
        if m in text_zone:
            return "mine", f"автор в тексте ({marker})"

    for topic in topic_markers:
        if topic.lower() in cleaned_text:
            return "candidates", f"совпадение по теме ({topic})"

    if meta_author and len(meta_author) > 2:
        return "external_or_books", f"в метаданных другой автор: {meta_author[:60]}"

    return "candidates", "автор не указан, требует проверки"
