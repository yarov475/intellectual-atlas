import re
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

NS = {"w": "http://openxmlformats.org"}


def parse_docx_with_footnotes(docx_path: Path) -> tuple[list[str], list[dict]]:
    """
    Читает word/document.xml и word/footnotes.xml одновременно.
    Возвращает (список_всех_абзацев, список_связок_абзац+сноска).
    """
    paragraphs_text: list[str] = []
    linked_footnotes: list[dict] = []

    try:
        with zipfile.ZipFile(docx_path, "r") as zf:
            footnotes_map: dict[str, str] = {}
            if "word/footnotes.xml" in zf.namelist():
                fn_root = ET.fromstring(zf.read("word/footnotes.xml"))
                for fn in fn_root.findall("w:footnote", NS):
                    fn_id = fn.attrib.get(f"{{{NS['w']}}}id", "")
                    if fn_id in {"-1", "0"}:
                        continue
                    t_parts = [t.text for t in fn.findall(".//w:t", NS) if t.text]
                    fn_text = re.sub(r"\s+", " ", "".join(t_parts)).strip()
                    if fn_text:
                        footnotes_map[fn_id] = fn_text

            if "word/document.xml" not in zf.namelist():
                return [], []

            doc_root = ET.fromstring(zf.read("word/document.xml"))
            for p_idx, p_elem in enumerate(doc_root.findall(".//w:body/w:p", NS), 1):
                p_parts: list[str] = []
                fn_ids_in_para: list[str] = []

                for elem in p_elem.iter():
                    if elem.tag == f"{{{NS['w']}}}t" and elem.text:
                        p_parts.append(elem.text)
                    elif elem.tag == f"{{{NS['w']}}}footnoteReference":
                        ref_id = elem.attrib.get(f"{{{NS['w']}}}id", "")
                        if ref_id in footnotes_map:
                            fn_ids_in_para.append(ref_id)

                para_str = re.sub(r"\s+", " ", "".join(p_parts)).strip()
                if para_str:
                    paragraphs_text.append(para_str)

                for fid in fn_ids_in_para:
                    quotes = re.findall(r"«([^»]{30,1200})»", para_str)
                    quote_in_para = quotes[-1].strip() if quotes else ""
                    linked_footnotes.append(
                        {
                            "para_idx": p_idx,
                            "fn_id": fid,
                            "fn_text": footnotes_map[fid],
                            "quote_text": quote_in_para,
                            "context": para_str,
                        }
                    )
    except Exception:
        return [], []

    return paragraphs_text, linked_footnotes
