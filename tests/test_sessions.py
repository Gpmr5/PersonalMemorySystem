from uuid import uuid4

from app.database import connect, purge_expired_sessions


def test_sessions_are_isolated_and_context_is_bounded(client):
    first = client.post("/sessions", json={})
    second = client.post("/sessions", json={"ttl_seconds": 60})
    assert first.status_code == second.status_code == 201
    first_path = f"/sessions/{first.json()['id']}"
    second_path = f"/sessions/{second.json()['id']}"

    try:
        turns = []
        for role, content in [("user", "Хуучин"), ("assistant", "Хариу"), ("user", "Асуулт")]:
            result = client.post(f"{first_path}/turns", json={"role": role, "content": content})
            assert result.status_code == 201
            turns.append(result.json())

        assert client.get(f"{second_path}/context").json() == []
        assert client.get(f"{first_path}/context", params={"limit": 2}).json() == turns[-2:]
        assert client.get(f"{first_path}/context", params={"max_chars": 6}).json() == turns[-1:]
        assert client.get(f"{first_path}/context", params={"max_chars": 5}).json() == []

        retry = {field: turns[0][field] for field in ("id", "role", "content")}
        assert client.post(f"{first_path}/turns", json=retry).status_code == 200
        assert client.post(f"{first_path}/turns", json={**retry, "content": "Өөр"}).status_code == 409
        assert client.get(f"{first_path}/context").json() == turns

        closed = client.post(f"{first_path}/close").json()
        assert closed["closed_at"] is not None
        assert client.post(f"{first_path}/close").json() == closed
        assert client.post(f"{first_path}/turns", json={"role": "user", "content": "Шинэ"}).status_code == 409
        assert client.get(f"{first_path}/context").json() == turns
    finally:
        assert client.delete(first_path).status_code == 204
        assert client.delete(second_path).status_code == 204

    assert client.get(f"{first_path}/context").status_code == 404
    with connect() as connection:
        remaining = connection.execute(
            "SELECT 1 FROM memory_turns WHERE session_id = %s", (first.json()["id"],)
        ).fetchone()
        assert remaining is None


def test_expiry_blocks_access_and_purge_deletes_turns(client):
    session = client.post("/sessions", json={"ttl_seconds": 60}).json()
    session_id = session["id"]
    path = f"/sessions/{session_id}"
    turn = {"id": str(uuid4()), "role": "user", "content": "Түр тэмдэглэл"}
    assert client.post(f"{path}/turns", json=turn).status_code == 201

    with connect() as connection:
        connection.execute(
            """
            UPDATE memory_sessions
            SET created_at = now() - interval '2 minutes', expires_at = now() - interval '1 minute'
            WHERE id = %s
            """,
            (session_id,),
        )

    assert client.get(f"{path}/context").status_code == 410
    assert client.post(f"{path}/turns", json=turn).status_code == 410
    assert client.post(f"{path}/close").status_code == 410
    assert purge_expired_sessions() >= 1
    assert client.get(f"{path}/context").status_code == 404
    with connect() as connection:
        remaining = connection.execute(
            "SELECT 1 FROM memory_turns WHERE session_id = %s", (session_id,)
        ).fetchone()
        assert remaining is None


def test_invalid_session_input(client):
    assert client.post("/sessions", json={"ttl_seconds": 59}).status_code == 422
    assert client.post("/sessions", json={"ttl_seconds": 86401}).status_code == 422
    path = f"/sessions/{uuid4()}"
    assert client.post(f"{path}/turns", json={"role": "system", "content": "Шалгалт"}).status_code == 422
    assert client.post(f"{path}/turns", json={"role": "user", "content": "a\x00b"}).status_code == 422
    assert client.get(f"{path}/context", params={"limit": 51}).status_code == 422
