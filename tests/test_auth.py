import pytest
from fastapi import FastAPI, WebSocket
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from backend.api.auth import PasswordMiddleware
from backend.config import settings


def make_client():
    app = FastAPI()
    app.add_middleware(PasswordMiddleware)

    @app.get("/api/health")
    def health():
        return {}

    @app.get("/api/x")
    def x():
        return {}

    @app.websocket("/ws")
    async def ws(socket: WebSocket):
        await socket.accept()
        await socket.close()

    return TestClient(app)


@pytest.fixture
def hosted(monkeypatch):
    monkeypatch.setenv("RAILWAY_ENVIRONMENT", "production")
    monkeypatch.setattr(settings, "DASHBOARD_PASSWORD", None)
    monkeypatch.setattr(settings, "KALSHI_API_KEY_ID", "key-id")


def test_hosted_requires_key_id(hosted):
    client = make_client()
    assert client.get("/api/x").status_code == 401
    assert client.get("/api/x", auth=("", "wrong")).status_code == 401
    assert client.get("/api/x", auth=("", "key-id")).status_code == 200
    assert client.get("/api/health").status_code == 200
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws"):
            pass


def test_hosted_without_any_password_is_closed(hosted, monkeypatch):
    monkeypatch.setattr(settings, "KALSHI_API_KEY_ID", None)
    assert make_client().get("/api/x", auth=("", "")).status_code == 401


def test_local_run_stays_open(hosted, monkeypatch):
    monkeypatch.delenv("RAILWAY_ENVIRONMENT")
    assert make_client().get("/api/x").status_code == 200
