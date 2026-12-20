from dataclasses import dataclass
from pathlib import Path
import sys
import tempfile
import pymupdf as fitz

import numpy as np
import ocrmypdf


@dataclass
class ScanPrepConfig:
    split_spreads: bool = True            # Разрезать развороты на две страницы
    auto_detect_spine: bool = True        # Автопоиск линии сгиба
    overlap_ratio: float = 0.015          # Нахлёст у корешка (1.5%)
    search_zone: tuple[float, float] = (0.42, 0.58)

    crop_margins: bool = False            # Опциональная обрезка полей (выкл., чтобы беречь номера страниц)
    crop_padding_ratio: float = 0.03

    run_ocr: bool = True                  # Добавлять невидимый текстовый слой
    ocr_languages: str = "rus+eng"        # Языки Tesseract
    skip_existing_text: bool = True       # Пропускать страницы с готовым текстом
    force_ocr: bool = False


def find_spine_x(page: fitz.Page, search_zone: tuple[float, float] = (0.42, 0.58)) -> float:
    """Находит X-координату корешка в центральной зоне разворота."""
    pix = page.get_pixmap(dpi=72, colorspace=fitz.csGRAY)
    img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width)

    h, w = img.shape
    body = img[int(h * 0.1):int(h * 0.9), :]
    dark_pixels = (body < 200).astype(np.float32)
    col_density = dark_pixels.mean(axis=0)

    start_x = int(w * search_zone[0])
    end_x = int(w * search_zone[1])

    kernel = np.ones(15) / 15
    smoothed = np.convolve(col_density, kernel, mode="same")

    best_col = start_x + np.argmin(smoothed[start_x:end_x])
    return best_col * (page.rect.width / w)


def detect_content_rect(
    page: fitz.Page,
    base_rect: fitz.Rect,
    padding_ratio: float = 0.03,
) -> fitz.Rect:
    """Находит границы контента внутри base_rect с сохранением отступа."""
    pix = page.get_pixmap(dpi=72, clip=base_rect, colorspace=fitz.csGRAY)
    img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width)
    h, w = img.shape

    margin_x, margin_y = int(w * 0.015), int(h * 0.015)
    mask = np.zeros_like(img, dtype=bool)
    mask[margin_y:h - margin_y, margin_x:w - margin_x] = img[margin_y:h - margin_y, margin_x:w - margin_x] < 210

    ys, xs = np.where(mask)
    if len(xs) == 0 or len(ys) == 0:
        return base_rect

    scale_x = base_rect.width / w
    scale_y = base_rect.height / h
    pad_x = base_rect.width * padding_ratio
    pad_y = base_rect.height * padding_ratio

    x0 = max(base_rect.x0, base_rect.x0 + xs.min() * scale_x - pad_x)
    y0 = max(base_rect.y0, base_rect.y0 + ys.min() * scale_y - pad_y)
    x1 = min(base_rect.x1, base_rect.x0 + xs.max() * scale_x + pad_x)
    y1 = min(base_rect.y1, base_rect.y0 + ys.max() * scale_y + pad_y)

    return fitz.Rect(x0, y0, x1, y1)


def _split_and_crop_geometry(
    input_path: Path,
    output_path: Path,
    cfg: ScanPrepConfig,
) -> None:
    """Выполняет разрезание разворотов и опциональную обрезку полей."""
    src_doc = fitz.open(input_path)
    out_doc = fitz.open()

    for page in src_doc:
        rect = page.rect

        if cfg.split_spreads and rect.width > rect.height:
            spine_x = (
                find_spine_x(page, cfg.search_zone)
                if cfg.auto_detect_spine
                else rect.width / 2
            )
            overlap = rect.width * cfg.overlap_ratio
            regions = [
                fitz.Rect(0, 0, min(rect.width, spine_x + overlap), rect.height),
                fitz.Rect(max(0, spine_x - overlap), 0, rect.width, rect.height),
            ]
        else:
            regions = [rect]

        for region in regions:
            final_rect = (
                detect_content_rect(page, region, cfg.crop_padding_ratio)
                if cfg.crop_margins
                else region
            )
            new_page = out_doc.new_page(width=final_rect.width, height=final_rect.height)
            new_page.show_pdf_page(new_page.rect, src_doc, page.number, clip=final_rect)

    out_doc.save(output_path, garbage=4, deflate=True)
    out_doc.close()
    src_doc.close()


def apply_ocr_layer(
    input_path: Path,
    output_path: Path,
    cfg: ScanPrepConfig,
) -> None:
    """Добавляет невидимый текстовый слой через OCRmyPDF."""
    ocrmypdf.ocr(
        str(input_path),
        str(output_path),
        language=cfg.ocr_languages,
        skip_text=cfg.skip_existing_text and not cfg.force_ocr,
        force_ocr=cfg.force_ocr,
        optimize=1,
        progress_bar=True,
    )



def prepare_scan_pdf(
    input_path: str | Path,
    output_path: str | Path,
    config: ScanPrepConfig | None = None,
) -> Path:
    """Обрабатывает один PDF-файл."""
    cfg = config or ScanPrepConfig()
    in_path = Path(input_path)
    out_path = Path(output_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    if not cfg.run_ocr:
        _split_and_crop_geometry(in_path, out_path, cfg)
        return out_path

    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tmp:
        tmp_path = Path(tmp.name)

    try:
        _split_and_crop_geometry(in_path, tmp_path, cfg)
        apply_ocr_layer(tmp_path, out_path, cfg)
    finally:
        if tmp_path.exists():
            tmp_path.unlink()

    return out_path


def prepare_scans_folder(
    input_dir: str | Path,
    output_dir: str | Path,
    config: ScanPrepConfig | None = None,
) -> list[Path]:
    """Пакетно обрабатывает все PDF из папки."""
    in_dir = Path(input_dir)
    out_dir = Path(output_dir)
    processed: list[Path] = []

    for pdf_file in sorted(in_dir.glob("*.pdf")):
        target = out_dir / pdf_file.name
        print(f"[prepare_scans] Обработка: {pdf_file.name}")
        prepare_scan_pdf(pdf_file, target, config)
        processed.append(target)

    return processed


if __name__ == "__main__":
    # Позволяет передать путь к конкретному PDF при запуске или обработать всю папку storage/scans
    cfg = ScanPrepConfig(
        split_spreads=True,
        crop_margins=False,
        run_ocr=True,
        ocr_languages="rus+eng",
    )
    if len(sys.argv) > 1:
        src = Path(sys.argv[1])
        dst = Path(sys.argv[2]) if len(sys.argv) > 2 else Path("storage/zotero") / src.name
        prepare_scan_pdf(src, dst, cfg)
    else:
        prepare_scans_folder("storage/scans", "storage/zotero", cfg)
