import datetime
import re
import sqlite3
from pathlib import Path
import requests

from atlas.citation_advisor import suggest_citations_for_draft
from atlas.config import BASE_DIR, LLM_MODEL
from atlas.db import log_audit
from atlas.search_engine import semantic_search

ASSEMBLER_OBSIDIAN_DIR = BASE_DIR / "exports" / "obsidian" / "Сборка_статей"
OLLAMA_GENERATE_URL = "http://localhost:11434/api/generate"


def _generate_outline_with_llm(topic: str, ideas_digest: str, blocks_digest: str) -> str:
    prompt = f"""Ты — научный редактор и соавтор-методолог по философии, антропологии и этике ИИ.
На основе предоставленных идей и авторских наработок из архива составь строгий научный план-проспект будущей статьи или главы монографии на тему:
«{topic}»

Требования:
1. Предложи академическое название (и при необходимости подзаголовок).
2. Сформируй 3–4 логически связанных параграфа/раздела с кратким описанием аргументации каждого.
3. Укажи, какие именно из приведённых фрагментов и идей автора (по их номерам [Фрагмент №...]) лучше всего лягут в каждый параграф.
4. Не выдумывай чужих фактов — опирайся строго на тезисы автора.

Выделенные идеи автора:
{ideas_digest}

Релевантные авторские фрагменты из архива и эфиров:
{blocks_digest}
"""
    resp = requests.post(
        OLLAMA_GENERATE_URL,
        json={
            "model": LLM_MODEL,
            "prompt": prompt,
            "stream": False,
            "options": {"temperature": 0.25, "num_ctx": 6144},
        },
        timeout=180,
    )
    resp.raise_for_status()
    return str(resp.json().get("response", "")).strip()


def assemble_article_draft(
    conn: sqlite3.Connection,
    topic: str,
    top_blocks: int = 10,
    outside_phd_only: bool = False,
) -> Path:
    """
    Собирает конструктор новой статьи или главы монографии по заданной теме:
    - подбирает самые релевантные авторские фрагменты (из черновиков, статей и эфиров),
    - притягивает связанные карточки идей,
    - подбирает подходящие книжные цитаты (зелёный маркер) и сноски с готовым ГОСТ,
    - генерирует через локальную LLM логический план-проспект и сохраняет файл в Obsidian.
    """
    ASSEMBLER_OBSIDIAN_DIR.mkdir(parents=True, exist_ok=True)
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")

    # 1. Семантический поиск лучших фрагментов по теме
    hits = semantic_search(
        conn,
        query=topic,
        top_k=top_blocks,
        only_outside_baseline=outside_phd_only,
    )

    # 2. Подбор релевантных книжных цитат и сносок с ГОСТ
    citations = suggest_citations_for_draft(conn, draft_text=topic, top_k=6)

    # 3. Формируем дайджесты для LLM-планировщика
    ideas_lines: list[str] = []
    blocks_lines: list[str] = []

    for idx, h in enumerate(hits, 1):
        blocks_lines.append(
            f"[Фрагмент №{idx}] (Источник: {h['file_name']}, {h['locator']}, сходство: {h['score']}): {h['content'][:650]}"
        )
        if h["idea_title"]:
            ideas_lines.append(f"- **{h['idea_title']}**: {h['idea_thesis']}")

    ideas_digest = "\n".join(dict.fromkeys(ideas_lines)) or "Отдельных карточек идей по этим блокам пока не выделено."
    blocks_digest = "\n\n".join(blocks_lines) or "Фрагменты не найдены."

    print(f"[INFO] Синтез научного плана-проспекта через {LLM_MODEL}...")
    try:
        outline_md = _generate_outline_with_llm(topic, ideas_digest, blocks_digest)
    except Exception as exc:
        outline_md = f"_Не удалось сгенерировать план через LLM ({exc}). Ниже собраны все опорные материалы._"

    # 4. Собираем итоговый документ в Obsidian
    md = [
        "---",
        'genre: "Конструктор статьи / главы"',
        f'topic: "{topic}"',
        f'created_at: "{now}"',
        'tags: ["сборка_статьи", "монография", "черновик"]',
        "---",
        "",
        f"# Конструктор текста: {topic}",
        "",
        f"- **Дата сборки:** {now}",
        f"- **Режим отбора:** {'Только материалы вне защищённой PhD' if outside_phd_only else 'Весь авторский архив + эфиры'}",
        f"- **Подобрано опорных фрагментов:** {len(hits)}",
        f"- **Подобрано цитат и сносок ГОСТ:** {len(citations)}",
        "",
        "---",
        "",
        "## 1. Рекомендуемая архитектура и план-проспект",
        "",
        outline_md,
        "",
        "---",
        "",
        "## 2. Опорные авторские фрагменты (строительные блоки)",
        "",
    ]

    for idx, h in enumerate(hits, 1):
        origin_tag = "Эталон PhD" if h["is_baseline"] else "Архив / Статья / Эфир"
        md.append(f"### Фрагмент №{idx} — `{h['file_name']}` ({h['locator']}) [{origin_tag}, сходство `{h['score']}`]")
        if h["idea_title"]:
            md.append(f"- **Связанная идея:** [[{h['idea_title']}]] — _{h['idea_thesis']}_")
        md.append(f"> {h['content']}")
        md.append("")

    md.extend(
        [
            "---",
            "",
            "## 3. Релевантные цитаты из книг и сносок (с привязкой к ГОСТ)",
            "",
        ]
    )

    gost_list: list[str] = []
    for i, c in enumerate(citations, 1):
        md.append(f"### Цитата №{i} ({c['source_kind']}, {c['locator']}, сходство `{c['score']}`)")
        md.append(f"> «{c['quote_text']}»")
        md.append(f"- **Источник ГОСТ:** {c['gost']}")
        md.append("")
        if c["gost"] and "ГОСТ не привязан" not in c["gost"]:
            gost_list.append(c["gost"])

    md.extend(
        [
            "---",
            "",
            "## 4. Заготовка списка литературы (ГОСТ Р 7.0.5–2008)",
            "",
        ]
    )
    if gost_list:
        for num, ref in enumerate(sorted(set(gost_list)), 1):
            md.append(f"{num}. {ref}")
    else:
        md.append("_Добавьте фото титульных листов книг в `ocr-books`, чтобы сюда автоматически подтянулся список ГОСТ._")

    safe_topic = re.sub(r'[<>:"/\\|?*]', "", topic)[:75].strip()
    out_path = ASSEMBLER_OBSIDIAN_DIR / f"Сборка__{safe_topic}.md"
    out_path.write_text("\n".join(md), encoding="utf-8")

    log_audit(conn, "ARTICLE_ASSEMBLED", str(out_path.relative_to(BASE_DIR)), f"Тема: {topic}")
    conn.commit()
    return out_path
