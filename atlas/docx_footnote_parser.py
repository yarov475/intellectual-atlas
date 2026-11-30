import re
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path


def _read_notes_xml(zf: zipfile.ZipFile, xml_path: str, tag_suffix: str) -> dict[str, str]:
    notes: dict[str, str] = {}
    if xml_path not in zf.namelist():
        return notes
    root = ET.fromstring(zf.read(xml_path))
    for item in root.iter():
        if not item.tag.endswith(f"}}{tag_suffix}"):
            continue
        nid = next((v for k, v in item.attrib.items() if k.endswith("}id") or k == "id"), "")
        if nid in {"-1", "0", ""}:
            continue
        t_parts = [elem.text for elem in item.iter() if elem.tag.endswith("}t") and elem.text]
        text = re.sub(r"\s+", " ", "".join(t_parts)).strip()
        if text:
            notes[nid] = text
    return notes


def parse_docx_with_footnotes(docx_path: Path) -> tuple[list[str], list[dict]]:
    paragraphs_text: list[str] = []
    linked_footnotes: list[dict] = []

    try:
        with zipfile.ZipFile(docx_path, "r") as zf:
            footnotes_map = _read_notes_xml(zf, "word/footnotes.xml", "footnote")
            endnotes_map = _read_notes_xml(zf, "word/endnotes.xml", "endnote")

            if "word/document.xml" not in zf.namelist():
                return [], []

            doc_root = ET.fromstring(zf.read("word/document.xml"))
            p_idx = 0
            for p_elem in doc_root.iter():
                if not p_elem.tag.endswith("}p"):
                    continue
                p_idx += 1
                p_parts: list[str] = []
                notes_in_para: list[tuple[str, str]] = []

                for elem in p_elem.iter():
                    if elem.tag.endswith("}t") and elem.text:
                        p_parts.append(elem.text)
                    elif elem.tag.endswith("}footnoteReference"):
                        ref_id = next((v for k, v in elem.attrib.items() if k.endswith("}id") or k == "id"), "")
                        if ref_id in footnotes_map:
                            notes_in_para.append((f"сноска №{ref_id}", footnotes_map[ref_id]))
                    elif elem.tag.endswith("}endnoteReference"):
                        ref_id = next((v for k, v in elem.attrib.items() if k.endswith("}id") or k == "id"), "")
                        if ref_id in endnotes_map:
                            notes_in_para.append((f"конц. сноска №{ref_id}", endnotes_map[ref_id]))

                para_str = re.sub(r"\s+", " ", "".join(p_parts)).strip()
                if para_str:
                    paragraphs_text.append(para_str)

                for note_label, note_text in notes_in_para:
                    quotes = re.findall(r"«([^»]{20,1500})»", para_str)
                    quote_in_para = quotes[-1].strip() if quotes else ""
                    linked_footnotes.append(
                        {
                            "para_idx": p_idx,
                            "fn_id": note_label,
                            "fn_text": note_text,
                            "quote_text": quote_in_para,
                            "context": para_str,
                        }
                    )
    except Exception as exc:
        print(f"  [WARN] Ошибка парсинга сносок в {docx_path.name}: {exc}")
        return [], []

    return paragraphs_text, linked_footnotes
