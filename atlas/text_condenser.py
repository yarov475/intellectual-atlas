import datetime
from pathlib import Path
import docx
import requests

from atlas.condenser_guard import verify_condensed_paragraph
from atlas.config import BASE_DIR

OLLAMA_GENERATE_URL = "http://localhost:11434/api/generate"
EDITOR_MODEL = "qwen2.5-coder:14b"  # Отлично держит структуру и академический стиль; можно заменить на gemma4:e4b


def _condense_single_block(text: str) -> str:
    prompt = f"""Выступи как строгий научный редактор академической монографии.
Сократи следующий абзац на 25–40%, удалив «воду»: канцелярит, вводные штампы («следует отметить», «в рамках данного исследования», «представляется важным»), тавтологию и многословие.

ЖЁСТКИЕ ПРАВИЛА:
1. Сохрани ВСЕ философские и научные термины, понятия и категории.
2. Сохрани ВСЕ фамилии исследователей, названия трудов, даты и числа.
3. Не меняй и не обрезай прямые цитаты в кавычках «...».
4. Сохрани авторскую логику, тезис и аргументацию. Ничего не придумывай от себя.
5. Верни ТОЛЬКО отредактированный абзац без вступлений и пояснений.

Исходный текст:
{text}"""

    resp = requests.post(
        OLLAMA_GENERATE_URL,
        json={
            "model": EDITOR_MODEL,
            "prompt": prompt,
            "stream": False,
            "options": {"temperature": 0.15},
        },
        timeout=120,
    )
    resp.raise_for_status()
    return resp.json().get("response", "").strip()


def condense_docx_to_markdown(
    docx_path: Path,
    max_paragraphs: int = 30,
    min_para_chars: int = 180,
) -> Path:
    """
    Читает выбранный .docx, сжимает длинные абзацы, проверяет их через condenser_guard
    и сохраняет сравнительный черновик в exports/obsidian/Монография_чистовик/.
    """
    out_dir = BASE_DIR / "exports" / "obsidian" / "Монография_чистовик"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / f"{docx_path.stem[:70]}__без_воды.md"

    doc = docx.Document(str(docx_path))
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    lines = [
        f"# Редактура без «воды»: {docx_path.name}",
        "",
        f"- **Дата обработки:** {now}",
        f"- **Модель редактора:** `{EDITOR_MODEL}`",
        f"- **Оригинал:** `{docx_path}`",
        "",
        "---",
        "",
    ]

    processed = 0
    total_orig_chars = 0
    total_new_chars = 0

    for idx, para in enumerate(doc.paragraphs, 1):
        raw = " ".join(para.text.split()).strip()
        if not raw:
            continue

        style = (para.style.name or "").lower() if para.style else ""
        if "heading" in style or "заголовок" in style:
            lines.append(f"## {raw}")
            lines.append("")
            continue

        # Короткие абзацы (менее 180 символов) не трогаем — оставляем как есть
        if len(raw) < min_para_chars or processed >= max_paragraphs:
            lines.append(raw)
            lines.append("")
            continue

        processed += 1
        print(f"  -> редактура абзаца #{idx} ({processed}/{max_paragraphs})...")
        condensed = _condense_single_block(raw)
        check = verify_condensed_paragraph(raw, condensed)

        total_orig_chars += len(raw)
        total_new_chars += len(condensed)

        status_badge = "✅ OK" if check["passed"] else f"⚠️ ПРОВЕРИТЬ ({'; '.join(check['warnings'])})"

        lines.append(f"### Абзац #{idx} | Сжатие: **{check['compression_pct']}%** | Смысл: `{check['similarity']}` | {status_badge}")
        lines.append(f"**Чистовик (без воды):**\n{condensed}")
        lines.append("")
        lines.append(f"<details><summary>Показать оригинал ({len(raw)} симв.)</summary>\n\n{raw}\n</details>")
        lines.append("")

    overall_saved = round((1.0 - total_new_chars / max(total_orig_chars, 1)) * 100, 1)
    lines.insert(5, f"- **Обработано длинных абзацев:** {processed} (среднее сокращение объёма: **{overall_saved}%**)")

    out_file.write_text("\n".join(lines), encoding="utf-8")
    return out_file
