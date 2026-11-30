import os
import pytest
from fastapi.testclient import TestClient

@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTO_AI_OWNER_TOKEN", "test-token-that-is-long-enough-for-tests-123")
    monkeypatch.setenv("AUTO_AI_DB_PATH", str(tmp_path / "test.sqlite3"))
    monkeypatch.setenv("AUTO_AI_TENANT_ID", "tenant-test")
    monkeypatch.setenv("AUTO_AI_MFA_ENCRYPTION_KEY", "test-only-encryption-key-32-characters-minimum")
    from app import main
    main.settings = main.get_settings()
    with TestClient(main.app) as c:
        yield c

@pytest.fixture
def headers():
    return {"X-Owner-Token": "test-token-that-is-long-enough-for-tests-123"}
