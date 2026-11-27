import re

BIB_HEADERS = (
    "список литературы",
    "библиографический список",
    "литература",
    "источники и литература",
    "references",
)


def extract_author_key(gost_line: str) -> str:
    """Выделяет фамилию первого автора или первое слово заглавия для сопоставления."""
    cleaned = re.sub(r"^\d+[\.\)]\s*", "", gost_line).strip()
    m = re.match(r"^([А-ЯЁA-Z][а-яёa-zA-ZА-ЯЁ\-]{2,})", cleaned)
    return m.group(1).lower() if m else cleaned[:15].lower()


def extract_bibliography_from_paragraphs(paragraphs: list[str]) -> list[tuple[int, str, str]]:
    """Находит раздел 'Список литературы' и извлекает записи ГОСТ."""
    bib_start_idx = None
    for idx, p in enumerate(paragraphs):
        norm = re.sub(r"[:\.\s]+$", "", p.strip().lower())
        if norm in BIB_HEADERS and len(p.strip()) < 45:
            bib_start_idx = idx + 1
            break

    if bib_start_idx is None:
        return []

    entries: list[tuple[int, str, str]] = []
    entry_num = 0
    for p in paragraphs[bib_start_idx:]:
        line = re.sub(r"\s+", " ", p).strip()
        if len(line) < 20:
            continue
        if re.match(r"^приложение\s+\d*", line.lower()):
            break
        num_match = re.match(r"^(\d+)[\.\)]\s*(.+)", line)
        if num_match:
            entry_num = int(num_match.group(1))
            body = num_match.group(2).strip()
        else:
            entry_num += 1
            body = line
        entries.append((entry_num, body, extract_author_key(body)))
    return entries


def match_short_ref_to_gost(short_ref: str, bib_entries: list[tuple[int, str, str]]) -> str:
    """Сопоставляет краткую сноску или номер в скобках с полной записью ГОСТ."""
    if not bib_entries or not short_ref:
        return ""

    # 1. Ссылка вида или [12, с. 45] — поиск по номеру в списке литературы
    num_m = re.match(r"^\[(\d+)", short_ref.strip())
    if num_m:
        target_num = int(num_m.group(1))
        for idx, full_ref, _ in bib_entries:
            if idx == target_num:
                return full_ref

    # 2. Поиск по фамилии автора из краткой сноски
    author_m = re.search(r"([А-ЯЁA-Z][а-яёa-zA-ZА-ЯЁ\-]{2,})", short_ref)
    if author_m:
        key = author_m.group(1).lower()
        candidates = [
            full_ref
            for _, full_ref, a_key in bib_entries
            if a_key == key or key in full_ref.lower()[:60]
        ]
        if len(candidates) == 1:
            return candidates
        elif len(candidates) > 1:
            words = [
                w.lower()
                for w in re.findall(r"[а-яёa-zA-ZА-ЯЁ]{6,}", short_ref)
                if w.lower() not in {"указ", "соч", "цит", "там"}
            ]
            for cand in candidates:
                if any(w in cand.lower() for w in words):
                    return cand
            return candidates + " [уточнить издание]"

    return ""
