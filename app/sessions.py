from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Query, Response
from psycopg import Connection
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.database import connect


router = APIRouter(prefix="/sessions", tags=["Short-term memory"])


class SessionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: UUID = Field(default_factory=uuid4)
    ttl_seconds: Annotated[int, Field(strict=True, ge=60, le=86400)] = 86400


class Session(BaseModel):
    id: UUID
    created_at: datetime
    expires_at: datetime
    closed_at: datetime | None


class TurnInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: UUID = Field(default_factory=uuid4)
    role: Literal["user", "assistant"]
    content: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000, pattern=r"^[^\x00]*$")
    ]


class Turn(TurnInput):
    session_id: UUID
    created_at: datetime


def require_session(connection: Connection, session_id: UUID, *, writing: bool = False):
    # Keep close, delete and append serialized against this session's context snapshot.
    lock = "FOR UPDATE" if writing else "FOR SHARE"
    session = connection.execute(
        f"SELECT * FROM memory_sessions WHERE id = %s {lock}", (session_id,)
    ).fetchone()
    if session is None:
        raise HTTPException(status_code=404, detail="Session not found")
    clock = connection.execute("SELECT clock_timestamp() AS current_time").fetchone()
    if session["expires_at"] <= clock["current_time"]:
        raise HTTPException(status_code=410, detail="Session expired")
    return session


@router.post("", response_model=Session, status_code=201)
def create_session(settings: SessionInput, response: Response):
    with connect() as connection:
        created = connection.execute(
            """
            INSERT INTO memory_sessions (id, expires_at)
            VALUES (%s, now() + make_interval(secs => %s))
            ON CONFLICT (id) DO NOTHING RETURNING *
            """,
            (settings.id, settings.ttl_seconds),
        ).fetchone()
        if created is not None:
            return created
        response.status_code = 200
        return require_session(connection, settings.id)


@router.post("/{session_id}/turns", response_model=Turn, status_code=201)
def append_turn(session_id: UUID, turn: TurnInput, response: Response):
    with connect() as connection:
        session = require_session(connection, session_id, writing=True)
        existing = connection.execute(
            """
            SELECT id, session_id, role, content, created_at
            FROM memory_turns WHERE session_id = %s AND id = %s
            """,
            (session_id, turn.id),
        ).fetchone()
        if existing is not None:
            if (existing["role"], existing["content"]) != (turn.role, turn.content):
                raise HTTPException(status_code=409, detail="Turn ID already used with different content")
            response.status_code = 200
            return existing
        if session["closed_at"] is not None:
            raise HTTPException(status_code=409, detail="Session is closed")
        return connection.execute(
            """
            INSERT INTO memory_turns (session_id, id, role, content)
            VALUES (%s, %s, %s, %s)
            RETURNING id, session_id, role, content, created_at
            """,
            (session_id, turn.id, turn.role, turn.content),
        ).fetchone()


@router.get("/{session_id}/context", response_model=list[Turn])
def read_context(
    session_id: UUID,
    limit: Annotated[int, Query(ge=1, le=50)] = 12,
    max_chars: Annotated[int, Query(ge=1, le=32000)] = 12000,
):
    with connect() as connection:
        require_session(connection, session_id)
        return connection.execute(
            """
            WITH recent AS (
                SELECT id, session_id, role, content, created_at, position
                FROM memory_turns WHERE session_id = %s
                ORDER BY position DESC LIMIT %s
            ),
            measured AS (
                SELECT *, sum(char_length(content)) OVER (ORDER BY position DESC) AS chars
                FROM recent
            )
            SELECT id, session_id, role, content, created_at
            FROM measured WHERE chars <= %s ORDER BY position
            """,
            (session_id, limit, max_chars),
        ).fetchall()


@router.post("/{session_id}/close", response_model=Session)
def close_session(session_id: UUID):
    with connect() as connection:
        require_session(connection, session_id, writing=True)
        return connection.execute(
            """
            UPDATE memory_sessions SET closed_at = coalesce(closed_at, clock_timestamp())
            WHERE id = %s RETURNING *
            """,
            (session_id,),
        ).fetchone()


@router.delete("/{session_id}", status_code=204)
def delete_session(session_id: UUID):
    with connect() as connection:
        deleted = connection.execute("DELETE FROM memory_sessions WHERE id = %s", (session_id,))
        if deleted.rowcount == 0:
            raise HTTPException(status_code=404, detail="Session not found")
    return Response(status_code=204)
