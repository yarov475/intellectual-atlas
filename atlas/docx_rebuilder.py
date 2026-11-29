import datetime
import json
import re
import sqlite3
from pathlib import Path
from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_COLOR_INDEX
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor
import requests

from atlas.config import BASE_DIR, LLM_MODEL
from atlas.db import log_audit
from atlas.search_engine import semantic_search

OLLAMA_GENERATE_URL = "http://localhost:11434/api/generate"

COLOR_GREEN = RGBColor(0x00, 0x80, 0x00)
COLOR_RED = RGBColor(0xCC, 0x00, 0x00)
COLOR_BLUE = RGBColor(0x00, 0x55, 0xCC)


def _apply_gost_formatting(doc: Document) -> None:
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


def _format_run_gost(run, role: str = "normal", bold: bool = False) -> None:
    run.font.name = "Times New Roman"
    run.font.size = Pt(14)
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


def _style_existing_paragraph(p, role: str, note: str = "") -> None:
    p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
    p.paragraph_format.line_spacing = 1.5
    p.paragraph_format.first_line_indent = Cm(1.25)

    for run in p.runs:
        _format_run_gost(run, role=role, bold=bool(run.bold))

    if note:
        first_r = p.runs[0]._element if p.runs else None
        note_run = p.add_run(f"[{note}] ")
        _format_run_gost(note_run, role=role, bold=True)
        if first_r is not None:
            first_r.addprevious(note_run._element)


def _insert_gost_paragraph_before(anchor_p, text: str, role: str = "normal", note: str = ""):
    new_p = anchor_p.insert_paragraph_before()
    new_p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
    new_p.paragraph_format.line_spacing = 1.5
    new_p.paragraph_format.first_line_indent = Cm(1.25)
    new_p.paragraph_format.space_before = Pt(0)
    new_p.paragraph_format.space_after = Pt(0)

    if note:
        r_note = new_p.add_run(f"[{note}] ")
        _format_run_gost(r_note, role=role, bold=True)

    r_txt = new_p.add_run(text)
    _format_run_gost(r_txt, role=role, bold=False)
    return new_p


def _evaluate_section_paragraphs(section_title: str, paragraphs_text: list[str]) -> dict:
    numbered = "\n".join(f"[{i}] {txt[:550]}" for i, txt in enumerate(paragraphs_text))
    prompt = f"""Ты — строгий научный редактор, помогающий переработать кандидатскую диссертацию в монографию.
Проанализируй абзацы раздела «{section_title}» и верни СТРОГО валидный JSON:
1. "delete_indices": номера абзацев, содержащих диссертационные клише ("актуальность темы", "новизна состоит в", "объект и предмет"), пустую "воду" или повторы, которые стоит удалить при превращении в монографию.
2. "moves": список объектов {{"index": номер_абзаца, "target_section": "куда перенести (например: Введение или Глава 2)", "reason": "краткая причина"}} — только если абзац явно нарушает логику текущего параграфа.

Абзацы:
{numbered}

Формат JSON:
{{"delete_indices": [], "moves": []}}"""

    resp = requests.post(
        OLLAMA_GENERATE_URL,
        json={
            "model": LLM_MODEL,
            "prompt": prompt,
            "format": "json",
            "stream": False,
            "options": {"temperature": 0.1, "num_ctx": 6144},
        },
        timeout=150,
    )
    resp.raise_for_status()
    return json.loads(resp.json().get("response", "{}"))


def rebuild_dissertation_docx(
    conn: sqlite3.Connection,
    source_docx: Path,
    max_sections: int = 0,
    ideas_per_section: int = 2,
) -> Path:
    doc = Document(str(source_docx))
    _apply_gost_formatting(doc)

    if doc.paragraphs:
        first_p = doc.paragraphs[0]
        _insert_gost_paragraph_before(first_p, "ПАМЯТКА ЦВЕТОВОЙ РАЗМЕТКИ МОНОГРАФИИ (ГОСТ: Times New Roman 14, 1.5 инт., сноски сохранены):", role="normal", note="ЛЕГЕНДА")
        _insert_gost_paragraph_before(first_p, "Зелёный шрифт — новые идеи и фрагменты из статей, докладов и расшифровок эфиров.", role="green_new", note="НОВАЯ ИДЕЯ")
        _insert_gost_paragraph_before(first_p, "Красный зачёркнутый шрифт — диссертационные клише и «вода», рекомендуемые к удалению.", role="red_delete", note="УДАЛИТЬ")
        _insert_gost_paragraph_before(first_p, "Синий шрифт — исходное место абзаца, который логичнее переставить в другой раздел.", role="blue_move_from", note="ПЕРЕНЕСТИ ОТСЮДА")
        _insert_gost_paragraph_before(first_p, "Жёлтый маркер — перенесённый фрагмент на его новом рекомендуемом месте.", role="yellow_move_to", note="ПЕРЕНЕСЕНО СЮДА")
        br_p = first_p.insert_paragraph_before()
        br_p.add_run().add_break()

    sections: list[tuple[str, list]] = []
    cur_title = ""
    cur_p_objs: list = []

    for p in doc.paragraphs[6:]:
        txt = p.text.strip()
        if not txt:
            continue
        style_name = (p.style.name or "").lower()
        if "toc" in style_name or re.search(r"\.\s*\d+\s*$", txt):
            continue

        is_heading = (
            "heading" in style_name
            or "заголовок" in style_name
            or re.match(r"^(введение|заключение|глава\s+\d+|§\s*\d+|\d+\.\d+\.?)\b", txt, re.I)
        )
        if is_heading and len(txt) < 180:
            if cur_title and cur_p_objs:
                sections.append((cur_title, cur_p_objs))
            cur_title = txt
            cur_p_objs = []
        else:
            for r in p.runs:
                _format_run_gost(r, role="normal", bold=bool(r.bold))
            p.paragraph_format.line_spacing = 1.5
            p.paragraph_format.first_line_indent = Cm(1.25)
            if cur_title:
                cur_p_objs.append(p)

    if cur_title and cur_p_objs:
        sections.append((cur_title, cur_p_objs))

    limit_sec = len(sections) if max_sections <= 0 else min(len(sections), max_sections)
    print(f"[INFO] Найдено содержательных разделов: {len(sections)}. Будет обработано: {limit_sec} (с начала до конца).")

    pending_relocations: dict[str, list[tuple[str, str]]] = {}
    used_idea_titles: set[str] = set()

    for sec_idx in range(limit_sec):
        sec_title, p_objs = sections[sec_idx]
        if len(p_objs) < 2:
            continue

        print(f"  -> [{sec_idx + 1}/{limit_sec}] Раздел: {sec_title[:70]} ({len(p_objs)} абз.)")

        first_body_p = p_objs[0]
        for key_sec, moved_list in list(pending_relocations.items()):
            if key_sec.lower() in sec_title.lower() or sec_title.lower() in key_sec.lower():
                for from_sec, moved_txt in moved_list:
                    _insert_gost_paragraph_before(
                        first_body_p,
                        moved_txt,
                        role="yellow_move_to",
                        note=f"ПЕРЕНЕСЕНО СЮДА из «{from_sec}»",
                    )
                del pending_relocations[key_sec]

        BATCH_SIZE = 25
        for start_i in range(0, len(p_objs), BATCH_SIZE):
            batch_objs = p_objs[start_i : start_i + BATCH_SIZE]
            batch_texts = [obj.text.strip() for obj in batch_objs]
            try:
                verdict = _evaluate_section_paragraphs(sec_title, batch_texts)
            except Exception:
                verdict = {"delete_indices": [], "moves": []}

            del_set = set(verdict.get("delete_indices") or [])
            move_map = {m["index"]: m for m in (verdict.get("moves") or []) if isinstance(m, dict) and "index" in m}

            for local_i, p_obj in enumerate(batch_objs):
                if local_i in del_set:
                    _style_existing_paragraph(p_obj, role="red_delete", note="КАНДИДАТ НА УДАЛЕНИЕ")
                elif local_i in move_map:
                    target_sec = str(move_map[local_i].get("target_section") or "Другой раздел")
                    reason = str(move_map[local_i].get("reason") or "")
                    _style_existing_paragraph(
                        p_obj,
                        role="blue_move_from",
                        note=f"ПЕРЕНЕСТИ В «{target_sec}» ({reason})",
                    )
                    pending_relocations.setdefault(target_sec, []).append((sec_title, p_obj.text.strip()))

        if ideas_per_section > 0:
            anchor_end = p_objs[-1]
            hits = semantic_search(conn, query=sec_title, top_k=ideas_per_section + 4, only_outside_baseline=True)
            added = 0
            for h in hits:
                title_key = h["idea_title"] or h["content"][:60]
                if title_key in used_idea_titles:
                    continue
                used_idea_titles.add(title_key)
                new_block = (
                    f"{h['idea_title']}: {h['idea_thesis']} — {h['content']}"
                    if h["idea_title"]
                    else h["content"]
                )
                _insert_gost_paragraph_before(
                    anchor_end,
                    new_block,
                    role="green_new",
                    note=f"НОВАЯ ИДЕЯ ({h['file_name']}, {h['locator']})",
                )
                added += 1
                if added >= ideas_per_section:
                    break

    if pending_relocations:
        doc.add_heading("Буфер перенесённых фрагментов (проверить точное место вставки)", level=2)
        for target_sec, moved_list in pending_relocations.items():
            for from_sec, moved_txt in moved_list:
                p_buf = doc.add_paragraph()
                p_buf.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
                p_buf.paragraph_format.line_spacing = 1.5
                p_buf.paragraph_format.first_line_indent = Cm(1.25)
                r1 = p_buf.add_run(f"[ПЕРЕНЕСТИ В «{target_sec}» из «{from_sec}»] ")
                _format_run_gost(r1, role="yellow_move_to", bold=True)
                r2 = p_buf.add_run(moved_txt)
                _format_run_gost(r2, role="yellow_move_to", bold=False)

    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M")
    out_path = BASE_DIR / "exports" / f"{source_docx.stem}_REBUILT_GOST_COLORED{ts}.docx"
    doc.save(str(out_path))
    log_audit(conn, "DOCX_REBUILT_GOST", str(out_path.relative_to(BASE_DIR)), f"Разделов: {limit_sec}")
    conn.commit()
    return out_path
