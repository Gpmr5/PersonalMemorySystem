from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator


MemoryKind = Literal["profile", "interest", "goal", "conversation"]
Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
Content = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]


class MemoryInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: MemoryKind
    title: Title
    content: Content

    @field_validator("title", "content")
    @classmethod
    def reject_null_character(cls, value: str) -> str:
        if "\x00" in value:
            raise ValueError("Text cannot contain a null character")
        return value


class MemoryUpdate(MemoryInput):
    version: Annotated[int, Field(strict=True, ge=1)]


class Memory(MemoryUpdate):
    id: UUID
    created_at: datetime
    updated_at: datetime


def insert_memory(connection, memory: MemoryInput):
    return connection.execute(
        "INSERT INTO memories (id, kind, title, content) VALUES (%s, %s, %s, %s) RETURNING *",
        (uuid4(), memory.kind, memory.title, memory.content),
    ).fetchone()


def replace_memory(connection, memory_id: UUID, memory: MemoryUpdate):
    return connection.execute(
        """
        UPDATE memories
        SET kind = %s, title = %s, content = %s,
            version = version + 1, updated_at = clock_timestamp()
        WHERE id = %s AND version = %s RETURNING *
        """,
        (memory.kind, memory.title, memory.content, memory_id, memory.version),
    ).fetchone()
