import datetime
import difflib
import re
import sqlite3
from pathlib import Path
from docx import Document
import numpy as np
from pypdf import PdfReader
import requests

from atlas.config import BASE_DIR, EMBEDDINGS_DIR, EMBED_MODEL, OLLAMA_EMBED_URL
from atlas.db import log_audit

EVOLUTION_DIR = BASE_DIR / "exports" / "obsidian" / "Эволюция_и_противоречия"


def _load_or_embed_paragraphs(conn: sqlite3.Connection, file_path: Path) -> tuple[list[str], np.ndarray]:
    """
    Если файл уже есть в базе archive.db — мгновенно загружает его готовые абзацы и векторы с диска (0.1 сек).
    Если файл внешний и новый — извлекает абзацы и считает эмбеддинги батчами по 12 шт.
    """
    row = conn.execute("SELECT id FROM files WHERE file_name = ? LIMIT 1", (file_path.name,)).fetchone()
    if row:
        blocks = conn.execute(
            "SELECT id, content FROM text_blocks WHERE file_id = ? ORDER BY block_index",
            (row["id"],),
        ).fetchall()
        texts: list[str] = []
        vecs: list[np.ndarray] = []
        for b in blocks:
            vf = EMBEDDINGS_DIR / f"block_{b['id']}.npy"
            if vf.exists():
                texts.append(b["content"])
                vecs.append(np.load(vf))
        if texts:
            return texts, np.vstack(vecs)

    # Извлечение для нового внешнего файла
    ext = file_path.suffix.lower()
    paras: list[str] = []
    if ext == ".docx":
        doc = Document(str(file_path))
        for p in doc.paragraphs:
            t = re.sub(r"\s+", " ", p.text).strip()
            if len(t) >= 80:
                paras.append(t)
    elif ext == ".pdf":
        reader = PdfReader(str(file_path))
        for page in reader.pages:
            raw = page.extract_text() or ""
            for chunk in raw.split("\n\n"):
                t = re.sub(r"\s+", " ", chunk).strip()
                if len(t) >= 90:
                    paras.append(t)
    else:
        raw = file_path.read_text(encoding="utf-8", errors="ignore")
        for chunk in raw.split("\n\n"):
            t = re.sub(r"\s+", " ", chunk).strip()
            if len(t) >= 80:
                paras.append(t)

    all_vecs: list[np.ndarray] = []
    for i in range(0, len(paras), 12):
        chunk = [t[:1200] for t in paras[i : i + 12]]
        resp = requests.post(OLLAMA_EMBED_URL, json={"model": EMBED_MODEL, "input": chunk}, timeout=60)
        resp.raise_for_status()
        arr = np.array(resp.json()["embeddings"], dtype=np.float32)
        norms = np.linalg.norm(arr, axis=1, keepdims=True)
        norms[norms == 0] = 1.0
        all_vecs.append(arr / norms)

    return paras, np.vstack(all_vecs)


def _quick_diff_summary(old_txt: str, new_txt: str) -> str:
    """Мгновенно (без LLM) выделяет ключевые добавленные/удалённые фразы между редакциями."""
    old_words = old_txt.split()
    new_words = new_txt.split()
    sm = difflib.SequenceMatcher(None, old_words, new_words)
    added_phrases: list[str] = []
    for tag, _i1, _i2, j1, j2 in sm.get_opcodes():
        if tag in ("insert", "replace") and (j2 - j1) >= 2:
            added_phrases.append(" ".join(new_words[j1:j2]))
    if added_phrases:
        return "Внесены уточнения: «" + " ... ".join(added_phrases[:3])[:220] + "»"
    return "Стилистическая правка порядка слов и формулировки."


def compare_two_versions(conn: sqlite3.Connection, old_file: Path, new_file: Path) -> Path:
    """Мгновенно сравнивает две версии документа (v1 vs v2) по готовым векторам и формирует отчёт."""
    EVOLUTION_DIR.mkdir(parents=True, exist_ok=True)
    old_paras, old_mat = _load_or_embed_paragraphs(conn, old_file)
    new_paras, new_mat = _load_or_embed_paragraphs(conn, new_file)

    if not old_paras or not new_paras:
        raise RuntimeError("Не удалось извлечь абзацы из одного из сравниваемых файлов.")

    print(f"[INFO] Матричное сравнение: {old_file.name} ({len(old_paras)} абз.) vs {new_file.name} ({len(new_paras)} абз.)...")
    sim_matrix = new_mat @ old_mat.T

    added_blocks: list[tuple[int, str]] = []
    revised_blocks: list[tuple[int, float, str, str, str]] = []
    matched_old_indices: set[int] = set()
    unchanged_count = 0

    for n_idx, n_txt in enumerate(new_paras):
        row_sims = sim_matrix[n_idx]
        best_o = int(np.argmax(row_sims))
        best_sim = float(row_sims[best_o])

        if best_sim >= 0.94:
            unchanged_count += 1
            matched_old_indices.add(best_o)
        elif best_sim >= 0.72:
            matched_old_indices.add(best_o)
            summary = _quick_diff_summary(old_paras[best_o], n_txt)
            revised_blocks.append((n_idx + 1, round(best_sim, 3), old_paras[best_o], n_txt, summary))
        else:
            added_blocks.append((n_idx + 1, n_txt))

    removed_blocks: list[tuple[int, str]] = []
    for o_idx, o_txt in enumerate(old_paras):
        if o_idx not in matched_old_indices and float(np.max(sim_matrix[:, o_idx])) < 0.72:
            removed_blocks.append((o_idx + 1, o_txt))

    now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    md = [
        "# Сравнение редакций документа (История изменений)",
        "",
        f"- **Дата сравнения:** {now_str}",
        f"- **Старая версия (А):** `{old_file.name}` ({len(old_paras)} абз.)",
        f"- **Новая версия (Б):** `{new_file.name}` ({len(new_paras)} абз.)",
        f"- **Без изменений:** {unchanged_count} | **Переработано:** {len(revised_blocks)} | **Добавлено нового:** {len(added_blocks)} | **Удалено из старой:** {len(removed_blocks)}",
        "",
        "---",
        "",
        f"## 🟢 1. Что добавилось в новой версии ({len(added_blocks)})",
        "",
    ]
    for idx, txt in added_blocks:
        md.append(f"### Новый абзац №{idx}")
        md.append(f"> {txt}\n")

    md.extend(["---", "", f"## 🟡 2. Переработанные фрагменты ({len(revised_blocks)})", ""])
    for idx, sc, o_t, n_t, summ in revised_blocks:
        md.append(f"### Абзац №{idx} (сходство `{sc}`)")
        md.append(f"- **Суть правки:** _{summ}_")
        md.append(f"- **Было:** {o_t[:350]}...")
        md.append(f"- **Стало:** {n_t[:350]}...\n")

    md.extend(["---", "", f"## 🔴 3. Что удалено из старой версии ({len(removed_blocks)})", ""])
    for idx, txt in removed_blocks:
        md.append(f"### Удалённый абзац №{idx} (из старой редакции)")
        md.append(f"> {txt}\n")

    safe_name = re.sub(r'[<>:"/\\|?*]', "", f"{old_file.stem}__VS__{new_file.stem}")[:85]
    out_md = EVOLUTION_DIR / f"Diff__{safe_name}.md"
    out_md.write_text("\n".join(md), encoding="utf-8")

    log_audit(conn, "VERSIONS_COMPARED", str(out_md.relative_to(BASE_DIR)), f"+{len(added_blocks)} / -{len(removed_blocks)} / ~{len(revised_blocks)}")
    conn.commit()
    return out_md
