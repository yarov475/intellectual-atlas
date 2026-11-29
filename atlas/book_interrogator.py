import datetime
import json
import re
import sqlite3
from pathlib import Path
import numpy as np
from pypdf import PdfReader
import requests

from atlas.config import BASE_DIR, EMBEDDINGS_DIR, EMBED_MODEL, LLM_MODEL, OLLAMA_EMBED_URL
from atlas.db import log_audit

BOOK_DIALOGUE_DIR = BASE_DIR / "exports" / "obsidian" / "Диалог_с_книгами"
OLLAMA_GENERATE_URL = "http://localhost:11434/api/generate"

def _extract_book_pages(book_path: Path) -> list[tuple[int, str]]:
    """Извлекает все смысловые фрагменты (по 700–1100 символов) с каждой страницы книги без потерь."""
    pages_blocks: list[tuple[int, str]] = []
    if book_path.suffix.lower() == ".pdf":
        import fitz  # PyMuPDF читает PDF гораздо чище и быстрее pypdf
        doc = fitz.open(str(book_path))
        for page_num, page in enumerate(doc, 1):
            raw = re.sub(r"\s+", " ", page.get_text("text") or "").strip()
            if len(raw) < 120:
                continue
            # Режем страницу на перекрывающиеся смысловые окна по ~900 символов
            step = 750
            window = 950
            for start in range(0, len(raw), step):
                chunk = raw[start : start + window].strip()
                if len(chunk) >= 150:
                    pages_blocks.append((page_num, chunk))
    else:
        from docx import Document
        doc = Document(str(book_path))
        for idx, p in enumerate(doc.paragraphs, 1):
            clean = re.sub(r"\s+", " ", p.text).strip()
            if len(clean) >= 120:
                pages_blocks.append((max(1, idx // 4), clean[:1200]))
    return pages_blocks


def _guess_book_gost(first_pages_text: str, fallback_name: str) -> str:
    prompt = f"""Извлеки выходные данные книги из текста её первых страниц и составь библиографическую запись по ГОСТ Р 7.0.5-2008.
Если данных не хватает, верни краткое название: {fallback_name}.
Текст первых страниц:
{first_pages_text[:2500]}"""
    try:
        resp = requests.post(
            OLLAMA_GENERATE_URL,
            json={"model": LLM_MODEL, "prompt": prompt, "stream": False, "options": {"temperature": 0.1}},
            timeout=60,
        )
        resp.raise_for_status()
        return str(resp.json().get("response", fallback_name)).strip()
    except Exception:
        return fallback_name


def _classify_book_passage(idea_title: str, idea_thesis: str, book_quote: str) -> dict:
    prompt = f"""Ты — научный ассистент философа. Сопоставь тезис автора с отрывком из новой научной книги и верни СТРОГО валидный JSON:
1. "stance": одно из четырёх значений:
   - "SUPPORTS" (отрывок книги подтверждает, подкрепляет или даёт пример для идеи автора)
   - "REFUTES" (отрывок книги опровергает, критикует или ставит под сомнение тезис автора)
   - "EXTENDS" (отрывок вводит новый термин или ракурс, развивающий идею автора)
   - "IRRELEVANT" (совпадение чисто случайное, по существу связи нет)
2. "commentary": 1–2 предложения, как именно использовать эту цитату (для подкрепления аргумента или для научной полемики).

Идея автора: «{idea_title}: {idea_thesis}»
Цитата из книги: «{book_quote[:700]}»

Формат JSON:
{{"stance": "SUPPORTS", "commentary": "..."}}"""

    resp = requests.post(
        OLLAMA_GENERATE_URL,
        json={
            "model": LLM_MODEL,
            "prompt": prompt,
            "format": "json",
            "stream": False,
            "options": {"temperature": 0.1, "num_ctx": 4096},
        },
        timeout=90,
    )
    resp.raise_for_status()
    return json.loads(resp.json().get("response", "{}"))


def interrogate_new_book(conn: sqlite3.Connection, book_path: Path, top_matches: int = 35) -> Path:
    """
    Анализирует новую книгу (.pdf/.docx) сквозь призму всех идей автора (extracted_ideas)
    и находит точные цитаты с номерами страниц, которые ПОДТВЕРЖДАЮТ, ОПРОВЕРГАЮТ или РАСШИРЯЮТ идеи.
    """
    BOOK_DIALOGUE_DIR.mkdir(parents=True, exist_ok=True)
    pages_blocks = _extract_book_pages(book_path)
    if not pages_blocks:
        raise RuntimeError("Не удалось извлечь текст из книги (возможно, это скан без текстового слоя).")

    first_text = "\n".join(t for _, t in pages_blocks[:12])
    gost_ref = _guess_book_gost(first_text, book_path.stem)

    # Загружаем векторы всех авторских идей
    ideas = conn.execute("SELECT id, block_id, idea_title, thesis FROM extracted_ideas").fetchall()
    idea_rows: list[sqlite3.Row] = []
    idea_vecs: list[np.ndarray] = []
    for ir in ideas:
        vf = EMBEDDINGS_DIR / f"block_{ir['block_id']}.npy"
        if vf.exists():
            idea_rows.append(ir)
            idea_vecs.append(np.load(vf))

    if not idea_rows:
        raise RuntimeError("В базе пока нет векторизованных идей (сначала выполните analyze и ideas).")

    idea_mat = np.vstack(idea_vecs)
    print(f"[INFO] Индексация новой книги «{book_path.name}» ({len(pages_blocks)} фрагментов) против {len(idea_rows)} ваших идей...")

    candidates: list[tuple[float, int, str, sqlite3.Row]] = []
    batch_size = 16
    for i in range(0, len(pages_blocks), batch_size):
        batch = pages_blocks[i : i + batch_size]
        texts = [b for _, b in batch]
        resp = requests.post(
            OLLAMA_EMBED_URL,
            json={"model": EMBED_MODEL, "input": texts},
            timeout=90,
        )
        resp.raise_for_status()
        arr = np.array(resp.json()["embeddings"], dtype=np.float32)
        norms = np.linalg.norm(arr, axis=1, keepdims=True)
        norms[norms == 0] = 1.0
        arr = arr / norms

        sims_mat = arr @ idea_mat.T
        for row_idx, (p_num, p_txt) in enumerate(batch):
            sims = sims_mat[row_idx]
            best_i = int(np.argmax(sims))
            best_sc = float(sims[best_i])
            if best_sc >= 0.58:
                candidates.append((best_sc, p_num, p_txt, idea_rows[best_i]))

    candidates.sort(key=lambda x: x, reverse=True)
    # Оставляем не более 2 лучших цитат на одну страницу, чтобы не дублировать соседей
    dedup_cands: list[tuple[float, int, str, sqlite3.Row]] = []
    page_counts: dict[int, int] = {}
    for item in candidates:
        pg = item
        if page_counts.get(pg, 0) < 2:
            dedup_cands.append(item)
            page_counts[pg] = page_counts.get(pg, 0) + 1
        if len(dedup_cands) >= top_matches:
            break

    top_cands = dedup_cands
    print(f"[INFO] Отобрано {len(top_cands)} сильных пересечений (порог >= 0.58). Запуск логического анализа (ЗА / ПРОТИВ)...")


    grouped: dict[str, list[dict]] = {"SUPPORTS": [], "REFUTES": [], "EXTENDS": []}
    for sc, p_num, p_txt, ir in top_cands:
        try:
            verdict = _classify_book_passage(ir["idea_title"], ir["thesis"], p_txt)
        except Exception:
            continue
        stance = str(verdict.get("stance") or "IRRELEVANT").upper()
        if stance in grouped:
            grouped[stance].append(
                {
                    "page": p_num,
                    "score": round(sc, 3),
                    "quote": p_txt,
                    "idea_title": ir["idea_title"],
                    "idea_thesis": ir["thesis"],
                    "commentary": str(verdict.get("commentary") or "").strip(),
                }
            )

    now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    md = [
        "---",
        'genre: "Диалог с новой книгой"',
        f'source_book: "{book_path.name}"',
        'tags: ["диалог_с_книгой", "полемика", "аргументы"]',
        "---",
        "",
        f"# Интеллектуальный разбор книги: {book_path.stem}",
        "",
        f"- **Дата анализа:** {now_str}",
        f"- **Библиографическая запись (ГОСТ):** {gost_ref}",
        f"- **Подтверждений ваших идей:** {len(grouped['SUPPORTS'])} | **Опровержений / полемики:** {len(grouped['REFUTES'])} | **Развитий:** {len(grouped['EXTENDS'])}",
        "",
        "---",
        "",
    ]

    sections_meta = [
        ("REFUTES", "⚔️ 1. Контраргументы и опровержения ваших тезисов (для научной полемики)"),
        ("SUPPORTS", "✅ 2. Аргументы и цитаты в подтверждение ваших идей"),
        ("EXTENDS", "💡 3. Новые концепты и расширения ваших мыслей"),
    ]

    for key, heading in sections_meta:
        items = grouped[key]
        md.append(f"## {heading} ({len(items)})")
        md.append("")
        if not items:
            md.append("_В этой категории значимых совпадений не выявлено._\n")
            continue
        for idx, it in enumerate(items, 1):
            md.append(f"### {idx}. Стр. {it['page']} — к вашей идее [[{it['idea_title']}]] (сходство `{it['score']}`)")
            md.append(f"- **Ваш тезис:** _{it['idea_thesis']}_")
            md.append(f"- **Как использовать:** {it['commentary']}")
            md.append(f"> «{it['quote']}» *(См.: {gost_ref} — С. {it['page']})*")
            md.append("")

    safe_slug = re.sub(r'[<>:"/\\|?*]', "", book_path.stem)[:75].strip()
    out_md = BOOK_DIALOGUE_DIR / f"Разбор__{safe_slug}.md"
    out_md.write_text("\n".join(md), encoding="utf-8")

    log_audit(conn, "BOOK_INTERROGATED", str(out_md.relative_to(BASE_DIR)), f"Книга: {book_path.name}")
    conn.commit()
    return out_md
