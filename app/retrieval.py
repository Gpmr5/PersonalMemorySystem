import json
from typing import Literal

from psycopg import Connection

from app.embeddings import SemanticUnavailable, get_encoder


SearchMode = Literal["lexical", "semantic", "hybrid"]
MIN_SIMILARITY = 0.82
BATCH_SIZE = 16


def lexical_results(connection: Connection, query: str, kind: str | None, limit: int):
    return connection.execute(
        """
        SELECT m.*, NULL::double precision AS similarity FROM memories m
        WHERE (%s::text IS NULL OR kind = %s)
          AND (strpos(lower(title), lower(%s)) > 0 OR strpos(lower(content), lower(%s)) > 0)
        ORDER BY updated_at DESC, id DESC LIMIT %s
        """,
        (kind, kind, query, query, limit),
    ).fetchall()


def refresh_embeddings(connection: Connection, encoder, kind: str | None):
    # Snapshot candidates once so continuous edits cannot keep a search running forever.
    pending = connection.execute(
        """
        SELECT m.id, m.version, m.title, m.content FROM memories m
        LEFT JOIN memory_embeddings e ON e.memory_id = m.id
        WHERE (%s::text IS NULL OR m.kind = %s)
          AND (e.memory_version IS DISTINCT FROM m.version
               OR e.model_version IS DISTINCT FROM %s)
        ORDER BY m.id
        """,
        (kind, kind, encoder.version),
    ).fetchall()

    for start in range(0, len(pending), BATCH_SIZE):
        batch = pending[start:start + BATCH_SIZE]
        vectors = encoder.encode(
            [f"{row['title']}\n{row['content']}" for row in batch], query=False
        )
        with connection.cursor() as cursor:
            cursor.executemany(
                """
                INSERT INTO memory_embeddings (memory_id, memory_version, model_version, embedding)
                SELECT id, version, %s, %s::vector
                FROM memories WHERE id = %s AND version = %s FOR SHARE
                ON CONFLICT (memory_id) DO UPDATE SET
                    memory_version = excluded.memory_version,
                    model_version = excluded.model_version,
                    embedding = excluded.embedding
                WHERE memory_embeddings.memory_version <= excluded.memory_version
                """,
                [
                    (encoder.version, json.dumps(vector.tolist(), allow_nan=False), row["id"], row["version"])
                    for row, vector in zip(batch, vectors, strict=True)
                ],
            )


def search(connection: Connection, query: str, mode: SearchMode, kind: str | None, limit: int):
    if mode == "lexical":
        return mode, None, lexical_results(connection, query, kind, limit)

    try:
        table = connection.execute("SELECT to_regclass('memory_embeddings') AS name").fetchone()
        if table["name"] is None:
            raise SemanticUnavailable("Vector storage is not enabled")
        encoder = get_encoder()
        query_vector = json.dumps(encoder.encode([query], query=True)[0].tolist(), allow_nan=False)
        with connection.transaction():
            refresh_embeddings(connection, encoder, kind)
    except SemanticUnavailable as error:
        return "lexical", str(error), lexical_results(connection, query, kind, limit)

    rows = connection.execute(
        """
        WITH scored AS (
            SELECT m.*, 1 - (e.embedding <=> %s::vector) AS similarity,
                   (strpos(lower(m.title), lower(%s)) > 0
                    OR strpos(lower(m.content), lower(%s)) > 0) AS lexical_match
            FROM memories m
            LEFT JOIN memory_embeddings e ON e.memory_id = m.id
                AND e.memory_version = m.version AND e.model_version = %s
            WHERE (%s::text IS NULL OR m.kind = %s)
        )
        SELECT * FROM scored
        WHERE similarity >= %s OR (%s AND lexical_match)
        ORDER BY coalesce(similarity, 0) + CASE WHEN %s AND lexical_match THEN 0.1 ELSE 0 END DESC,
                 updated_at DESC, id DESC
        LIMIT %s
        """,
        (query_vector, query, query, encoder.version, kind, kind, MIN_SIMILARITY,
         mode == "hybrid", mode == "hybrid", limit),
    ).fetchall()
    for row in rows:
        del row["lexical_match"]
    return mode, None, rows
