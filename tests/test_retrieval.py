from array import array

import pytest

from app import retrieval
from app.database import connect, initialize


def test_search_falls_back_without_model(client, monkeypatch):
    monkeypatch.delenv("MEMORY_MODEL_DIRECTORY", raising=False)
    item = client.post("/memories", json={"kind": "goal", "title": "Өглөөний гүйлт", "content": "Даваа"}).json()
    try:
        result = client.get("/memories/search", params={"q": "гүйлт", "mode": "semantic"}).json()
        assert result["mode"] == "lexical"
        assert result["fallback_reason"]
        assert item["id"] in {row["id"] for row in result["results"]}
        assert client.get("/memories/search", params={"q": "   "}).status_code == 422
    finally:
        client.delete(f"/memories/{item['id']}")


def test_vector_freshness_filters_and_delete(client, monkeypatch):
    with connect() as connection:
        if not connection.execute("SELECT 1 FROM pg_extension WHERE extname = 'vector'").fetchone():
            pytest.skip("Enable pgvector in the test database")
    initialize(enable_vector=True)

    class Encoder:
        version = "test-model-v1"

        def encode(self, texts, *, query):
            return [
                array("f", [1, 0] + [0] * 382) if "гүйлт" in text or "running" in text
                else array("f", [0, 1] + [0] * 382)
                for text in texts
            ]

    monkeypatch.setattr(retrieval, "get_encoder", Encoder)
    entry = {"kind": "goal", "title": "Дасгал", "content": "Өглөөний гүйлт"}
    original = client.post("/memories", json=entry).json()
    path = f"/memories/{original['id']}"
    params = {"q": "running", "mode": "semantic", "kind": "goal"}

    try:
        result = client.get("/memories/search", params=params)
        assert result.status_code == 200
        payload = result.json()
        assert payload["mode"] == "semantic"
        assert [(row["id"], row["similarity"]) for row in payload["results"]] == [(original["id"], 1.0)]
        assert client.get("/memories/search", params={**params, "kind": "interest"}).json()["results"] == []
        assert client.put(path, json={**entry, "content": "Ном унших", "version": 1}).status_code == 200
        assert client.get("/memories/search", params=params).json()["results"] == []
        with connect() as connection:
            cached = connection.execute(
                "SELECT memory_version FROM memory_embeddings WHERE memory_id = %s", (original["id"],)
            ).fetchone()
            assert cached["memory_version"] == 2
    finally:
        assert client.delete(path).status_code == 204
    with connect() as connection:
        cached = connection.execute(
            "SELECT 1 FROM memory_embeddings WHERE memory_id = %s", (original["id"],)
        ).fetchone()
        assert cached is None
