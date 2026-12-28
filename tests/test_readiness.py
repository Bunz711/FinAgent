from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

from web import server


def test_readiness_without_disclosing_database_errors(monkeypatch):
    from src.storage import postgres
    monkeypatch.setenv("FINAGENT_DATABASE_URL", "postgresql://invalid/db")
    monkeypatch.setenv("FINAGENT_AUTH_MODE", "accounts")

    def unavailable():
        raise OperationalError("secret detail", {}, Exception())

    monkeypatch.setattr(postgres, "get_engine", unavailable)
    with TestClient(server.app) as client:
        response = client.get("/readyz")
        assert response.status_code == 503 and not response.content
        assert client.get("/api/health").status_code == 401
