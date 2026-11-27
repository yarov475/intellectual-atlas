import re


def find_article_quotes_and_refs(text: str) -> list[tuple[str, str, str]]:
    """
    Возвращает список (тип, цитата/ссылка, источник_рядом).
    Типы: 'direct_quote', 'inline_ref'
    """
    results: list[tuple[str, str, str]] = []

    quote_pattern = re.compile(
        r"«([^»]{40,1200})»(?:\s*(\[[^\]]{1,120}\]|\([^\)]{3,120}\)))?"
    )
    for m in quote_pattern.finditer(text):
        q_body = re.sub(r"\s+", " ", m.group(1)).strip()
        ref = (m.group(2) or "").strip()
        results.append(("direct_quote", q_body, ref))

    bracket_pattern = re.compile(
        r"(\[\d+(?:,\s*с\.\s*\d+[\-–]?\d*)?\]|\[[А-ЯЁA-Z][^\]]{3,80}\d{4}[^\]]*\])"
    )
    for m in bracket_pattern.finditer(text):
        ref_str = m.group(1).strip()
        results.append(("inline_ref", ref_str, ref_str))

    return results
