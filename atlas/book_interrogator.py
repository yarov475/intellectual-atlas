import base64
import datetime
import json
import re
import sqlite3
from pathlib import Path

import pymupdf as fitz
import numpy as np
import requests

from atlas.config import BASE_DIR, EMBEDDINGS_DIR, EMBED_MODEL, LLM_MODEL, OBSIDIAN_DIR, OLLAMA_EMBED_URL
from atlas.db import log_audit
from atlas.docx_exporter import export_markdown_to_gost_docx

BOOK_DIALOGUE_DIR = OBSIDIAN_DIR / "Диалог_с_книгами"
IDEAS_OBSIDIAN_DIR = OBSIDIAN_DIR / "Идеи"
OLLAMA_GENERATE_URL = "http://localhost:11434/api/generate"


def _extract_pdf_annotations_and_pages(book_path: Path) -> tuple[list[tuple[int, str, str]], list[tuple[int, str]]]:
    """
    1. Извлекает личные выделения маркером, подчёркивания и заметки из PDF (page.annots()),
       а при наличии рукописных росчерков пером (Ink) подключает локальную VLM.
    2. Возвращает (user_highlights, all_page_chunks).
    """
    user_highlights: list[tuple[int, str, str]] = []  # (page_num, kind_note, text)
    pages_blocks: list[tuple[int, str]] = []

    if book_path.suffix.lower() == ".pdf":
        doc = fitz.open(str(book_path))
        for page_num, page in enumerate(doc, 1):
            has_ink = False
            for annot in page.annots() or []:
                atype = annot.type  # 8=Highlight, 9=Underline, 15=Ink, 0=Text, 2=FreeText
                note_txt = (annot.info.get("content") or "").strip()
                if atype in (8, 9):
                    clip_txt = re.sub(r"\s+", " ", page.get_textbox(annot.rect) or "").strip()
                    if len(clip_txt) >= 15:
                        kind = "Выделено маркером в PDF" if atype == 8 else "Подчёркнуто в PDF"
                        if note_txt:
                            kind += f" (заметка: {note_txt})"
                        user_highlights.append((page_num, kind, clip_txt))
                elif atype in (0, 2) and note_txt:
                    user_highlights.append((page_num, "Заметка на полях PDF", note_txt))
                elif atype == 15:
                    has_ink = True

            # Если на странице есть рукописные росчерки стилусом/пером — уточняем через VLM
            if has_ink:
                try:
                    pix = page.get_pixmap(dpi=140)
                    b64 = base64.b64encode(pix.tobytes("png")).decode("ascii")
                    resp = requests.post(
                        OLLAMA_GENERATE_URL,
                        json={
                            "model": LLM_MODEL,
                            "prompt": "Перепиши дословно фрагменты текста на этой странице, отмеченные пером, скобками или выделением на полях.",
                            "images": [b64],
                            "stream": False,
                            "options": {"temperature": 0.05},
                        },
                        timeout=90,
                    )
                    resp.raise_for_status()
                    vlm_txt = re.sub(r"\s+", " ", resp.json().get("response", "")).strip()
                    if len(vlm_txt) >= 20:
                        user_highlights.append((page_num, "Рукописная пометка в PDF (VLM)", vlm_txt))
                except Exception:
                    pass

            raw = re.sub(r"\s+", " ", page.get_text("text") or "").strip()
            if len(raw) < 120:
                continue
            for start in range(0, len(raw), 750):
                chunk = raw[start : start + 950].strip()
                if len(chunk) >= 150:
                    pages_blocks.append((page_num, chunk))
    else:
        from docx import Document
        doc = Document(str(book_path))
        for idx, p in enumerate(doc.paragraphs, 1):
            clean = re.sub(r"\s+", " ", p.text).strip()
            if len(clean) >= 120:
                pages_blocks.append((max(1, idx // 4), clean[:1200]))

    return user_highlights, pages_blocks


def _guess_book_gost(first_pages_text: str, fallback_name: str) -> str:
    prompt = f"""Извлеки выходные данные книги из текста её первых страниц и составь библиографическую запись строго по ГОСТ Р 7.0.5-2008 (без // для монографии).
Если данных не хватает, верни название: {fallback_name}.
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
    prompt = f"""Ты — научный ассистент философа. Сопоставь тезис автора с отрывком из новой книги и верни СТРОГО валидный JSON:
1. "stance": одно из четырёх значений:
   - "SUPPORTS" (подтверждает, подкрепляет или даёт пример для идеи автора)
   - "REFUTES" (опровергает, критикует или ставит под сомнение тезис автора)
   - "EXTENDS" (вводит новый термин или ракурс, развивающий идею автора)
   - "IRRELEVANT" (совпадение случайное)
2. "commentary": 1–2 предложения, как использовать эту цитату.

Идея автора: «{idea_title}: {idea_thesis}»
Цитата из книги: «{book_quote[:750]}»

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


def _attach_argument_to_db_and_idea_card(
    conn: sqlite3.Connection,
    book_file_id: int,
    gost_ref: str,
    book_stem: str,
    stance: str,
    page_num: int,
    quote: str,
    commentary: str,
    idea_title: str,
    now_iso: str,
) -> None:
    """Записывает аргумент ЗА/ПРОТИВ в таблицу citations и дописывает блок полемики в карточку идеи Obsidian."""
    cit_type = "book_argument_support" if stance == "SUPPORTS" else "book_argument_refute"
    conn.execute(
        """
        INSERT INTO citations (file_id, citation_type, locator, quote_text, short_ref, full_gost_ref, context_snippet, extracted_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            book_file_id,
            cit_type,
            f"стр. {page_num} [{stance}]",
            quote,
            f"{book_stem}, с. {page_num}",
            gost_ref,
            f"К идее «{idea_title}»: {commentary}",
            now_iso,
        ),
    )

    if not IDEAS_OBSIDIAN_DIR.exists():
        return
    safe_idea = re.sub(r'[<>:"/\\|?*]', "", idea_title)[:80].strip()
    for md_card in IDEAS_OBSIDIAN_DIR.glob(f"*{safe_idea[:35]}*.md"):
        existing = md_card.read_text(encoding="utf-8")
        marker = f"{book_stem}, с. {page_num}"
        if marker in existing:
            continue
        badge = "✅ Подтверждение из книги" if stance == "SUPPORTS" else "⚔️ Контраргумент / полемика из книги"
        addition = (
            f"\n\n### {badge}: [[Разбор__{book_stem}]] (стр. {page_num})\n"
            f"- **Комментарий:** {commentary}\n"
            f"> «{quote}» *(ГОСТ: {gost_ref} — С. {page_num})*\n"
        )
        md_card.write_text(existing + addition, encoding="utf-8")
        break


def interrogate_single_book(conn: sqlite3.Connection, book_path: Path, top_matches: int = 35) -> Path:
    BOOK_DIALOGUE_DIR.mkdir(parents=True, exist_ok=True)
    user_highlights, pages_blocks = _extract_pdf_annotations_and_pages(book_path)
    if not pages_blocks and not user_highlights:
        raise RuntimeError(f"Не удалось извлечь текст из {book_path.name}.")

    first_text = "\n".join(t for _, t in pages_blocks[:12])
    gost_ref = _guess_book_gost(first_text, book_path.stem)
    now_iso = datetime.datetime.now().isoformat(timespec="seconds")

    # Регистрируем книгу в таблице files как reference_library
    from atlas.doc_inspector import compute_file_sha256
    sha = compute_file_sha256(book_path)
    conn.execute(
        """
        INSERT OR IGNORE INTO files
        (rel_path, file_name, extension, size_bytes, sha256, source_container, normalized_stem, first_seen_at, last_seen_at)
        VALUES (?, ?, ?, ?, ?, 'reference_library', ?, ?, ?)
        """,
        (str(book_path), book_path.name, book_path.suffix.lower(), book_path.stat().st_size, sha, book_path.stem.lower(), now_iso, now_iso),
    )
    conn.commit()
    book_file_id = conn.execute("SELECT id FROM files WHERE sha256 = ?", (sha,)).fetchone()["id"]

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
    print(f"[INFO] Книга «{book_path.name}»: {len(pages_blocks)} фрагментов + {len(user_highlights)} ваших выделений PDF...")

    candidates: list[tuple[float, int, str, sqlite3.Row, str]] = []

    # 1. Высший приоритет (score = 1.0) для личных выделений и заметок читателя в PDF
    for h_page, h_kind, h_txt in user_highlights:
        resp = requests.post(OLLAMA_EMBED_URL, json={"model": EMBED_MODEL, "input": h_txt[:1500]}, timeout=30)
        resp.raise_for_status()
        vec = np.array(resp.json()["embeddings"], dtype=np.float32).reshape(-1)
        norm = np.linalg.norm(vec)
        if norm > 0:
            vec = vec / norm
        best_i = int(np.argmax(idea_mat @ vec))
        candidates.append((1.0, h_page, h_txt, idea_rows[best_i], h_kind))

    # 2. Пакетная индексация всех страниц книги (батчами по 16)
    batch_size = 16
    for i in range(0, len(pages_blocks), batch_size):
        batch = pages_blocks[i : i + batch_size]
        texts = [item[1] for item in batch]
        resp = requests.post(OLLAMA_EMBED_URL, json={"model": EMBED_MODEL, "input": texts}, timeout=90)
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
                candidates.append((best_sc, p_num, p_txt, idea_rows[best_i], "Семантический поиск"))

    candidates.sort(key=lambda x: x[0], reverse=True)

    dedup_cands: list[tuple[float, int, str, sqlite3.Row, str]] = []
    page_counts: dict[int, int] = {}
    for item in candidates:
        pg = item[1]
        if item[0] == 1.0 or page_counts.get(pg, 0) < 2:
            dedup_cands.append(item)
            page_counts[pg] = page_counts.get(pg, 0) + 1
        if len(dedup_cands) >= top_matches:
            break

    print(f"[INFO] Отобрано {len(dedup_cands)} пересечений (включая личные выделения PDF). Классификация ЗА/ПРОТИВ...")

    grouped: dict[str, list[dict]] = {"SUPPORTS": [], "REFUTES": [], "EXTENDS": []}
    for sc, p_num, p_txt, ir, origin_badge in dedup_cands:
        try:
            verdict = _classify_book_passage(ir["idea_title"], ir["thesis"], p_txt)
        except Exception:
            continue
        stance = str(verdict.get("stance") or "IRRELEVANT").upper()
        # Личные выделения читателя сохраняем даже если модель пометила IRRELEVANT (переводим в EXTENDS)
        if stance == "IRRELEVANT" and sc == 1.0:
            stance = "EXTENDS"
        if stance in grouped:
            comm = str(verdict.get("commentary") or "").strip()
            grouped[stance].append(
                {
                    "page": p_num,
                    "score": round(sc, 3),
                    "origin": origin_badge,
                    "quote": p_txt,
                    "idea_title": ir["idea_title"],
                    "idea_thesis": ir["thesis"],
                    "commentary": comm,
                }
            )
            if stance in ("SUPPORTS", "REFUTES"):
                _attach_argument_to_db_and_idea_card(
                    conn, book_file_id, gost_ref, book_path.stem, stance, p_num, p_txt, comm, ir["idea_title"], now_iso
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
        f"- Дата анализа: {now_str}",
        f"- Библиографическая запись (ГОСТ): {gost_ref}",
        f"- Подтверждений ваших идей: {len(grouped['SUPPORTS'])} | Опровержений / полемики: {len(grouped['REFUTES'])} | Развитий: {len(grouped['EXTENDS'])}",
        "",
        "---",
        "",
    ]

    sections_meta = [
        ("REFUTES", "⚔️ 1. Контраргументы и опровержения ваших тезисов (для научной полемики)"),
        ("SUPPORTS", "✅ 2. Аргументы и цитаты в подтверждение ваших идей"),
        ("EXTENDS", "💡 3. Новые концепты, личные выделения PDF и расширения мыслей"),
    ]

    for key, heading in sections_meta:
        items = grouped[key]
        md.append(f"## {heading} ({len(items)})")
        md.append("")
        if not items:
            md.append("В этой категории значимых совпадений не выявлено.\n")
            continue
        for idx, it in enumerate(items, 1):
            md.append(f"### {idx}. Стр. {it['page']} [{it['origin']}] — к идее [[{it['idea_title']}]] (сходство {it['score']})")
            md.append(f"- Ваш тезис: {it['idea_thesis']}")
            md.append(f"- Как использовать: {it['commentary']}")
            md.append(f"> «{it['quote']}» (См.: {gost_ref} — С. {it['page']})")
            md.append("")

    safe_slug = re.sub(r'[<>:"/\\|?*]', "", book_path.stem)[:75].strip()
    out_md = BOOK_DIALOGUE_DIR / f"Разбор__{safe_slug}.md"
    out_md.write_text("\n".join(md), encoding="utf-8")

    # Автоматическое дублирование разбора книги в .docx по ГОСТ
    export_markdown_to_gost_docx(out_md)

    log_audit(conn, "BOOK_INTERROGATED", str(out_md.relative_to(BASE_DIR)), f"Книга: {book_path.name}")
    conn.commit()
    return out_md


def interrogate_new_book(conn: sqlite3.Connection, target_path: Path, top_matches: int = 35) -> list[Path]:
    """Поддерживает как одиночный файл книги, так и рекурсивный обход целой папки книг."""
    results: list[Path] = []
    if target_path.is_dir():
        book_files = [
            p for p in sorted(target_path.rglob("*"))
            if p.is_file() and p.suffix.lower() in (".pdf", ".docx")
        ]
        print(f"[INFO] Рекурсивный обход папки «{target_path}»: найдено {len(book_files)} книг.")
        for bf in book_files:
            try:
                results.append(interrogate_single_book(conn, bf, top_matches=top_matches))
            except Exception as exc:
                print(f"[WARN] Пропущена книга {bf.name}: {exc}")
    else:
        results.append(interrogate_single_book(conn, target_path, top_matches=top_matches))
    return results
