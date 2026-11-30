import sqlite3
import numpy as np
import requests

from atlas.config import (
    BASE_DIR,
    EMBED_MODEL,
    EMBEDDINGS_DIR,
    OLLAMA_EMBED_URL,
)

PACKED_INDEX_PATH = BASE_DIR / "index" / "mine_vectors_pack.npz"


def _embed_query(text: str) -> np.ndarray:
    resp = requests.post(
        OLLAMA_EMBED_URL,
        json={"model": EMBED_MODEL, "input": text},
        timeout=30,
    )
    resp.raise_for_status()
    raw_emb = resp.json()["embeddings"]
    # Приводим вектор к строго одномерному массиву длины 1024 независимо от вложенности ответа Ollama
    vec = np.array(raw_emb, dtype=np.float32).reshape(-1)
    norm = np.linalg.norm(vec)
    return vec / norm if norm > 0 else vec



def rebuild_packed_index(conn: sqlite3.Connection) -> int:
    """
    Собирает векторы всех ваших уникальных/переработанных блоков (mine + эталонная диссертация)
    в единый быстрый бинарный индекс mine_vectors_pack.npz для мгновенного поиска.
    """
    PACKED_INDEX_PATH.parent.mkdir(parents=True, exist_ok=True)
    rows = conn.execute(
        """
        SELECT tb.id
        FROM text_blocks tb
        JOIN files f ON tb.file_id = f.id
        WHERE (f.rel_path LIKE '%harvested\\mine\\%' OR f.source_container = 'originals' OR f.is_baseline = 1)
          AND tb.status != 'duplicate'
        ORDER BY tb.id
        """
    ).fetchall()

    valid_ids: list[int] = []
    vecs: list[np.ndarray] = []

    for r in rows:
        bid = r["id"]
        vf = EMBEDDINGS_DIR / f"block_{bid}.npy"
        if vf.exists():
            valid_ids.append(bid)
            vecs.append(np.load(vf))

    if not valid_ids:
        return 0

    matrix = np.vstack(vecs).astype(np.float32)
    np.savez(PACKED_INDEX_PATH, block_ids=np.array(valid_ids, dtype=np.int32), matrix=matrix)
    return len(valid_ids)

def semantic_search(
    conn: sqlite3.Connection,
    query: str,
    top_k: int = 8,
    only_outside_baseline: bool = False,
    scope: str = "all",
    exclude_file_id: int | None = None,
) -> list[dict]:
    """
    Ищет наиболее близкие по смыслу фрагменты с учётом рабочего пространства:
    - scope='fresh': исключает и базовый файл текущего пространства, и защищённую PhD
    - scope='with-phd': исключает только базовый файл текущей статьи, но разрешает брать фрагменты из PhD
    - scope='all': ищет по всему архиву без ограничений
    """
    if not PACKED_INDEX_PATH.exists():
        print("[INFO] Первичная упаковка быстрого поискового индекса (займёт несколько секунд)...")
        rebuild_packed_index(conn)

    if not PACKED_INDEX_PATH.exists():
        return []

    data = np.load(PACKED_INDEX_PATH)
    block_ids = data["block_ids"]
    matrix = data["matrix"]

    q_vec = _embed_query(query)
    scores = matrix @ q_vec
    ranked_indices = np.argsort(-scores)

    results: list[dict] = []
    for idx in ranked_indices:
        bid = int(block_ids[int(idx)])
        score = float(scores[int(idx)])

        row = conn.execute(
            """
            SELECT tb.id, tb.file_id, tb.locator, tb.section_title, tb.content, tb.status,
                   f.file_name, f.rel_path, f.is_baseline
            FROM text_blocks tb
            JOIN files f ON tb.file_id = f.id
            WHERE tb.id = ?
            """,
            (bid,),
        ).fetchone()

        if not row:
            continue

        # Фильтрация по рабочему пространству и диссертации
        if exclude_file_id is not None and row["file_id"] == exclude_file_id:
            continue
        if (only_outside_baseline or scope == "fresh") and row["is_baseline"] == 1:
            continue

        idea_row = conn.execute(
            "SELECT idea_title, thesis FROM extracted_ideas WHERE block_id = ?",
            (bid,),
        ).fetchone()

        results.append(
            {
                "block_id": row["id"],
                "file_id": row["file_id"],
                "score": round(score, 3),
                "file_name": row["file_name"],
                "rel_path": row["rel_path"],
                "is_baseline": bool(row["is_baseline"]),
                "section_title": row["section_title"] or "",
                "locator": row["locator"],
                "content": row["content"],
                "idea_title": idea_row["idea_title"] if idea_row else "",
                "idea_thesis": idea_row["thesis"] if idea_row else "",
            }
        )
        if len(results) >= top_k:
            break

    return results

