from typing import Annotated
from uuid import UUID

import psycopg
from fastapi import FastAPI, HTTPException, Query, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.database import connect
from app.memories import Memory, MemoryInput, MemoryKind, MemoryUpdate, insert_memory, replace_memory
from app.proposals import router as proposals_router
from app.retrieval import SearchMode, search
from app.sessions import router as sessions_router


app = FastAPI(title="JARVIS Personal Memory", version="0.4.0")
app.include_router(sessions_router)
app.include_router(proposals_router)


@app.exception_handler(psycopg.OperationalError)
async def database_unavailable(request, error):
    return JSONResponse(status_code=503, content={"detail": "Memory database unavailable"})


@app.post("/memories", response_model=Memory, status_code=201)
def create_memory(memory: MemoryInput):
    with connect() as connection:
        return insert_memory(connection, memory)


@app.get("/memories", response_model=list[Memory])
def list_memories(
    kind: MemoryKind | None = None,
    q: Annotated[str | None, Query(max_length=160, pattern=r"^[^\x00]*$")] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    search = (q or "").strip()
    with connect() as connection:
        return connection.execute(
            """
            SELECT * FROM memories
            WHERE (%s::text IS NULL OR kind = %s)
              AND (strpos(lower(title), lower(%s)) > 0
                   OR strpos(lower(content), lower(%s)) > 0)
            ORDER BY updated_at DESC, id DESC
            LIMIT %s OFFSET %s
            """,
            (kind, kind, search, search, limit, offset),
        ).fetchall()


class SearchHit(Memory):
    similarity: float | None


class SearchResponse(BaseModel):
    mode: SearchMode
    fallback_reason: str | None
    results: list[SearchHit]


@app.get("/memories/search", response_model=SearchResponse)
def search_memories(
    q: Annotated[str, Query(min_length=1, max_length=400, pattern=r"^[^\x00]*$")],
    mode: SearchMode = "hybrid",
    kind: MemoryKind | None = None,
    limit: Annotated[int, Query(ge=1, le=50)] = 10,
):
    query = q.strip()
    if not query:
        raise HTTPException(status_code=422, detail="Enter a search query")
    with connect() as connection:
        actual_mode, fallback_reason, rows = search(connection, query, mode, kind, limit)
    return SearchResponse(mode=actual_mode, fallback_reason=fallback_reason, results=rows)


@app.get("/memories/{memory_id}", response_model=Memory)
def get_memory(memory_id: UUID):
    with connect() as connection:
        memory = connection.execute(
            "SELECT * FROM memories WHERE id = %s", (memory_id,)
        ).fetchone()
    if memory is None:
        raise HTTPException(status_code=404, detail="Memory not found")
    return memory


@app.put("/memories/{memory_id}", response_model=Memory)
def update_memory(memory_id: UUID, memory: MemoryUpdate):
    with connect() as connection:
        current = connection.execute(
            "SELECT version FROM memories WHERE id = %s FOR UPDATE", (memory_id,)
        ).fetchone()
        if current is None:
            raise HTTPException(status_code=404, detail="Memory not found")
        if current["version"] != memory.version:
            raise HTTPException(status_code=409, detail="Reload the memory before editing")
        return replace_memory(connection, memory_id, memory)


@app.delete("/memories/{memory_id}", status_code=204)
def delete_memory(memory_id: UUID):
    with connect() as connection:
        deleted = connection.execute("DELETE FROM memories WHERE id = %s", (memory_id,))
        if deleted.rowcount == 0:
            raise HTTPException(status_code=404, detail="Memory not found")
    return Response(status_code=204)
