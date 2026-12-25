import re
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel, ConfigDict, ValidationError

from app.database import connect
from app.memories import Memory, MemoryInput, MemoryKind, MemoryUpdate, Title, insert_memory, replace_memory
from app.sessions import require_session


router = APIRouter(prefix="/memory-proposals", tags=["Memory proposals"])
Operation = Literal["create", "update", "delete"]
ProposalStatus = Literal["pending", "applied", "rejected"]
COMMANDS = {"санаж ав": "create", "өөрчлөгдсөн": "update", "март": "delete"}


class ProposalInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: UUID
    turn_id: UUID
    kind: MemoryKind | None = None
    target_memory_id: UUID | None = None


class Proposal(BaseModel):
    id: UUID
    session_id: UUID
    turn_id: UUID
    operation: Operation
    status: ProposalStatus
    memory_id: UUID | None
    expected_version: int | None
    source_text: str | None = None
    before: Memory | None = None
    after: MemoryInput | None = None
    stale: bool = False


class MemoryTitle(BaseModel):
    title: Title


def parse_command(text: str):
    match = re.fullmatch(r"(санаж ав|өөрчлөгдсөн|март)\s*:\s*(.+)", text, re.IGNORECASE | re.DOTALL)
    if match is None:
        raise HTTPException(status_code=422, detail="Use Санаж ав:, Өөрчлөгдсөн:, or Март:")
    operation = COMMANDS[match[1].lower()]
    payload = match[2]
    if operation == "delete":
        title, content = payload, None
    else:
        parts = re.split(r"\s+[—–-]\s+", payload, maxsplit=1)
        if len(parts) != 2 or not parts[1].strip():
            raise HTTPException(status_code=422, detail="Separate the title and content with a spaced dash")
        title, content = parts[0], parts[1].strip()
    try:
        return operation, MemoryTitle(title=title).title, content
    except ValidationError:
        raise HTTPException(status_code=422, detail="Enter a title between 1 and 160 characters") from None


def matching_memories(connection, title, kind=None, target=None):
    return connection.execute(
        """
        SELECT * FROM memories
        WHERE lower(title) = lower(%s) AND (%s::text IS NULL OR kind = %s)
          AND (%s::uuid IS NULL OR id = %s)
        ORDER BY id LIMIT 2
        """,
        (title, kind, kind, target, target),
    ).fetchall()


def preview(connection, proposal):
    if proposal["status"] != "pending":
        return proposal
    return connection.execute(
        """
        SELECT p.*, t.content AS source_text,
               CASE WHEN m.id IS NOT NULL THEN row_to_json(m) END AS before,
               CASE WHEN p.expected_version IS NOT NULL THEN m.id IS NULL ELSE false END AS stale,
               CASE WHEN p.proposed_content IS NOT NULL THEN
                   json_build_object('kind', p.proposed_kind, 'title', p.proposed_title,
                                     'content', p.proposed_content)
               END AS after
        FROM memory_proposals p
        JOIN memory_turns t ON t.session_id = p.session_id AND t.id = p.turn_id
        LEFT JOIN memories m ON m.id = p.memory_id AND m.version = p.expected_version
        WHERE p.id = %s
        """,
        (proposal["id"],),
    ).fetchone()


def get_active_proposal(connection, proposal_id: UUID, *, writing: bool = False):
    reference = connection.execute(
        "SELECT session_id FROM memory_proposals WHERE id = %s", (proposal_id,)
    ).fetchone()
    if reference is None:
        raise HTTPException(status_code=404, detail="Proposal not found")
    # Lock the source session before the proposal so expiry cleanup and approval serialize.
    require_session(connection, reference["session_id"], writing=writing)
    return connection.execute("SELECT * FROM memory_proposals WHERE id = %s", (proposal_id,)).fetchone()


@router.post("", status_code=201, response_model=Proposal)
def propose(request: ProposalInput, response: Response):
    with connect() as connection:
        require_session(connection, request.session_id, writing=True)
        source = connection.execute(
            "SELECT role, content FROM memory_turns WHERE session_id = %s AND id = %s",
            (request.session_id, request.turn_id),
        ).fetchone()
        if source is None:
            raise HTTPException(status_code=404, detail="Source turn not found in this session")
        if source["role"] != "user":
            raise HTTPException(status_code=422, detail="Only a user turn can propose a memory change")
        existing = connection.execute(
            "SELECT * FROM memory_proposals WHERE session_id = %s AND turn_id = %s",
            (request.session_id, request.turn_id),
        ).fetchone()
        if existing is not None:
            response.status_code = 200
            return preview(connection, existing)

        operation, title, content = parse_command(source["content"])
        kind = request.kind
        memory_id = expected_version = None
        if operation == "create":
            if request.target_memory_id is not None:
                raise HTTPException(status_code=422, detail="A new memory cannot target an existing ID")
            kind = kind or "conversation"
            if matching_memories(connection, title, kind):
                raise HTTPException(status_code=409, detail="A memory with this title and kind already exists")
        else:
            matches = matching_memories(connection, title, kind, request.target_memory_id)
            if not matches:
                raise HTTPException(status_code=404, detail="No matching memory title")
            if len(matches) > 1:
                raise HTTPException(status_code=409, detail="Multiple memories match; supply target_memory_id")
            target = matches[0]
            memory_id, expected_version, kind = target["id"], target["version"], target["kind"]

        proposal = connection.execute(
            """
            INSERT INTO memory_proposals (
                id, session_id, turn_id, operation, memory_id, expected_version,
                proposed_kind, proposed_title, proposed_content
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING *
            """,
            (uuid4(), request.session_id, request.turn_id, operation, memory_id,
             expected_version, kind, title, content),
        ).fetchone()
        return preview(connection, proposal)


@router.get("/{proposal_id}", response_model=Proposal)
def read_proposal(proposal_id: UUID):
    with connect() as connection:
        return preview(connection, get_active_proposal(connection, proposal_id))


def mark_decided(connection, proposal_id, status, memory_id):
    return connection.execute(
        """
        UPDATE memory_proposals
        SET status = %s, memory_id = %s, proposed_title = NULL,
            proposed_content = NULL, proposed_kind = NULL
        WHERE id = %s RETURNING *
        """,
        (status, memory_id, proposal_id),
    ).fetchone()


@router.post("/{proposal_id}/confirm", response_model=Proposal)
def confirm_proposal(proposal_id: UUID):
    with connect() as connection:
        proposal = get_active_proposal(connection, proposal_id, writing=True)
        if proposal["status"] == "applied":
            return proposal
        if proposal["status"] == "rejected":
            raise HTTPException(status_code=409, detail="Proposal was rejected")

        memory_id = proposal["memory_id"]
        operation = proposal["operation"]
        if operation == "delete":
            changed = connection.execute(
                "DELETE FROM memories WHERE id = %s AND version = %s RETURNING id",
                (memory_id, proposal["expected_version"]),
            ).fetchone()
        else:
            values = {
                "kind": proposal["proposed_kind"],
                "title": proposal["proposed_title"],
                "content": proposal["proposed_content"],
            }
            if operation == "create":
                # Manual writes use the same table; serialize the final duplicate check with them.
                connection.execute("LOCK TABLE memories IN SHARE ROW EXCLUSIVE MODE")
                if matching_memories(connection, values["title"], values["kind"]):
                    raise HTTPException(status_code=409, detail="A memory with this title and kind already exists")
                changed = insert_memory(connection, MemoryInput(**values))
            else:
                changed = replace_memory(
                    connection, memory_id, MemoryUpdate(**values, version=proposal["expected_version"])
                )

        if changed is None:
            raise HTTPException(status_code=409, detail="Memory changed after preview; make a new proposal")
        return mark_decided(connection, proposal_id, "applied", changed["id"])


@router.post("/{proposal_id}/reject", response_model=Proposal)
def reject_proposal(proposal_id: UUID):
    with connect() as connection:
        proposal = get_active_proposal(connection, proposal_id, writing=True)
        if proposal["status"] == "applied":
            raise HTTPException(status_code=409, detail="Proposal was already applied")
        if proposal["status"] == "rejected":
            return proposal
        return mark_decided(connection, proposal_id, "rejected", proposal["memory_id"])
