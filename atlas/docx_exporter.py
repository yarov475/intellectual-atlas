import re
from pathlib import Path
from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

from atlas.config import DOCX_EXPORTS_DIR


def _setup_gost_doc(doc: Document) -> None:
    for section in doc.sections:
        section.top_margin = Cm(2.0)
        section.bottom_margin = Cm(2.0)
        section.left_margin = Cm(3.0)
        section.right_margin = Cm(1.0)

    style = doc.styles["Normal"]
    style.font.name = "Times New Roman"
    style.font.size = Pt(14)
    style._element.rPr.rFonts.set(qn("w:eastAsia"), "Times New Roman")
    style.paragraph_format.line_spacing = 1.5
    style.paragraph_format.first_line_indent = Cm(1.25)
    style.paragraph_format.space_before = Pt(0)
    style.paragraph_format.space_after = Pt(0)


def _add_gost_para(doc: Document, text: str, bold: bool = False, italic: bool = False, indent: bool = True,
                   color: RGBColor | None = None):
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
    p.paragraph_format.line_spacing = 1.5
    p.paragraph_format.first_line_indent = Cm(1.25) if indent else Cm(0)
    p.paragraph_format.space_before = Pt(0)
    p.paragraph_format.space_after = Pt(4)
    r = p.add_run(text)
    r.font.name = "Times New Roman"
    r.font.size = Pt(14)
    r._element.rPr.rFonts.set(qn("w:eastAsia"), "Times New Roman")
    r.bold = bold
    r.italic = italic
    if color is not None:
        r.font.color.rgb = color
    return p


def export_markdown_to_gost_docx(md_path: Path, out_dir: Path | None = None) -> Path:
    """
    Конвертирует любую карточку Obsidian (.md — выписку из книги, разбор PDF,
    карточку идеи или сборку статьи) в чистый файл Word (.docx) по ГОСТ Р 7.0.11-2011.
    """
    target_dir = out_dir or DOCX_EXPORTS_DIR
    target_dir.mkdir(parents=True, exist_ok=True)

    raw_lines = md_path.read_text(encoding="utf-8").splitlines()
    doc = Document()
    _setup_gost_doc(doc)

    # Пропускаем YAML frontmatter между --- и ---
    lines = raw_lines
    if lines and lines[0].strip() == "---":

        for i in range(1, len(lines)):
            if lines[i].strip() == "---":
                lines = lines[i + 1:]
                break

    for line in lines:
        s = line.strip()
        if not s or s == "---":
            continue

        # Очищаем markdown-разметку ссылок [[...]] и жирного текста **...**
        clean_s = re.sub(r"\[\[([^\]]+)\]\]", r"«\1»", s)
        clean_s = clean_s.replace("**", "")

        if clean_s.startswith("# "):
            _add_gost_para(doc, clean_s[2:].strip(), bold=True, indent=False)
        elif clean_s.startswith("## "):
            _add_gost_para(doc, clean_s[3:].strip(), bold=True, indent=False)
        elif clean_s.startswith("### "):
            _add_gost_para(doc, clean_s[4:].strip(), bold=True, italic=True, indent=True)
        elif clean_s.startswith("> "):
            quote_txt = clean_s[2:].strip().lstrip(">").strip()
            _add_gost_para(doc, quote_txt, italic=True, indent=True, color=RGBColor(0x1A, 0x3A, 0x5C))
        elif clean_s.startswith("- "):
            _add_gost_para(doc, "• " + clean_s[2:].strip(), indent=True)
        else:
            _add_gost_para(doc, clean_s, indent=True)

    out_docx = target_dir / f"{md_path.stem}.docx"
    doc.save(str(out_docx))
    return out_docx
