import os

import pytest
from fastapi.testclient import TestClient

from app.database import initialize
from app.main import app


@pytest.fixture
def client(monkeypatch):
    url = os.environ.get("MEMORY_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set MEMORY_TEST_DATABASE_URL to a dedicated PostgreSQL test database")
    monkeypatch.setenv("MEMORY_DATABASE_URL", url)
    initialize()
    with TestClient(app) as client:
        yield client
