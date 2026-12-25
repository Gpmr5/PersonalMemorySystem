import json
import os
from uuid import uuid4
from zipfile import ZipFile

import psycopg
from psycopg.conninfo import make_conninfo
import pytest

from app.backup import backup, checked_archive, export_memories, restore
from app.database import connect


def test_backup_export_and_restore(client, tmp_path):
    admin = os.environ.get("MEMORY_TEST_RESTORE_ADMIN_URL")
    if not admin:
        pytest.skip("Use a disposable cluster and set MEMORY_TEST_RESTORE_ADMIN_URL")
    dsn = os.environ["MEMORY_DATABASE_URL"]
    bundle = tmp_path / "memory.zip"
    exported = tmp_path / "memories.json"
    token = uuid4().hex
    memory = client.post("/memories", json={"kind": "goal", "title": "Бодит ажлын зорилго", "content": token}).json()
    session = client.post("/sessions", json={}).json()
    turn = client.post(
        f"/sessions/{session['id']}/turns",
        json={"role": "user", "content": "Өөрчлөгдсөн: Бодит ажлын зорилго — Шинэ хувилбар"},
    ).json()
    proposal = client.post("/memory-proposals", json={"session_id": session["id"], "turn_id": turn["id"]})
    assert proposal.status_code == 201, proposal.text

    with connect() as connection:
        has_vector = connection.execute("SELECT to_regclass('public.memory_embeddings') AS name").fetchone()["name"]
        if has_vector:
            vector = json.dumps([1] + [0] * 383)
            connection.execute(
                """
                INSERT INTO memory_embeddings (memory_id, memory_version, model_version, embedding)
                VALUES (%s, 1, 'test-model', %s::vector)
                """,
                (memory["id"], vector),
            )
    try:
        manifest = backup(dsn, bundle)
        with checked_archive(bundle) as (_, checked):
            assert checked == manifest
        with pytest.raises(FileExistsError):
            backup(dsn, bundle)

        bad = tmp_path / "bad.zip"
        with ZipFile(bad, "w") as archive:
            archive.writestr("manifest.json", json.dumps(manifest))
            archive.writestr("database.dump", b"invalid data")
        with pytest.raises(ValueError, match="checksum"):
            with checked_archive(bad):
                pytest.fail("A damaged archive must be rejected")

        assert export_memories(dsn, exported) >= 1
        output = json.loads(exported.read_text())
        assert {entry["id"]: entry["content"] for entry in output["memories"]}[memory["id"]] == token
        assert "Шинэ хувилбар" not in exported.read_text()
        assert bundle.stat().st_mode & 0o077 == 0
        assert exported.stat().st_mode & 0o077 == 0

        destination = "memory_restored_" + token[:12]
        assert restore(bundle, admin, destination) == manifest["tables"]
        with psycopg.connect(make_conninfo(admin, dbname=destination)) as connection:
            assert connection.execute("SELECT content FROM memories WHERE id = %s", (memory["id"],)).fetchone() == (token,)
            assert connection.execute(
                "SELECT turn_id FROM memory_proposals WHERE id = %s", (proposal.json()["id"],)
            ).fetchone()[0].hex == turn["id"].replace("-", "")
            if has_vector:
                assert connection.execute(
                    "SELECT model_version FROM memory_embeddings WHERE memory_id = %s", (memory["id"],)
                ).fetchone() == ("test-model",)
        with pytest.raises(psycopg.errors.DuplicateDatabase):
            restore(bundle, admin, destination)
    finally:
        client.delete(f"/sessions/{session['id']}")
        client.delete(f"/memories/{memory['id']}")
