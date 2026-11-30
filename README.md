# INTELLECTUAL ATLAS 1.0

**Локальная эпистемическая база знаний и исследовательская среда на базе LLM/RAG для гуманитарных наук**  
*Local Epistemic Knowledge Base and LLM/RAG Research Environment for Humanities*

**Автор / Author:** Ярычкин Дмитрий Андреевич, к.ф.н. / Dmitry Yarochkin, PhD ([ORCID: 0000-0002-6133-7681](https://orcid.org))  
**Лаборатория / Affiliation:** «Лаборатория цифровой философии» (Санкт-Петербург) / Digital Philosophy Lab, Saint Petersburg

---

## 1. О проекте / Overview

**INTELLECTUAL ATLAS 1.0** — локальная исследовательская система (Python 3.12 / SQLite / Ollama / PyMuPDF / Whisper GPU) для каталогизации, дедупликации, семантического поиска, анализа книжных маргиналий и реконструкции эволюции идей в больших персональных научных архивах (диссертации, статьи, черновики, сканы книг, PDF с пометками, радио- и видеоэфиры).

Система спроектирована вокруг принципов **когнитивной автономии исследователя**, **приватности неопубликованных рукописей (Local-First)** и **строгого провенанса (доказуемости каждого тезиса с привязкой к ГОСТ Р 7.0.5–2008)**.

---

## 2. Реализованная модульная архитектура (`atlas/` + `atlas_cli.py`)

* **Инвентаризация, дедупликация и аудит авторства (`harvest_texts.py`, `scaner.py`, `atlas/author_auditor.py`):** рекурсивный сбор документов (`.docx`, `.pdf`, `.md`, `.txt`) и архивов, контроль дубликатов по `SHA-256` и косинусному сходству (`bge-m3`), очистка авторского корпуса по списку публикаций из CV (`audit`).
* **Эталонный текст, эволюция идей и сравнение редакций (`atlas/baseline_diff.py`, `atlas/idea_extractor.py`, `atlas/idea_evolution.py`, `atlas/version_comparator.py`):** сопоставление архива с эталонной диссертацией (`diff`), извлечение атомарных идей (`ideas`) в граф Obsidian, поиск «отброшенных ветвей» и противоречий (`evolution`), матричное сравнение редакций (`compare-versions`).
* **Научный аппарат и живые сноски (`atlas/citation_scanner.py`, `atlas/footnote_linker.py`, `atlas/citation_advisor.py`):** извлечение подстрочных сносок, разрешение «Там же» / «Ibid.», привязка к ГОСТ Р 7.0.5–2008, сохранение XML-сносок в блоках (`footnotes_json`) и семантический подборщик цитат (`cite-suggest`).
* **Мультимодальный контур (`atlas/book_vlm_ocr.py`, `atlas/book_interrogator.py`, `atlas/media_transcriber.py`):** VLM-сканер бумажных книг (`gemma4:e4b`) с распознаванием титула по ГОСТ и цветовых маркеров (`ocr-books`), диалог с PDF/DOCX-книгами с чтением аннотаций читателя (`ingest-book`: поиск `SUPPORTS` / `REFUTES` / `EXTENDS`) и GPU-расшифровка аудио/видео (`faster-whisper large-v3`).
* **Синтез монографии и 4-цветный редактор Word (`atlas/monograph_assembler.py`, `atlas/docx_rebuilder.py`, `atlas/topic_clusterer.py`, `atlas/workspace_manager.py`, `atlas/docx_exporter.py`):** кластеризация идей в портфель статей (`cluster-topics`), рабочие пространства (`workspace`) и изолированные профили (`--profile`), многопроходная пересборка `.docx` по ГОСТ Р 7.0.11–2011 с сохранением старых сносок и добавлением живых новых сносок (`rebuild-docx`).

---

## 3. Апробация на реальном корпусе (декабрь 2026)

* **Проиндексировано документов:** 1 197 файлов (включая 412 авторских рукописей и статей, расшифровки радиоэфиров, книжные выписки).
* **Текстовых блоков:** 107 872 блока (32 945 уникальных фрагментов вне эталонной диссертации).
* **Концептуальных узлов в графе идей:** 221 карточка.
* **Цитат и сносок в базе:** 59 110 записей (5 793 верифицированы по ГОСТ, 22 920 блоков напрямую связаны с подстрочными сносками).

---

## 4. Быстрый старт (CLI) / Quick Start

```bash
pip install -r requirements.txt

# Тестовый запуск в изолированном профиле на демо-корпусе
python atlas_cli.py --profile demo status
python atlas_cli.py --profile demo search "антропотехника"

# Основные команды рабочего пульта
python atlas_cli.py status
python atlas_cli.py ingest-book ./sample_data/demo_anthropotechnics.md
python atlas_cli.py assemble "Тема новой статьи" --outside-phd
python atlas_cli.py rebuild-docx ./dissertation.docx --sections 0 --ideas 3
```
