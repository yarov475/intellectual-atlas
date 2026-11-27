import argparse
from pathlib import Path
from atlas.text_condenser import condense_docx_to_markdown

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="INTELLECTUAL ATLAS — удаление 'воды' из главы/диссертации")
    parser.add_argument("file", type=str, help="Путь к файлу .docx (например, глава диссертации)")
    parser.add_argument("--limit", type=int, default=25, help="Сколько длинных абзацев обработать за один прогон (по умолчанию 25)")
    args = parser.parse_args()

    target = Path(args.file)
    if not target.exists():
        print(f"[ERR] Файл не найден: {target}")
        raise SystemExit(1)

    print(f"[INFO] Запуск научной редактуры для: {target.name}")
    out = condense_docx_to_markdown(target, max_paragraphs=args.limit)
    print(f"[OK] Готово! Сравнительный черновик сохранён в: {out}")
