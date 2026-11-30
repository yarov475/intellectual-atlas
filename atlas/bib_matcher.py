import re

BIB_PATTERN = re.compile(
    r"^(?:\d+[\.\)]\s*)?(?:список\s+(?:использованн\w+\s+)?(?:источников\s+и\s+)?литератур\w+|библиографическ\w+\s+список|литература|references)\s*[:\.]?$",
    flags=re.IGNORECASE,
)


def extract_author_key(gost_line: str) -> str:
    """Выделяет фамилию первого автора или первое слово заглавия для сопоставления."""
    cleaned = re.sub(r"^\d+[\.\)]\s*", "", gost_line).strip()
    m = re.match(r"^([А-ЯЁA-Z][а-яёa-zA-ZА-ЯЁ\-]{2,})", cleaned)
    return m.group(1).lower() if m else cleaned[:15].lower()


def extract_bibliography_from_paragraphs(paragraphs: list[str]) -> list[tuple[int, str, str]]:
    """Находит раздел ЛИТЕРАТУРА (с конца документа) и извлекает все записи ГОСТ."""
    bib_start_idx = None
    for idx in range(len(paragraphs) - 1, -1, -1):
        clean_p = re.sub(r"\s+", " ", paragraphs[idx]).strip()
        if len(clean_p) < 70 and BIB_PATTERN.match(clean_p):
            bib_start_idx = idx + 1
            break

    if bib_start_idx is None:
        return []

    entries: list[tuple[int, str, str]] = []
    entry_num = 0
    for p in paragraphs[bib_start_idx:]:
        line = re.sub(r"\s+", " ", p).strip()
        if len(line) < 15:
            continue
        if re.match(r"^приложение\s*\d*", line.lower()) or re.match(r"^[\d\.,;\-\s]+$", line):
            break
        if not re.search(r"[а-яёa-zA-ZА-ЯЁ]{3,}", line):
            continue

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
    """Сопоставляет краткую сноску с полной записью ГОСТ из списка литературы."""
    if not bib_entries or not short_ref:
        return ""

    # 1. Если ссылка начинается с номера в скобках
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
        stem_key = key[:6] if len(key) >= 6 else key
        candidates = [
            full_ref
            for _, full_ref, a_key in bib_entries
            if a_key.startswith(stem_key) or stem_key in full_ref.lower()[:60]
        ]
        if len(candidates) == 1:
            return next(iter(candidates))
        elif len(candidates) > 1:
            words = [
                w.lower()
                for w in re.findall(r"[а-яёa-zA-ZА-ЯЁ]{6,}", short_ref)
                if w.lower() not in {"указ", "соч", "цит", "там", "изд", "пер"}
            ]
            for cand in candidates:
                if any(w in cand.lower() for w in words):
                    return cand
            return f"{next(iter(candidates))} [уточнить издание]"

    return ""
