import sqlite3
import numpy as np
import requests

from atlas.config import EMBED_MODEL, OLLAMA_EMBED_URL


def _embed_text(text: str) -> np.ndarray:
    resp = requests.post(
        OLLAMA_EMBED_URL,
        json={"model": EMBED_MODEL, "input": text[:2000]},
        timeout=30,
    )
    resp.raise_for_status()
    vec = np.array(resp.json()["embeddings"], dtype=np.float32).reshape(-1)
    norm = np.linalg.norm(vec)
    return vec / norm if norm > 0 else vec


def suggest_citations_for_draft(conn: sqlite3.Connection, draft_text: str, top_k: int = 5) -> list[dict]:
    """
    Подбирает наиболее уместные цитаты из сканов книг (зелёный маркер) и сносок диссертации
    под заданный вами тезис или абзац новой статьи, возвращая их вместе с готовой ссылкой по ГОСТ.
    """
    rows = conn.execute(
        """
        SELECT c.id, c.citation_type, c.locator, c.quote_text, c.short_ref, c.full_gost_ref, f.file_name
        FROM citations c
        JOIN files f ON c.file_id = f.id
        WHERE c.citation_type IN ('book_green_quote', 'footnote')
          AND LENGTH(c.quote_text) >= 25
        """
    ).fetchall()

    if not rows:
        return []

    query_vec = _embed_text(draft_text)
    scored: list[tuple[float, sqlite3.Row]] = []

    for r in rows:
        q_vec = _embed_text(r["quote_text"])
        sim = float(query_vec @ q_vec)
        scored.append((sim, r))

    scored.sort(key=lambda item: item[0], reverse=True)
    results: list[dict] = []
    for sim, r in scored[:top_k]:
        src_kind = "Скан книги (зелёный маркер)" if r["citation_type"] == "book_green_quote" else "Сноска из диссертации"
        results.append(
            {
                "score": round(sim, 3),
                "source_kind": src_kind,
                "locator": r["locator"],
                "quote_text": r["quote_text"],
                "short_ref": r["short_ref"] or "",
                "gost": r["full_gost_ref"] or "ГОСТ не привязан (проверить фото титула)",
                "file_name": r["file_name"],
            }
        )
    return results