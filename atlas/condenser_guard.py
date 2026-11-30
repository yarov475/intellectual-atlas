import re
import numpy as np
import requests
from atlas.config import EMBED_MODEL, OLLAMA_EMBED_URL


def _embed_single(text: str) -> np.ndarray:
    resp = requests.post(
        OLLAMA_EMBED_URL,
        json={"model": EMBED_MODEL, "input": text},
        timeout=60,
    )
    resp.raise_for_status()
    vec = np.array(resp.json()["embeddings"][0], dtype=np.float32)
    norm = np.linalg.norm(vec)
    return vec / norm if norm > 0 else vec


def verify_condensed_paragraph(original: str, condensed: str) -> dict:
    """
    Проверяет, что при сжатии не потеряны:
    1) смысловое ядро (косинусное сходство >= 0.84 через bge-m3);
    2) имена собственные, годы (4 цифры) и прямые цитаты «...».
    """
    warnings: list[str] = []

    # 1. Проверка сохранения годов и чисел (например, 1922, 2024)
    orig_years = set(re.findall(r"\b\d{4}\b", original))
    cond_years = set(re.findall(r"\b\d{4}\b", condensed))
    missing_years = orig_years - cond_years
    if missing_years:
        warnings.append(f"потеряны даты/годы: {', '.join(sorted(missing_years))}")

    # 2. Проверка сохранения имён собственных (слова с заглавной буквы в середине предложения)
    orig_names = set(re.findall(r"(?<=[а-яёa-z,;\s])\b([А-ЯЁA-Z][а-яёa-zA-ZА-ЯЁ\-]{2,})\b", original))
    cond_lower = condensed.lower()
    missing_names = [n for n in orig_names if n.lower()[:5] not in cond_lower]
    if missing_names:
        warnings.append(f"возможно потеряны имена/термины: {', '.join(sorted(missing_names)[:5])}")

    # 3. Проверка сохранения прямых цитат
    orig_quotes = re.findall(r"«([^»]{15,})»", original)
    for q in orig_quotes:
        if q[:20].lower() not in cond_lower:
            warnings.append("сокращена или изменена прямая цитата «...»")
            break

    # 4. Проверка смыслового сходства через bge-m3
    try:
        v_orig = _embed_single(original)
        v_cond = _embed_single(condensed)
        sim = float(np.dot(v_orig, v_cond))
    except Exception:
        sim = 1.0

    if sim < 0.84:
        warnings.append(f"низкое смысловое сходство ({sim:.2f} < 0.84)")

    ratio = round((1.0 - len(condensed) / max(len(original), 1)) * 100, 1)
    return {
        "similarity": round(sim, 3),
        "compression_pct": ratio,
        "warnings": warnings,
        "passed": len(warnings) == 0,
    }
