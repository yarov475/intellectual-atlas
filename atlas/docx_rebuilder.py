import datetime
import json
import re
import sqlite3
from pathlib import Path
import xml.etree.ElementTree as ET
from docx.oxml import parse_xml

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_COLOR_INDEX
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor
import requests

from atlas.config import BASE_DIR, LLM_MODEL
from atlas.db import log_audit
from atlas.search_engine import semantic_search

OLLAMA_GENERATE_URL = "http://localhost:11434/api/generate"

COLOR_GREEN = RGBColor(0x00, 0x80, 0x00)   # Новые идеи и дополнения
COLOR_RED = RGBColor(0xCC, 0x00, 0x00)     # Кандидаты на удаление
COLOR_BLUE = RGBColor(0x00, 0x55, 0xCC)    # Откуда перенести фрагмент

def _append_real_word_footnote(doc: Document, paragraph, footnote_text: str) -> None:
    """
    Добавляет настоящую живую подстрочную сноску Word (в word/footnotes.xml и в конец абзаца)
    с автоматическим присвоением следующего свободного номера сноски.
    """
    try:
        footnotes_part = doc.part.part_related_by(
            "http://openxmlformats.org"
        )
    except KeyError:
        # Если в исходном документе не было ни одной сноски, добавляем текст в квадратных скобках
        r_fallback = paragraph.add_run(f" [{footnote_text}]")
        _format_run_preserving_footnotes(r_fallback, role="green_new", bold=False)
        return

    fn_root = footnotes_part.element
    existing_ids = [
        int(el.attrib.get(qn("w:id")))
        for el in fn_root.findall(qn("w:footnote"))
        if el.attrib.get(qn("w:id"), "").isdigit()
    ]
    next_id = (max(existing_ids) + 1) if existing_ids else 1

    # Создаём узел <w:footnote> внизу страницы (Times New Roman 10 пт по стандарту сносок)
    fn_xml = f"""
    <w:footnote xmlns:w="http://openxmlformats.org" w:id="{next_id}">
      <w:p>
        <w:r>
          <w:rPr><w:rFonts w:ascii="Times New Roman" w:hAnsi="Times New Roman"/><w:sz w:val="20"/></w:rPr>
          <w:footnoteRef/>
        </w:r>
        <w:r>
          <w:rPr><w:rFonts w:ascii="Times New Roman" w:hAnsi="Times New Roman"/><w:sz w:val="20"/></w:rPr>
          <w:t xml:space="preserve"> {footnote_text}</w:t>
        </w:r>
      </w:p>
    </w:footnote>
    """
    fn_root.append(parse_xml(fn_xml))

    # Ставим надстрочный знак сноски в конец зелёного абзаца
    ref_run_xml = f"""
    <w:r xmlns:w="http://openxmlformats.org">
      <w:rPr>
        <w:rFonts w:ascii="Times New Roman" w:hAnsi="Times New Roman"/>
        <w:color w:val="008000"/>
        <w:vertAlign w:val="superscript"/>
      </w:rPr>
      <w:footnoteReference w:id="{next_id}"/>
    </w:r>
    """
    paragraph._element.append(parse_xml(ref_run_xml))
def _apply_gost_page_and_style(doc: Document) -> None:
    """Настраивает поля и стиль Normal по ГОСТ Р 7.0.11-2011 (Times New Roman 14, 1.5 инт., отступ 1.25 см)."""
    for section in doc.sections:
        section.top_margin = Cm(2.0)
        section.bottom_margin = Cm(2.0)
        section.left_margin = Cm(3.0)
        section.right_margin = Cm(1.0)

    normal_style = doc.styles["Normal"]
    normal_style.font.name = "Times New Roman"
    normal_style.font.size = Pt(14)
    normal_style._element.rPr.rFonts.set(qn("w:eastAsia"), "Times New Roman")
    normal_style.paragraph_format.line_spacing = 1.5
    normal_style.paragraph_format.first_line_indent = Cm(1.25)
    normal_style.paragraph_format.space_before = Pt(0)
    normal_style.paragraph_format.space_after = Pt(0)


def _format_run_preserving_footnotes(run, role: str = "normal", bold: bool = False) -> None:
    """
    Меняет шрифт и цвет только у текстовых фрагментов внутри run,
    НЕ затрагивая XML-ссылки на подстрочные сноски (<w:footnoteReference>).
    """
    if run._element.findall(qn("w:footnoteReference")):
        return
    if not run.text:
        return

    run.font.name = "Times New Roman"
    run.font.size = Pt(14)
    if run._element.rPr is not None and run._element.rPr.rFonts is not None:
        run._element.rPr.rFonts.set(qn("w:eastAsia"), "Times New Roman")
    run.bold = bold

    if role == "green_new":
        run.font.color.rgb = COLOR_GREEN
    elif role == "red_delete":
        run.font.color.rgb = COLOR_RED
        run.font.strike = True
    elif role == "blue_move_from":
        run.font.color.rgb = COLOR_BLUE
    elif role == "yellow_move_to":
        run.font.highlight_color = WD_COLOR_INDEX.YELLOW


def _paint_existing_paragraph_safe(p, role: str, note: str = "") -> None:
    """Окрашивает существующий абзац диссертации, полностью сохраняя все его сноски и форматирование."""
    p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
    p.paragraph_format.line_spacing = 1.5
    p.paragraph_format.first_line_indent = Cm(1.25)

    for run in p.runs:
        _format_run_preserving_footnotes(run, role=role, bold=bool(run.bold))

    if note:
        note_run = p.add_run(f"[{note}] ")
        note_run.font.name = "Times New Roman"
        note_run.font.size = Pt(14)
        note_run.bold = True
        if role == "red_delete":
            note_run.font.color.rgb = COLOR_RED
        elif role == "blue_move_from":
            note_run.font.color.rgb = COLOR_BLUE
        elif role == "green_new":
            note_run.font.color.rgb = COLOR_GREEN
        if p.runs:
            first_el = p.runs[0]._element
            first_el.addprevious(note_run._element)


def _insert_gost_paragraph_before(anchor_p, text: str, role: str = "normal", note: str = ""):
    """Вставляет новый абзац по ГОСТ (TNR 14, отступ 1.25 см, 1.5 инт.) перед опорным абзацем."""
    new_p = anchor_p.insert_paragraph_before()
    new_p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
    new_p.paragraph_format.line_spacing = 1.5
    new_p.paragraph_format.first_line_indent = Cm(1.25)
    new_p.paragraph_format.space_before = Pt(0)
    new_p.paragraph_format.space_after = Pt(0)

    if note:
        r_note = new_p.add_run(f"[{note}] ")
        _format_run_preserving_footnotes(r_note, role=role, bold=True)

    r_txt = new_p.add_run(text)
    _format_run_preserving_footnotes(r_txt, role=role, bold=False)
    return new_p


def _pass1_detect_deletions(window_idx: int, total_windows: int, paras_text: list[str]) -> list[int]:
    """Проход 1: поиск диссертационных клише, повторов и «воды» для красного зачёркивания."""
    numbered = "\n".join(f"[{i}] {t[:500]}" for i, t in enumerate(paras_text))
    prompt = f"""Ты — строгий научный редактор монографии. Просматриваешь фрагмент книги (окно {window_idx} из {total_windows}).
Найди 1–3 абзаца (если они есть), которые содержат чисто диссертационные штампы ("актуальность обусловлена", "объект и предмет", "теоретическая значимость"), канцелярит или прямые повторы мысли, которые лучше сократить при издании монографии.
Верни СТРОГО валидный JSON: {{"delete_indices": [0, 4]}}

Абзацы:
{numbered}"""
    resp = requests.post(
        OLLAMA_GENERATE_URL,
        json={
            "model": LLM_MODEL,
            "prompt": prompt,
            "format": "json",
            "stream": False,
            "options": {"temperature": 0.1, "num_ctx": 6144},
        },
        timeout=120,
    )
    resp.raise_for_status()
    data = json.loads(resp.json().get("response", "{}"))
    return [int(x) for x in (data.get("delete_indices") or []) if isinstance(x, int)]


def _pass2_detect_moves(window_idx: int, total_windows: int, paras_text: list[str]) -> list[dict]:
    """Проход 2: поиск абзацев, нарушающих логическую последовательность изложения."""
    numbered = "\n".join(f"[{i}] {t[:500]}" for i, t in enumerate(paras_text))
    prompt = f"""Ты — редактор-логик. Проверь последовательность изложения в окне {window_idx} из {total_windows}.
Если какой-то абзац явно выбивается из темы соседних абзацев и его логичнее переставить ближе к началу (Введение/Глава 1), в середину (Глава 2) или ближе к концу (Глава 3/Заключение), укажи его.
Верни СТРОГО валидный JSON: {{"moves": [{{"index": 2, "target_zone": "early|middle|late", "reason": "краткая причина"}}]}}
Если всё логично, верни {{"moves": []}}.

Абзацы:
{numbered}"""
    resp = requests.post(
        OLLAMA_GENERATE_URL,
        json={
            "model": LLM_MODEL,
            "prompt": prompt,
            "format": "json",
            "stream": False,
            "options": {"temperature": 0.1, "num_ctx": 6144},
        },
        timeout=120,
    )
    resp.raise_for_status()
    data = json.loads(resp.json().get("response", "{}"))
    return [m for m in (data.get("moves") or []) if isinstance(m, dict) and "index" in m]


def rebuild_dissertation_docx(
    conn: sqlite3.Connection,
    source_docx: Path,
    max_sections: int = 0,
    ideas_per_section: int = 2,
    target_growth_pct: int = 15,
) -> Path:
    """
    Многопроходная итеративная пересборка .docx диссертации с 100% сохранением подстрочных сносок
    и сквозной проработкой от первого абзаца Введения до последнего абзаца Заключения.
    """
    doc = Document(str(source_docx))
    _apply_gost_page_and_style(doc)

    # 1. Вставляем памятку цветовой разметки в самое начало документа
    if doc.paragraphs:
        first_p = doc.paragraphs[0]
        _insert_gost_paragraph_before(first_p, "ПАМЯТКА ЦВЕТОВОЙ РАЗМЕТКИ МОНОГРАФИИ (ГОСТ Р 7.0.11-2011: TNR 14, 1.5 инт., все сноски сохранены):", role="normal", note="ЛЕГЕНДА")
        _insert_gost_paragraph_before(first_p, "Зелёный шрифт — новые идеи и фрагменты из статей, докладов и расшифровок эфиров.", role="green_new", note="НОВАЯ ИДЕЯ")
        _insert_gost_paragraph_before(first_p, "Красный зачёркнутый шрифт — диссертационные клише и «вода», рекомендуемые к удалению.", role="red_delete", note="УДАЛИТЬ")
        _insert_gost_paragraph_before(first_p, "Синий шрифт — исходное место абзаца, который переставлен в другой раздел.", role="blue_move_from", note="ПЕРЕНЕСТИ ОТСЮДА")
        _insert_gost_paragraph_before(first_p, "Жёлтый маркер — перенесённый фрагмент на его новом логическом месте.", role="yellow_move_to", note="ПЕРЕНЕСЕНО СЮДА")
        br_p = first_p.insert_paragraph_before()
        br_p.add_run().add_break()

    # 2. Отбираем все содержательные абзацы книги (от Введения до списка литературы)
    body_paras: list = []
    started_body = False
    for p in doc.paragraphs[6:]:
        txt = p.text.strip()
        if not txt:
            continue
        # Пропускаем автооглавление и титульные страницы до слова "Введение"
        if not started_body:
            if re.match(r"^введение\b", txt, re.I) and not re.search(r"\.\s*\d+\s*$", txt):
                started_body = True
            else:
                continue

        # Останавливаемся перед финальным списком литературы, чтобы не ломать ГОСТ-библиографию
        if re.match(r"^(список\s+(использованной\s+)?литературы|библиографический\s+список)\b", txt, re.I) and len(txt) < 80:
            break

        # Приводим шрифт к TNR 14, не трогая теги сносок
        for r in p.runs:
            _format_run_preserving_footnotes(r, role="normal", bold=bool(r.bold))
        p.paragraph_format.line_spacing = 1.5
        p.paragraph_format.first_line_indent = Cm(1.25)

        # В работу редактора берём полноценные абзацы (длиннее 120 символов)
        if len(txt) >= 120:
            body_paras.append(p)

    # Разбиваем весь корпус книги на равномерные смысловые окна по 18 абзацев
    WINDOW_SIZE = 18
    windows = [body_paras[i: i + WINDOW_SIZE] for i in range(0, len(body_paras), WINDOW_SIZE)]
    limit_win = len(windows) if max_sections <= 0 else min(len(windows), max_sections)

    total_orig_chars = sum(len(p.text) for p in body_paras)
    target_new_chars = int(total_orig_chars * (target_growth_pct / 100.0))

    print(f"[INFO] Содержательных абзацев от Введения до Заключения: {len(body_paras)} (окон: {len(windows)}).")
    print(f"[INFO] Будет обработано окон: {limit_win}. Целевой прирост новых идей: ~{target_growth_pct}% ({target_new_chars} симв.).")

    # === ПРОХОД 1: Поиск фрагментов на удаление по всей длине книги ===
    print("\n--- ПРОХОД 1/3: Аудит избыточных фрагментов и клише (Красный) ---")
    deleted_count = 0
    deleted_objs: set = set()
    for w_idx in range(limit_win):
        win = windows[w_idx]
        texts = [p.text.strip() for p in win]
        try:
            del_indices = _pass1_detect_deletions(w_idx + 1, limit_win, texts)
        except Exception:
            del_indices = []
        for idx in del_indices:
            if 0 <= idx < len(win):
                _paint_existing_paragraph_safe(win[idx], role="red_delete", note="КАНДИДАТ НА УДАЛЕНИЕ")
                deleted_objs.add(win[idx])
                deleted_count += 1
        print(f"  Окно {w_idx + 1}/{limit_win}: отмечено к удалению {len(del_indices)} абз.")

    # === ПРОХОД 2: Поиск логических перестановок между началом, серединой и концом ===
    print("\n--- ПРОХОД 2/3: Оптимизация композиции и перестановки (Синий -> Жёлтый) ---")
    moved_count = 0
    zone_anchors = {
        "early": next(iter(windows[min(1, limit_win - 1)])) if limit_win > 0 else None,
        "middle": next(iter(windows[limit_win // 2])) if limit_win > 0 else None,
        "late": next(iter(windows[max(0, limit_win - 2)])) if limit_win > 0 else None,
    }

    zone_names = {"early": "Глава 1 (начало)", "middle": "Глава 2 (середина)", "late": "Глава 3 / Заключение"}
    for w_idx in range(limit_win):
        win = windows[w_idx]
        texts = [p.text.strip() for p in win]
        try:
            moves = _pass2_detect_moves(w_idx + 1, limit_win, texts)
        except Exception:
            moves = []
        for m in moves:
            idx = m.get("index")
            t_zone = str(m.get("target_zone") or "")
            reason = str(m.get("reason") or "")
            if isinstance(idx, int) and 0 <= idx < len(win) and win[idx] not in deleted_objs and t_zone in zone_anchors:
                anchor_p = zone_anchors[t_zone]
                if anchor_p is not None and anchor_p is not win[idx]:
                    _paint_existing_paragraph_safe(
                        win[idx],
                        role="blue_move_from",
                        note=f"ПЕРЕНЕСТИ В «{zone_names[t_zone]}» ({reason})",
                    )
                    _insert_gost_paragraph_before(
                        anchor_p,
                        win[idx].text.strip(),
                        role="yellow_move_to",
                        note=f"ПЕРЕНЕСЕНО СЮДА из окна №{w_idx + 1} ({reason})",
                    )
                    moved_count += 1
        if moves:
            print(f"  Окно {w_idx + 1}/{limit_win}: предложено перестановок — {len(moves)}")

    # === ПРОХОД 3: Итеративное сквозное насыщение новыми идеями до целевого порога ===
    print("\n--- ПРОХОД 3/3: Сквозное насыщение новыми идеями от начала до конца (Зелёный) ---")
    used_keys: set[str] = set()
    added_ideas_count = 0
    added_chars_total = 0
    # Делаем до 2 итераций по всем окнам, пока не достигнем целевого прироста текста или квоты идей
    max_rounds = 2
    for rnd in range(1, max_rounds + 1):
        if added_chars_total >= target_new_chars:
            break
        print(f"  Итерация насыщения #{rnd} (накоплено {added_chars_total}/{target_new_chars} симв.)...")
        for w_idx in range(limit_win):
            if added_chars_total >= target_new_chars:
                break
            win = windows[w_idx]
            # Формируем смысловой запрос по середине текущего окна (чтобы попасть точно в тему параграфа)
            sample_query = " ".join(p.text.strip()[:250] for p in win[len(win)//3: len(win)//3 + 3])
            hits = semantic_search(conn, query=sample_query, top_k=ideas_per_section + 5, only_outside_baseline=True)
            inserted_in_win = 0
            anchor_p = win[-1]
            for h in hits:
                if h["score"] < 0.64:
                    continue
                key = h["idea_title"] or h["content"][:70]
                if key in used_keys:
                    continue
                used_keys.add(key)
                text_to_insert = (
                    f"{h['idea_title']}: {h['idea_thesis']} — {h['content']}"
                    if h["idea_title"]
                    else h["content"]
                )
                new_p = _insert_gost_paragraph_before(
                    anchor_p,
                    text_to_insert,
                    role="green_new",
                    note=f"НОВАЯ ИДЕЯ [Окно {w_idx + 1}/{limit_win}] ({h['file_name']}, {h['locator']})",
                )
                # Подтягиваем точные подстрочные сноски из исходного документа в виде живых сносок Word
                fn_row = conn.execute(
                    "SELECT footnotes_json FROM text_blocks WHERE id = ?",
                    (h.get("block_id", -1),),
                ).fetchone()
                if fn_row and fn_row["footnotes_json"]:
                    for fn_item in json.loads(fn_row["footnotes_json"]):
                        fn_label = fn_item["text"]
                        if fn_item.get("gost"):
                            fn_label += f" // ГОСТ: {fn_item['gost']}"
                        _append_real_word_footnote(doc, new_p, fn_label)

                added_ideas_count += 1
                added_chars_total += len(text_to_insert)
                inserted_in_win += 1
                if inserted_in_win >= ideas_per_section:
                    break

    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M")
    out_path = BASE_DIR / "exports" / f"{source_docx.stem}_ITERATIVE_GOST_REBUILT{ts}.docx"
    doc.save(str(out_path))

    summary = f"Окон: {limit_win}, удалено: {deleted_count}, переставлено: {moved_count}, новых идей: {added_ideas_count} (+{added_chars_total} симв.)"
    print(f"\n[OK] Многопроходная пересборка завершена: {summary}")
    log_audit(conn, "DOCX_ITERATIVE_REBUILD", str(out_path.relative_to(BASE_DIR)), summary)
    conn.commit()
    return out_path
