import sqlite3
import numpy as np
import requests

from atlas.config import (
    EMBED_MODEL,
    EMBEDDINGS_DIR,
    EXACT_DUP_THRESHOLD,
    OLLAMA_EMBED_URL,
    REVISED_THRESHOLD,
)
from atlas.db import log_audit

BATCH_SIZE = 64
CHUNK_SIZE = 1024  # Обработка матриц кусками (~430 МБ ОЗУ вместо 42.6 ГБ)


def get_embeddings_batch(texts: list[str]) -> list[np.ndarray]:
    resp = requests.post(
        OLLAMA_EMBED_URL,
        json={"model": EMBED_MODEL, "input": texts},
        timeout=120,
    )
    resp.raise_for_status()
    raw_vectors = resp.json()["embeddings"]
    result: list[np.ndarray] = []
    for item in raw_vectors:
        vec = np.array(item, dtype=np.float32)
        norm = np.linalg.norm(vec)
        result.append(vec / norm if norm > 0 else vec)
    return result


def analyze_block_similarities(conn: sqlite3.Connection) -> dict[str, int]:
    EMBEDDINGS_DIR.mkdir(parents=True, exist_ok=True)
    blocks = conn.execute(
        """
        SELECT tb.id, tb.file_id, tb.content
        FROM text_blocks tb
        ORDER BY tb.id
        """
    ).fetchall()

    if not blocks:
        return {"total": 0, "unique": 0, "revised": 0, "duplicate": 0}

    # 1. Досчитываем векторы только для новых блоков (уже посчитанные 106к пропустятся)
    missing = [b for b in blocks if not (EMBEDDINGS_DIR / f"block_{b['id']}.npy").exists()]
    if missing:
        print(f"[INFO] Векторизация новых блоков: {len(missing)} шт. (пакетами по {BATCH_SIZE})...")
        for start in range(0, len(missing), BATCH_SIZE):
            batch = missing[start : start + BATCH_SIZE]
            vecs = get_embeddings_batch([b["content"] for b in batch])
            for b, vec in zip(batch, vecs):
                np.save(EMBEDDINGS_DIR / f"block_{b['id']}.npy", vec)
            print(f"  -> обработано {min(start + BATCH_SIZE, len(missing))}/{len(missing)}")

    # 2. Загружаем все векторы из кэша и считаем сходство кусками без переполнения памяти
    print("[INFO] Загрузка кэша векторов в память...")
    block_ids = [b["id"] for b in blocks]
    file_ids = np.array([b["file_id"] for b in blocks], dtype=np.int32)
    matrix = np.vstack([np.load(EMBEDDINGS_DIR / f"block_{bid}.npy") for bid in block_ids])

    conn.execute("DELETE FROM similarity_links")
    stats = {"total": len(blocks), "unique": 0, "revised": 0, "duplicate": 0}
    n = len(blocks)
    all_indices = np.arange(n)

    print(f"[INFO] Сравнение {n} блоков между документами (экономичный режим памяти)...")
    for start in range(0, n, CHUNK_SIZE):
        end = min(start + CHUNK_SIZE, n)
        sub_sim = matrix[start:end] @ matrix.T

        for local_i, i in enumerate(range(start, end)):
            scores = sub_sim[local_i]
            scores = np.where(file_ids != file_ids[i], scores, 0.0)
            max_cross_sim = float(scores.max()) if n > 1 else 0.0

            matches = np.where((scores >= REVISED_THRESHOLD) & (all_indices > i))[0]
            for j in matches:
                score = float(scores[j])
                rel_type = "duplicate" if score >= EXACT_DUP_THRESHOLD else "revised"
                conn.execute(
                    """
                    INSERT OR IGNORE INTO similarity_links (block_a_id, block_b_id, similarity, relation_type)
                    VALUES (?, ?, ?, ?)
                    """,
                    (block_ids[i], block_ids[int(j)], round(score, 4), rel_type),
                )

            if max_cross_sim >= EXACT_DUP_THRESHOLD:
                status = "duplicate"
            elif max_cross_sim >= REVISED_THRESHOLD:
                status = "revised"
            else:
                status = "unique"

            stats[status] += 1
            conn.execute(
                "UPDATE text_blocks SET status = ?, max_similarity = ? WHERE id = ?",
                (status, round(max_cross_sim, 4), block_ids[i]),
            )

        if end % 10240 == 0 or end == n:
            conn.commit()
            print(f"  -> сравнено {end}/{n} блоков")

    log_audit(conn, "SIMILARITY_ANALYZED", "text_blocks", str(stats))
    conn.commit()
    return stats
