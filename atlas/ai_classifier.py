import json
import requests

OLLAMA_GENERATE_URL = "http://localhost:11434/api/generate"
CLASSIFIER_MODEL = "qwen2.5:7b"  # Быстрая и точная модель для JSON-классификации

ALLOWED_GENRES = [
    "Диссертация",
    "Главы_диссертации",
    "Статьи",
    "Отзывы",
    "Речи",
    "Документы",
    "Заметки",
]


def classify_document_with_ai(
    file_name: str,
    char_count: int,
    text_sample: str,
    extracted_abstract: str,
    extracted_keywords: str,
) -> dict:
    prompt = f"""Ты — научный архивариус. Проанализируй фрагмент документа и верни строго JSON без пояснений.

Имя файла: {file_name}
Полный объём документа: {char_count} символов.
Найденная в тексте аннотация: {extracted_abstract or "нет"}
Найденные в тексте ключевые слова: {extracted_keywords or "нет"}

Фрагмент текста:
---
{text_sample[:3200]}
---

Правила выбора поля "genre" (выбери РОВНО ОДНО значение из списка):
- "Диссертация" (если объём > 120000 символов и это полный текст диссертации с введением/главами)
- "Главы_диссертации" (если это отдельная глава, параграф или раздел диссертации)
- "Статьи" (научная статья, тезисы конференции, глава коллективной монографии)
- "Отзывы" (отзыв научного руководителя, рецензия, отзыв оппонента, автореферат)
- "Речи" (текст доклада, публичного выступления, лекции, презентации)
- "Документы" (рабочие программы, справки, заявления, договоры, учебные планы, списки литературы)
- "Заметки" (черновые наброски, конспекты, дневниковые или рабочие записи)

Верни JSON строго следующей структуры:
{{
  "genre": "...",
  "topics": ["тема 1", "тема 2"],
  "keywords": ["слово 1", "слово 2", "слово 3", "слово 4", "слово 5"],
  "summary": "Краткая суть документа в 2-3 предложениях на русском языке"
}}"""

    resp = requests.post(
        OLLAMA_GENERATE_URL,
        json={
            "model": CLASSIFIER_MODEL,
            "prompt": prompt,
            "format": "json",
            "stream": False,
            "options": {"temperature": 0.1},
        },
        timeout=90,
    )
    resp.raise_for_status()
    raw = resp.json().get("response", "{}")
    data = json.loads(raw)

    genre = data.get("genre", "Заметки")
    if genre not in ALLOWED_GENRES:
        genre = "Заметки"

    topics = [str(t).strip() for t in data.get("topics", []) if str(t).strip()][:5]
    keywords = [str(k).strip() for k in data.get("keywords", []) if str(k).strip()][:8]
    summary = str(data.get("summary", "")).strip()

    return {
        "genre": genre,
        "topics": topics,
        "keywords": keywords,
        "summary": summary,
    }
