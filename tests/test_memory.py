from uuid import uuid4

from fastapi.testclient import TestClient

from app.main import app


def test_memory_lifecycle(client):
    token = uuid4().hex
    original = {"kind": "goal", "title": "  Монгол тайлан  ", "content": f"Баасан гараг {token} %_"}
    created = client.post("/memories", json=original)
    assert created.status_code == 201
    memory = created.json()
    assert memory["title"] == "Монгол тайлан"
    assert memory["version"] == 1
    path = f"/memories/{memory['id']}"
    try:
        with TestClient(app) as second_client:
            assert second_client.get(path).json() == memory
        assert client.get("/memories", params={"kind": "goal", "q": f"{token} %_"}).json() == [memory]
        assert client.get("/memories", params={"kind": "interest", "q": token}).json() == []
        assert client.get("/memories", params={"q": token, "limit": 1, "offset": 1}).json() == []
        update = {**original, "content": f"Даваа гараг {token}", "version": 1}
        changed = client.put(path, json=update)
        assert changed.status_code == 200
        assert changed.json()["version"] == 2
        assert changed.json()["content"] == update["content"]
        assert client.put(path, json=update).status_code == 409
        assert client.get(path).json() == changed.json()
    finally:
        assert client.delete(path).status_code == 204
    assert client.get(path).status_code == 404
    assert client.put(path, json=update).status_code == 404
    assert client.get("/memories", params={"q": token}).json() == []
    assert client.delete(path).status_code == 404


def test_invalid_input(client):
    entry = {"kind": "goal", "title": "   ", "content": "Мэдээлэл"}
    assert client.post("/memories", json=entry).status_code == 422
    assert client.get("/memories", params={"kind": "unknown"}).status_code == 422
    assert client.get("/memories", params={"limit": 0}).status_code == 422
    assert client.post("/memories", json={**entry, "title": "Bad\x00title"}).status_code == 422
    assert client.get("/memories", params={"q": "Bad\x00query"}).status_code == 422
