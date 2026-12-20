import os
import sys

# Обработка профиля ДО импортов, которые зависят от ATLAS_PROFILE
if "--profile" in sys.argv:
    _p_idx = sys.argv.index("--profile")
    if _p_idx + 1 < len(sys.argv):
        os.environ["ATLAS_PROFILE"] = sys.argv[_p_idx + 1].strip()
        del sys.argv[_p_idx : _p_idx + 2]

# Поддержка формата --profile=value
for i, arg in enumerate(sys.argv[:]):
    if arg.startswith("--profile="):
        value = arg.split("=", 1)[1].strip()
        if value:
            os.environ["ATLAS_PROFILE"] = value
        del sys.argv[i]
        break

import argparse
from pathlib import Path
from atlas.monograph_assembler import assemble_article_draft
from atlas.docx_rebuilder import rebuild_dissertation_docx
from atlas.topic_clusterer import cluster_ideas_into_articles
from atlas.book_interrogator import interrogate_new_book
from atlas.version_comparator import compare_two_versions
from atlas.workspace_manager import (
    create_or_update_workspace,
    get_active_workspace,
    list_workspaces,
    switch_workspace,
)
from atlas.config import ACTIVE_PROFILE, DATA_DIR, OBSIDIAN_DIR
from atlas.docx_exporter import export_markdown_to_gost_docx

from atlas.author_auditor import apply_audit_decisions, audit_mine_folder
from atlas.backup_manager import create_atlas_backup
from atlas.baseline_diff import (
    compute_diff_against_baseline,
    export_baseline_diff_reports,
    set_baseline_document,
)
from atlas.book_vlm_ocr import process_scanned_books_inbox
from atlas.citation_advisor import suggest_citations_for_draft
from atlas.citation_scanner import scan_all_citations, write_citations_report
from atlas.db import get_connection
from atlas.idea_extractor import extract_ideas_from_unique_blocks
from atlas.idea_graph_exporter import export_ideas_graph_to_obsidian
from atlas.media_transcriber import download_from_links_file, transcribe_all_media
from atlas.search_engine import rebuild_packed_index, semantic_search
from atlas.text_condenser import condense_docx_to_markdown

from atlas.vectorizer import analyze_block_similarities
import harvest_texts
import run_obsidian_export
import scaner
from atlas.footnote_linker import backfill_docx_footnotes_to_blocks
from atlas.text_extractor import extract_all_documents
from atlas.prepare_scans import ScanPrepConfig, prepare_scan_pdf, prepare_scans_folder




def cmd_workspace(args: argparse.Namespace) -> None:
    with get_connection() as conn:
        if args.ws_action == "list":
            items = list_workspaces(conn)
            print("\n=== РАБОЧИЕ ПРОСТРАНСТВА (СТАТЬИ И КНИГИ) ===")
            for w in items:
                mark = " [АКТИВНО]" if w["is_active"] else ""
                print(f"- {w['name']}{mark} | Базовый файл: {w.get('file_name') or 'не задан'} | Режим: {w['default_scope']}")
        elif args.ws_action == "create":
            if not args.name:
                print("[ERR] Укажите название: workspace create <имя> [--base файл]")
                raise SystemExit(1)
            base_p = Path(args.base) if args.base else None
            ws = create_or_update_workspace(conn, name=args.name, base_file=base_p, scope=args.scope)
            print(f"[OK] Рабочее пространство «{ws['name']}» создано и активировано (база: {ws.get('file_name') or 'нет'}, режим: {ws['default_scope']}).")
        elif args.ws_action == "use":
            ws = switch_workspace(conn, name=args.name)
            if not ws:
                print(f"[ERR] Рабочее пространство «{args.name}» не найдено.")
                raise SystemExit(1)
            print(f"[OK] Активное пространство переключено на «{ws['name']}» (база: {ws.get('file_name') or 'нет'}, режим: {ws['default_scope']}).")


def cmd_compare_versions(args: argparse.Namespace) -> None:
    p_old, p_new = Path(args.old_file), Path(args.new_file)
    if not p_old.exists() or not p_new.exists():
        print("[ERR] Один из сравниваемых файлов не найден.")
        raise SystemExit(1)
    with get_connection() as conn:
        out_md = compare_two_versions(conn, p_old, p_new)
    print(f"[OK] Отчёт сравнения редакций сохранён в Obsidian: {out_md}")


def cmd_ingest_book(args: argparse.Namespace) -> None:
    b_path = Path(args.book_file)
    if not b_path.exists():
        print(f"[ERR] Путь не найден: {b_path}")
        raise SystemExit(1)
    with get_connection() as conn:
        outs = interrogate_new_book(conn, b_path, top_matches=args.matches)
    print(f"[OK] Диалог с книгами завершён ({len(outs)} отчётов в Obsidian и exports/docx/).")


def cmd_cluster_topics(args: argparse.Namespace) -> None:
    with get_connection() as conn:
        index_md = cluster_ideas_into_articles(
            conn,
            num_articles=args.articles,
            outside_phd_only=not args.include_phd,
        )
    print(f"[OK] Портфель будущих статей собран в Obsidian: {index_md}")


def cmd_rebuild_docx(args: argparse.Namespace) -> None:
    target = Path(args.file)
    if not target.exists():
        print(f"[ERR] Файл не найден: {target}")
        raise SystemExit(1)
    with get_connection() as conn:
        out_docx = rebuild_dissertation_docx(
            conn,
            source_docx=target,
            max_sections=args.sections,
            ideas_per_section=args.ideas,
        )
    print(f"[OK] Пересобранный файл с 4-цветной разметкой сохранён: {out_docx}")


def cmd_status(_args: argparse.Namespace) -> None:
    # Кроссплатформенный шаблон для путей: поддерживаем и / и \
    mine_pattern_win = "%harvested\\mine\\%"
    mine_pattern_nix = "%harvested/mine/%"

    with get_connection() as conn:
        total_files = conn.execute("SELECT COUNT(*) FROM files").fetchone()[0]
        mine_files = conn.execute(
            f"SELECT COUNT(*) FROM files WHERE rel_path LIKE ? OR rel_path LIKE ?",
            (mine_pattern_win, mine_pattern_nix)
        ).fetchone()[0]
        media_files = conn.execute("SELECT COUNT(*) FROM files WHERE source_container = 'media_archive'").fetchone()[0]
        scan_files = conn.execute("SELECT COUNT(*) FROM files WHERE source_container = 'book_scans'").fetchone()[0]
        baseline_row = conn.execute("SELECT file_name FROM files WHERE is_baseline = 1 LIMIT 1").fetchone()
        total_blocks = conn.execute("SELECT COUNT(*) FROM text_blocks").fetchone()[0]
        unique_blocks = conn.execute("SELECT COUNT(*) FROM text_blocks WHERE status = 'unique'").fetchone()[0]
        ideas_cnt = conn.execute("SELECT COUNT(*) FROM extracted_ideas").fetchone()[0]
        cit_cnt = conn.execute("SELECT COUNT(*) FROM citations").fetchone()[0]
        gost_cnt = conn.execute("SELECT COUNT(*) FROM citations WHERE full_gost_ref != ''").fetchone()[0]

    print("\n=== INTELLECTUAL ATLAS 1.0 — СВОДКА СИСТЕМЫ ===")
    print(f"Всего файлов в базе:          {total_files}")
    print(f"Ваших документов (mine):      {mine_files}")
    print(f"Медиазаписей расшифровано:    {media_files}")
    print(f"Сканов страниц книг (VLM):    {scan_files}")
    print(f"Эталонная монография:         {baseline_row['file_name'] if baseline_row else 'не задана'}")
    print(f"Текстовых блоков всего:       {total_blocks} (уникальных: {unique_blocks})")
    print(f"Извлечено авторских идей:     {ideas_cnt}")
    print(f"Цитат и сносок в базе:        {cit_cnt} (связано с ГОСТ: {gost_cnt})")

    print("\n=== НАСТРОЙКИ ===")
    print(f"Активный профиль:             {ACTIVE_PROFILE or 'ОСНОВНОЙ (корневая база)'}")
    print(f"Каталог данных:               {DATA_DIR}")
    print("===============================================\n")


def cmd_search(args: argparse.Namespace) -> None:
    with get_connection() as conn:
        if args.reindex:
            cnt = rebuild_packed_index(conn)
            print(f"[OK] Поисковый индекс пересобран: {cnt} блоков.")

        ws = get_active_workspace(conn) or {}
        effective_scope = args.scope or ("fresh" if args.outside_phd else ws.get("default_scope", "all"))

        hits = semantic_search(
            conn,
            query=args.query,
            top_k=args.top,
            only_outside_baseline=args.outside_phd,
            scope=effective_scope,
            exclude_file_id=ws.get("base_file_id"),
        )

    if not hits:
        print("Ничего не найдено.")
        return

    print(f"\nРезультаты смыслового поиска по запросу: «{args.query}»\n" + "-" * 70)
    for i, h in enumerate(hits, 1):
        tag = "[ЭТАЛОН PhD]" if h["is_baseline"] else "[АРХИВ / СТАТЬЯ / КНИГА]"
        print(f"{i}. {tag} Сходство: {h['score']} | {h['file_name']}")
        print(f"   Место: {h['section_title']} ({h['locator']})")
        if h["idea_title"]:
            print(f"   Идея:  {h['idea_title']} — {h['idea_thesis']}")
        print(f"   Текст: {h['content'][:450]}{'...' if len(h['content']) > 450 else ''}\n")


def cmd_harvest(_args: argparse.Namespace) -> None:
    harvest_texts.main()


def cmd_scan(_args: argparse.Namespace) -> None:
    scaner.main()


def cmd_analyze(_args: argparse.Namespace) -> None:
    with get_connection() as conn:
        extract_all_documents(conn)
        stats = analyze_block_similarities(conn)
        cnt = rebuild_packed_index(conn)
    print(f"[OK] Анализ уникальности завершён: {stats} | Быстрый индекс: {cnt} блоков")


def cmd_obsidian(_args: argparse.Namespace) -> None:
    run_obsidian_export.main()


def cmd_citations(args: argparse.Namespace) -> None:
    target = Path(args.path) if args.path else None
    with get_connection() as conn:
        extract_all_documents(conn)
        stats = scan_all_citations(conn, only_mine=not args.all, target_path=target)
        bf_cnt = backfill_docx_footnotes_to_blocks(conn)
        report = write_citations_report(conn, stats)
    print(f"[OK] Цитаты и сноски обработаны: {stats} (привязано к блокам: {bf_cnt}) -> {report}")


def cmd_ideas(args: argparse.Namespace) -> None:
    with get_connection() as conn:
        new_cnt = extract_ideas_from_unique_blocks(conn, limit=args.limit, only_mine=True)
        total_cards = export_ideas_graph_to_obsidian(conn)
    print(f"[OK] Новых идей: {new_cnt} | Всего карточек идей в Obsidian: {total_cards}")


def cmd_condense(args: argparse.Namespace) -> None:
    target = Path(args.file)
    if not target.exists():
        print(f"[ERR] Файл не найден: {target}")
        raise SystemExit(1)
    out = condense_docx_to_markdown(target, max_paragraphs=args.limit)
    print(f"[OK] Черновик без 'воды' сохранён: {out}")


def cmd_diff(args: argparse.Namespace) -> None:
    with get_connection() as conn:
        base_row = set_baseline_document(conn, args.baseline)
        if not base_row:
            print(f"[ERR] Эталон не найден: {args.baseline}")
            raise SystemExit(1)
        diff_data = compute_diff_against_baseline(conn, novelty_threshold=args.threshold)
        report_file, obs_dir = export_baseline_diff_reports(diff_data)
    print(f"[OK] Сравнение с {base_row['file_name']} готово: {diff_data['novel_count']} фрагментов -> {obs_dir} (отчёт: {report_file})")


def cmd_audit(args: argparse.Namespace) -> None:
    with get_connection() as conn:
        if args.apply:
            moved = apply_audit_decisions(conn)
            print(f"[OK] Перенесено посторонних файлов: {moved}")
            if moved > 0:
                scaner.main()
        else:
            rep = audit_mine_folder(conn)
            print(f"[OK] Отчёт аудита создан: {rep}")


def cmd_media(args: argparse.Namespace) -> None:
    if args.download or args.url:
        download_from_links_file(single_url=args.url)
    with get_connection() as conn:
        cnt = transcribe_all_media(conn, model_size=args.model)
        if cnt > 0:
            cnt_idx = rebuild_packed_index(conn)
            print(f"[OK] Быстрый поисковый индекс обновлён: {cnt_idx} блоков.")
    print(f"[OK] Медиаархив обновлён (новых расшифровок: {cnt})")


def cmd_ocr_books(_args: argparse.Namespace) -> None:
    with get_connection() as conn:
        stats = process_scanned_books_inbox(conn)
        # Проверка, что stats содержит ожидаемые ключи
        pages_count = stats.get("pages", 0)
        if pages_count > 0:
            cnt_idx = rebuild_packed_index(conn)
            print(f"[OK] Быстрый поисковый индекс обновлён: {cnt_idx} блоков.")
            for md_f in (OBSIDIAN_DIR / "Выписки_из_книг").glob("*.md"):
                export_markdown_to_gost_docx(md_f)
    print(f"[OK] Обработка книжных сканов завершена (выписки продублированы в exports/docx/): {stats}")

def cmd_prepare_scans(args: argparse.Namespace) -> None:
    src = Path(args.path)
    if not src.exists():
        print(f"[ERR] Файл или папка не найдены: {src}")
        raise SystemExit(1)

    cfg = ScanPrepConfig(
        split_spreads=not args.no_split,
        auto_detect_spine=not args.center_split,
        crop_margins=args.crop,
        run_ocr=not args.no_ocr,
        ocr_languages=args.lang,
        force_ocr=args.force_ocr,
    )

    if src.is_dir():
        out_dir = Path(args.out) if args.out else Path("storage/zotero")
        processed = prepare_scans_folder(src, out_dir, cfg)
        print(f"[OK] Обработано PDF-файлов: {len(processed)} -> {out_dir}")
    else:
        out_file = Path(args.out) if args.out else Path("storage/zotero") / src.name
        prepare_scan_pdf(src, out_file, cfg)
        print(f"[OK] Подготовленный PDF сохранён: {out_file}")





def cmd_cite_suggest(args: argparse.Namespace) -> None:
    with get_connection() as conn:
        suggestions = suggest_citations_for_draft(conn, draft_text=args.text, top_k=args.top)
    if not suggestions:
        print("Подходящих цитат пока не найдено.")
        return
    print("\nРекомендованные цитаты под ваш тезис:\n" + "-" * 70)
    for i, s in enumerate(suggestions, 1):
        print(f"{i}. [{s['source_kind']}] Сходство: {s['score']} | {s['locator']}")
        print(f"   Цитата: «{s['quote_text']}»")
        print(f"   ГОСТ:   {s['gost']}\n")


def cmd_backup(args: argparse.Namespace) -> None:
    dest = Path(args.dest) if args.dest else None
    bkp = create_atlas_backup(backup_dir=dest, include_originals=args.with_originals)
    size_mb = bkp.stat().st_size / (1024 * 1024)
    print(f"[OK] Резервная копия создана: {bkp} ({size_mb:.1f} МБ)")


def cmd_assemble(args: argparse.Namespace) -> None:
    with get_connection() as conn:
        out_md = assemble_article_draft(
            conn,
            topic=args.topic,
            top_blocks=args.blocks,
            outside_phd_only=args.outside_phd,
        )
    out_docx = export_markdown_to_gost_docx(out_md)
    print(f"[OK] Конструктор статьи собран в Obsidian: {out_md}")
    print(f"[OK] Дубликат по ГОСТ сохранён в Word:    {out_docx}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="atlas_cli.py",
        description="INTELLECTUAL ATLAS 1.0 — Единый пульт управления научным архивом",
    )

    def cmd_to_docx(args: argparse.Namespace) -> None:
        target = Path(args.path)
        if not target.exists():
            print(f"[ERR] Файл или папка не найдены: {target}")
            raise SystemExit(1)
        # По умолчанию — только верхний уровень; --recursive для всей структуры
        if target.is_dir():
            md_files = list(target.rglob("*.md")) if args.recursive else list(target.glob("*.md"))
        else:
            md_files = [target]
        if not md_files:
            print("[ERR] Не найдено ни одного .md файла для экспорта.")
            raise SystemExit(1)
        for mf in md_files:
            out_d = export_markdown_to_gost_docx(mf)
            print(f"[OK] Экспортировано в ГОСТ .docx: {out_d}")

    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("status", help="Показать сводку по базе, идеям, сноскам и эталону").set_defaults(func=cmd_status)

    p_search = sub.add_parser("search", help="Быстрый смысловой поиск по всем вашим текстам и идеям")
    p_search.add_argument("query", type=str, help="Поисковый запрос на естественном языке")
    p_search.add_argument("--top", type=int, default=6, help="Количество результатов (по умолчанию 6)")
    p_search.add_argument("--outside-phd", action="store_true",
                          help="Искать только вне эталонной монографии (перекрывает --scope)")
    p_search.add_argument("--reindex", action="store_true", help="Принудительно пересобрать быстрый индекс")
    p_search.add_argument("--scope", choices=["fresh", "with-phd", "all"], default="",
                          help="Режим источников: fresh (вне статьи и PhD), with-phd (включая PhD), all")
    p_search.set_defaults(func=cmd_search)

    sub.add_parser("harvest", help="Собрать новые документы с дисков и архивов").set_defaults(func=cmd_harvest)
    sub.add_parser("scan", help="Проиндексировать файлы в storage/originals").set_defaults(func=cmd_scan)
    sub.add_parser("analyze", help="Векторизовать новые блоки и обновить поисковый индекс").set_defaults(func=cmd_analyze)
    sub.add_parser("obsidian", help="Обновить паспорта документов в Obsidian").set_defaults(func=cmd_obsidian)

    p_cit = sub.add_parser("citations", help="Извлечь цитаты, сноски и связать с ГОСТ")
    p_cit.add_argument("--path", type=str, default="", help="Путь к конкретному файлу или папке")
    p_cit.add_argument("--all", action="store_true", help="Сканировать всю базу")
    p_cit.set_defaults(func=cmd_citations)

    p_ideas = sub.add_parser("ideas", help="Извлечь новые идеи из уникальных блоков и обновить граф Obsidian")
    p_ideas.add_argument("--limit", type=int, default=100, help="Сколько блоков обработать за раз")
    p_ideas.set_defaults(func=cmd_ideas)

    p_cond = sub.add_parser("condense", help="Убрать 'воду' из главы .docx с проверкой сохранения терминов")
    p_cond.add_argument("file", type=str, help="Путь к файлу .docx")
    p_cond.add_argument("--limit", type=int, default=25, help="Количество абзацев")
    p_cond.set_defaults(func=cmd_condense)

    p_diff = sub.add_parser("diff", help="Найти фрагменты, не вошедшие в эталонную монографию")
    p_diff.add_argument("--baseline", type=str, default="phd_yarochkin", help="Имя эталонного файла")
    p_diff.add_argument("--threshold", type=float, default=0.72, help="Порог сходства")
    p_diff.set_defaults(func=cmd_diff)

    p_aud = sub.add_parser("audit", help="Аудит авторства в папке mine по списку CV")
    p_aud.add_argument("--apply", action="store_true", help="Применить пометки BOOK из CSV")
    p_aud.set_defaults(func=cmd_audit)

    p_med = sub.add_parser("media", help="Скачать эфиры и расшифровать аудио/видео на GPU")
    p_med.add_argument("--download", action="store_true", help="Скачать ссылки из inbox/media_links.txt")
    p_med.add_argument("--url", type=str, default="", help="Одиночная ссылка на видео/подкаст")
    p_med.add_argument("--model", type=str, default="large-v3", help="Модель Whisper (по умолчанию large-v3)")
    p_med.set_defaults(func=cmd_media)

    sub.add_parser("ocr-books",
                   help="Распознать фото книжных страниц из storage/scans/inbox/ (зелёный/жёлтый маркер + ГОСТ)").set_defaults(
        func=cmd_ocr_books)

    p_prep = sub.add_parser(
        "prepare-scans",
        help="Разрезать PDF-развороты, опционально обрезать поля и добавить OCR-слой для Zotero",
    )
    p_prep.add_argument(
        "path",
        nargs="?",
        default="storage/scans/raw",
        help="Путь к PDF-файлу или папке (по умолчанию storage/scans/raw)",
    )
    p_prep.add_argument("--out", type=str, default="", help="Выходной файл или папка (по умолчанию storage/zotero)")
    p_prep.add_argument("--no-split", action="store_true", help="Не разрезать альбомные развороты пополам")
    p_prep.add_argument("--center-split", action="store_true", help="Резать строго по центру, без автопоиска корешка")
    p_prep.add_argument("--crop", action="store_true", help="Опционально обрезать внешние поля (по умолчанию выкл.)")
    p_prep.add_argument("--no-ocr", action="store_true", help="Пропустить распознавание текста (только нарезка)")
    p_prep.add_argument("--lang", type=str, default="rus+eng", help="Языки OCR (например, rus+eng+deu+lat)")
    p_prep.add_argument("--force-ocr", action="store_true", help="Перезаписать существующий текстовый слой")
    p_prep.set_defaults(func=cmd_prepare_scans)


    p_csug = sub.add_parser("cite-suggest", help="Подобрать цитаты из книг и диссертации под ваш абзац")
    p_csug.add_argument("text", type=str, help="Ваш тезис или черновой абзац")
    p_csug.add_argument("--top", type=int, default=5, help="Сколько цитат предложить")
    p_csug.set_defaults(func=cmd_cite_suggest)

    p_bkp = sub.add_parser("backup", help="Создать резервную копию базы, отчётов и Obsidian")
    p_bkp.add_argument("--dest", type=str, default="", help="Папка назначения для бэкапа")
    p_bkp.add_argument("--with-originals", action="store_true", help="Включить папку storage/originals")
    p_bkp.set_defaults(func=cmd_backup)

    p_asm = sub.add_parser("assemble", help="Собрать план-конструктор новой статьи или главы из фрагментов, идей и цитат ГОСТ")
    p_asm.add_argument("topic", type=str, help="Тема будущей статьи или главы монографии")
    p_asm.add_argument("--blocks", type=int, default=10, help="Сколько опорных фрагментов подобрать (по умолчанию 10)")
    p_asm.add_argument("--outside-phd", action="store_true", help="Брать только материалы, не вошедшие в защищённую PhD")
    p_asm.set_defaults(func=cmd_assemble)

    p_reb = sub.add_parser("rebuild-docx",
                           help="Пересобрать .docx диссертации с 4-цветной разметкой по ГОСТ (зелёный/красный/синий/жёлтый)")
    p_reb.add_argument("file", type=str, help="Путь к исходному .docx файлу диссертации")
    p_reb.add_argument("--sections", type=int, default=0,
                       help="Сколько разделов обработать (0 = вся диссертация целиком)")
    p_reb.add_argument("--ideas", type=int, default=2,
                       help="Сколько новых зелёных идей добавить в каждый раздел (по умолчанию 2)")
    p_reb.set_defaults(func=cmd_rebuild_docx)

    p_cls = sub.add_parser("cluster-topics", help="Раскидать все идеи по тематическим группам (заготовкам отдельных статей)")
    p_cls.add_argument("--articles", type=int, default=10,
                       help="На сколько тематических статей разбить архив (по умолчанию 10)")
    p_cls.add_argument("--include-phd", action="store_true", help="Включить также идеи из защищённой диссертации")
    p_cls.set_defaults(func=cmd_cluster_topics)

    p_ws = sub.add_parser("workspace", help="Управление рабочими пространствами (отдельные статьи и монография)")
    p_ws.add_argument("ws_action", choices=["list", "create", "use"], help="Действие: list, create или use")
    p_ws.add_argument("name", nargs="?", default="", help="Название рабочего пространства")
    p_ws.add_argument("--base", type=str, default="", help="Путь к базовому .docx/.pdf файлу статьи")
    p_ws.add_argument("--scope", choices=["fresh", "with-phd", "all"], default="fresh",
                      help="Режим подбора источников по умолчанию")
    p_ws.set_defaults(func=cmd_workspace)

    p_cmp = sub.add_parser("compare-versions", help="Сравнить две редакции документа (что добавлено, удалено, переписано)")
    p_cmp.add_argument("old_file", type=str, help="Путь к старой версии файла")
    p_cmp.add_argument("new_file", type=str, help="Путь к новой версии файла")
    p_cmp.set_defaults(func=cmd_compare_versions)

    p_bk = sub.add_parser("ingest-book", help="Проанализировать новую книгу (.pdf/.docx) на аргументы ЗА и ПРОТИВ ваших идей")
    p_bk.add_argument("book_file", type=str, help="Путь к файлу новой книги")
    p_bk.add_argument("--matches", type=int, default=35, help="Сколько лучших пересечений проанализировать (по умолчанию 35)")
    p_bk.set_defaults(func=cmd_ingest_book)

    p_todocx = sub.add_parser("to-docx", help="Экспортировать заметку или папку Obsidian (.md) в ГОСТ Word (.docx)")
    p_todocx.add_argument("path", type=str, help="Путь к .md файлу или папке (например, exports/obsidian/Выписки_из_книг)")
    p_todocx.add_argument("--recursive", action="store_true",
                          help="Обрабатывать подпапки рекурсивно (по умолчанию — только верхний уровень)")
    p_todocx.set_defaults(func=cmd_to_docx)

    return parser


if __name__ == "__main__":
    cli_parser = build_parser()
    parsed_args = cli_parser.parse_args()
    parsed_args.func(parsed_args)
