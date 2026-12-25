from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest

from app.database import connect, purge_expired_sessions


@pytest.fixture
def session(client):
    session_id = client.post("/sessions", json={}).json()["id"]
    yield session_id
    client.delete(f"/sessions/{session_id}")


def source(client, session, text, role="user"):
    turn = client.post(f"/sessions/{session}/turns", json={"role": role, "content": text}).json()
    return {"session_id": session, "turn_id": turn["id"]}


def propose(client, session, text, **options):
    result = client.post("/memory-proposals", json={**source(client, session, text), **options})
    assert result.status_code == 201, result.text
    return result.json()


def test_confirm_create_update_and_forget(client, session):
    title = f"Ажлын цаг {uuid4().hex}"
    request = source(client, session, f"Санаж ав: {title} — Өглөө 9 цагт ажилладаг")
    result = client.post("/memory-proposals", json={**request, "kind": "profile"})
    assert result.status_code == 201, result.text
    pending = result.json()
    path = f"/memory-proposals/{pending['id']}"
    assert pending["source_text"].startswith("Санаж ав:")
    assert pending["after"]["content"] == "Өглөө 9 цагт ажилладаг"
    assert client.get("/memories", params={"q": title}).json() == []
    assert client.post("/memory-proposals", json=request).json() == pending

    with ThreadPoolExecutor(max_workers=2) as workers:
        approvals = list(workers.map(lambda _: client.post(f"{path}/confirm"), range(2)))
    assert all(result.status_code == 200 for result in approvals)
    applied, retry = [result.json() for result in approvals]
    assert retry == applied
    assert applied["status"] == "applied"
    assert applied["after"] is None
    memory_id = applied["memory_id"]
    memory_path = f"/memories/{memory_id}"
    try:
        assert len(client.get("/memories", params={"q": title}).json()) == 1
        update = propose(client, session, f"Өөрчлөгдсөн: {title} — Өглөө 10 цагт ажилладаг")
        assert update["before"]["content"] == "Өглөө 9 цагт ажилладаг"
        assert client.get(memory_path).json()["version"] == 1
        update_path = f"/memory-proposals/{update['id']}"
        assert client.post(f"{update_path}/confirm").json()["status"] == "applied"
        assert client.post(f"{update_path}/confirm").json()["status"] == "applied"
        assert client.get(memory_path).json()["version"] == 2
        assert client.get(memory_path).json()["content"] == "Өглөө 10 цагт ажилладаг"

        forget = propose(client, session, f"Март: {title}")
        assert forget["before"]["content"] == "Өглөө 10 цагт ажилладаг"
        assert client.get(memory_path).status_code == 200
        forget_path = f"/memory-proposals/{forget['id']}"
        assert client.post(f"{forget_path}/confirm").json()["status"] == "applied"
        assert client.post(f"{forget_path}/confirm").json()["status"] == "applied"
        assert client.get(memory_path).status_code == 404
        assert client.get("/memories/search", params={"q": title, "mode": "lexical"}).json()["results"] == []
    finally:
        client.delete(memory_path)


def test_conflicts_rejection_and_source_validation(client, session):
    title = f"Туршилт {uuid4().hex}"
    draft = propose(client, session, f"Санаж ав: {title} — Санал")
    path = f"/memory-proposals/{draft['id']}"
    assert client.post(f"{path}/reject").json()["status"] == "rejected"
    assert client.post(f"{path}/confirm").status_code == 409
    assert client.get("/memories", params={"q": title}).json() == []

    entry = {"kind": "conversation", "title": title, "content": "Эхний утга"}
    first = propose(client, session, f"Санаж ав: {title} — Түрүүлж бичсэн")
    manual = client.post("/memories", json=entry).json()
    memory_path = f"/memories/{manual['id']}"
    second_path = None
    try:
        assert client.post(f"/memory-proposals/{first['id']}/confirm").status_code == 409
        edit = propose(client, session, f"Өөрчлөгдсөн: {title} — Хуучирсан санал")
        client.put(memory_path, json={**entry, "version": 1, "content": "Өөр сувгаар шинэчилсэн"})
        assert client.get(f"/memory-proposals/{edit['id']}").json()["stale"]
        assert client.post(f"/memory-proposals/{edit['id']}/confirm").status_code == 409
        assert client.get(memory_path).json()["content"] == "Өөр сувгаар шинэчилсэн"

        second = client.post("/memories", json={**entry, "kind": "interest"}).json()
        second_path = f"/memories/{second['id']}"
        command = source(client, session, f"Март: {title}")
        assert client.post("/memory-proposals", json=command).status_code == 409
        selection = client.post("/memory-proposals", json={**command, "target_memory_id": manual["id"]})
        assert selection.json()["before"]["id"] == manual["id"]
        assistant = source(client, session, f"Март: {title}", role="assistant")
        assert client.post("/memory-proposals", json=assistant).status_code == 422
        assert client.post("/memory-proposals", json={**command, "turn_id": str(uuid4())}).status_code == 404
    finally:
        client.delete(memory_path)
        if second_path:
            client.delete(second_path)


def test_expired_source_cannot_apply(client, session):
    title = f"Түр {uuid4().hex}"
    draft = propose(client, session, f"Санаж ав: {title} — Түр тэмдэглэл")
    with connect() as connection:
        connection.execute(
            """
            UPDATE memory_sessions
            SET created_at = now() - interval '2 minutes', expires_at = now() - interval '1 minute'
            WHERE id = %s
            """,
            (session,),
        )
    path = f"/memory-proposals/{draft['id']}"
    assert client.post(f"{path}/confirm").status_code == 410
    assert purge_expired_sessions() >= 1
    assert client.get(path).status_code == 404
    assert client.get("/memories", params={"q": title}).json() == []
