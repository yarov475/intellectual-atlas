import datetime
import json
import re
import sqlite3
from pathlib import Path
import numpy as np
import requests
from sklearn.cluster import AgglomerativeClustering

from atlas.config import BASE_DIR, EMBEDDINGS_DIR, LLM_MODEL
from atlas.db import log_audit

TOPICS_OBSIDIAN_DIR = BASE_DIR / "exports" / "obsidian" / "План_статей"
OLLAMA_GENERATE_URL = "http://localhost:11434/api/generate"


def _name_cluster_with_llm(sample_items: list[str]) -> dict:
    digest = "\n".join(f"- {t[:320]}" for t in sample_items[:8])
    prompt = f"""Ты — научный редактор. Перед тобой группа близких по смыслу тезисов и фрагментов одного автора (философа, специалиста по антропотехнике, музыке и этике ИИ).
Придумай для этой группы концепцию будущей научной статьи и верни СТРОГО валидный JSON:
1. "article_title": точное академическое название будущей статьи (без кавычек).
2. "core_problem": центральная научная проблема или гипотеза статьи (2 предложения).
3. "target_journal_profile": профиль издания (например: "Философия науки и техники", "Философская антропология", "Культурология и медиа").

Фрагменты кластера:
{digest}

Формат JSON:
{{"article_title": "...", "core_problem": "...", "target_journal_profile": "..."}}"""

    resp = requests.post(
        OLLAMA_GENERATE_URL,
        json={
            "model": LLM_MODEL,
            "prompt": prompt,
            "format": "json",
            "stream": False,
            "options": {"temperature": 0.2, "num_ctx": 4096},
        },
        timeout=120,
    )
    resp.raise_for_status()
    return json.loads(resp.json().get("response", "{}"))


def cluster_ideas_into_articles(
    conn: sqlite3.Connection,
    num_articles: int = 10,
    outside_phd_only: bool = True,
) -> Path:
    """
    Группирует все извлечённые идеи (и привязанные к ним фрагменты архива/эфиров)
    в тематические кластеры — готовые заготовки отдельных научных статей,
    и раскладывает их в exports/obsidian/План_статей/.
    """
    TOPICS_OBSIDIAN_DIR.mkdir(parents=True, exist_ok=True)
    # Очищаем старые карточки плана статей перед пересборкой
    for old_md in TOPICS_OBSIDIAN_DIR.glob("*.md"):
        old_md.unlink()

    baseline_row = conn.execute("SELECT id FROM files WHERE is_baseline = 1 LIMIT 1").fetchone()
    base_id = baseline_row["id"] if baseline_row else -1

    query = """
        SELECT ei.id, ei.block_id, ei.idea_title, ei.thesis,
               tb.content, tb.locator, f.file_name, f.source_container
        FROM extracted_ideas ei
        JOIN text_blocks tb ON ei.block_id = tb.id
        JOIN files f ON tb.file_id = f.id
    """
    params: tuple = ()
    if outside_phd_only and base_id != -1:
        query += " WHERE f.id != ?"
        params = (base_id,)

    rows = conn.execute(query, params).fetchall()
    valid_rows: list[sqlite3.Row] = []
    vecs: list[np.ndarray] = []

    for r in rows:
        vf = EMBEDDINGS_DIR / f"block_{r['block_id']}.npy"
        if vf.exists():
            valid_rows.append(r)
            vecs.append(np.load(vf))

    if len(valid_rows) < 4:
        raise RuntimeError("Недостаточно векторизованных идей для кластеризации.")

    n_clusters = min(num_articles, max(2, len(valid_rows) // 3))
    matrix = np.vstack(vecs)

    print(f"[INFO] Тематическая кластеризация {len(valid_rows)} идей на {n_clusters} будущих статей...")
    clustering = AgglomerativeClustering(n_clusters=n_clusters, metric="cosine", linkage="average")
    labels = clustering.fit_predict(matrix)

    clusters: dict[int, list[sqlite3.Row]] = {}
    for lbl, r in zip(labels, valid_rows):
        clusters.setdefault(int(lbl), []).append(r)

    now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    index_lines = [
        "# Портфель будущих статей (автоматическая тематическая раскладка)",
        "",
        f"**Дата сборки:** {now_str}",
        f"**Всего распределено идей:** {len(valid_rows)}",
        f"**Сформировано тематических групп (статей):** {len(clusters)}",
        "",
        "| № | Тема будущей статьи | Профиль | Идей в группе | Карточка |",
        "| :--- | :--- | :--- | :---: | :--- |",
    ]

    sorted_clusters = sorted(clusters.items(), key=lambda x: -len(x))

    for idx, (cid, items) in enumerate(sorted_clusters, 1):
        samples = [f"{it['idea_title']}: {it['thesis']}" for it in items]
        print(f"  -> [{idx}/{len(clusters)}] Формулировка темы для группы ({len(items)} идей)...")
        try:
            meta = _name_cluster_with_llm(samples)
        except Exception:
            meta = {}

        title = str(meta.get("article_title") or f"Тематический цикл №{idx}: {items['idea_title']}").strip()
        problem = str(meta.get("core_problem") or "").strip()
        profile = str(meta.get("target_journal_profile") or "Философия и культура").strip()

        safe_slug = re.sub(r'[<>:"/\\|?*]', "", title)[:75].strip()
        card_filename = f"Статья_{idx:02d}__{safe_slug}.md"

        card_lines = [
            "---",
            'genre: "Заготовка статьи"',
            f'article_title: "{title}"',
            f'journal_profile: "{profile}"',
            f"ideas_count: {len(items)}",
            'tags: ["план_статей", "кластер_идей"]',
            "---",
            "",
            f"# {title}",
            "",
            f"- **Профиль издания:** {profile}",
            f"- **Накоплено идей и фрагментов:** {len(items)}",
            f"- **Центральная проблема:** {problem}",
            "",
            "---",
            "",
            "## Собранные идеи и строительные блоки",
            "",
        ]

        for j, it in enumerate(items, 1):
            src_kind = "Медиаархив (эфир)" if it["source_container"] == "media_archive" else "Текст / черновик"
            card_lines.append(f"### {j}. [[{it['idea_title']}]]")
            card_lines.append(f"- **Тезис:** {it['thesis']}")
            card_lines.append(f"- **Источник ({src_kind}):** `{it['file_name']}` ({it['locator']})")
            card_lines.append(f"> {it['content']}")
            card_lines.append("")

        (TOPICS_OBSIDIAN_DIR / card_filename).write_text("\n".join(card_lines), encoding="utf-8")
        index_lines.append(f"| {idx} | **{title}** | {profile} | {len(items)} | [[{card_filename[:-3]}]] |")

    index_path = TOPICS_OBSIDIAN_DIR / "00_Портфель_будущих_статей.md"
    index_path.write_text("\n".join(index_lines), encoding="utf-8")

    log_audit(conn, "IDEAS_CLUSTERED_ARTICLES", str(index_path.relative_to(BASE_DIR)), f"Кластеров: {len(clusters)}")
    conn.commit()
    return index_path
