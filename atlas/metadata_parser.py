import re
from pathlib import Path
import docx
import pymupdf as fitz

fitz.TOOLS.mupdf_display_errors(False)
fitz.TOOLS.mupdf_display_warnings(False)


def read_full_text_fast(path: Path) -> str:
    ext = path.suffix.lower()
    try:
        if ext == ".docx":
            doc = docx.Document(str(path))
            return "\n".join(p.text.strip() for p in doc.paragraphs if p.text.strip())
        elif ext == ".pdf":
            with fitz.open(str(path)) as doc:
                return "\n".join(page.get_text("text") for page in doc)
        elif ext in {".txt", ".md"}:
            return path.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return ""
    return ""


def extract_academic_meta(text: str) -> dict[str, str]:
    """Ищет в начале документа явные блоки 'Аннотация' и 'Ключевые слова'."""
    head = text[:5000]
    abstract = ""
    keywords = ""

    abs_match = re.search(
        r"(?:аннотация|abstract)\s*[:.\-—]?\s*(.+?)(?=\n\s*(?:ключевые слова|keywords|введение|1\.|удк|ббк|$))",
        head,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if abs_match:
        abstract = re.sub(r"\s+", " ", abs_match.group(1)).strip()[:1200]

    kw_match = re.search(
        r"(?:ключевые слова|keywords)\s*[:.\-—]?\s*(.+?)(?=\n\s*(?:введение|аннотация|abstract|1\.|удк|ббк|$))",
        head,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if kw_match:
        keywords = re.sub(r"\s+", " ", kw_match.group(1)).strip()[:400]

    return {
        "extracted_abstract": abstract,
        "extracted_keywords": keywords,
    }
