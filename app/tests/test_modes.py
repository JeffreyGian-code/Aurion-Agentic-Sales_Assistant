"""Mode startup configuration and unlimited API accounting."""

import runpy

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app import config
from app.api import chat_usage
from app.api.dependencies import get_agent
from app.api.main import app
from app.api.rate_limit import limiter
from app.tests.test_chat_stream import StreamAgent, frames
from app.tests.test_api import FakeAgent


@pytest.mark.parametrize("mode", [None, "dev", "prod", "invalid", "DEV", ""])
def test_mode_configuration(monkeypatch, mode):
    monkeypatch.setattr("dotenv.load_dotenv", lambda: None)
    if mode is None:
        monkeypatch.delenv("AURION_MODE", raising=False)
    else:
        monkeypatch.setenv("AURION_MODE", mode)
    if mode not in {None, "dev", "prod"}:
        with pytest.raises(ValueError, match="AURION_MODE"):
            runpy.run_path(config.__file__)
    else:
        settings = runpy.run_path(config.__file__)
        assert settings["AURION_MODE"] == (mode or "prod")
        assert settings["IS_DEV"] == (mode == "dev")


@pytest.mark.parametrize("dev,enabled", [(True, "true"), (True, "false"), (False, "true"), (False, "false")])
def test_http_limiter_configuration(monkeypatch, dev, enabled):
    from app.api import rate_limit

    monkeypatch.setattr(config, "IS_DEV", dev)
    monkeypatch.setenv("RATE_LIMIT_ENABLED", enabled)
    monkeypatch.setenv("RATE_LIMIT_STORAGE_URI", "memory://")
    monkeypatch.setenv("RATE_LIMIT_CHAT", "2/minute")
    settings = runpy.run_path(rate_limit.__file__)
    assert settings["limiter"].enabled == (not dev and enabled == "true")
    assert settings["CHAT_LIMIT"] == "2/minute"


def test_dev_requests_bypass_both_limits_and_keep_ownership_and_deduplication(monkeypatch):
    from app.api import rate_limit

    monkeypatch.setattr(config, "IS_DEV", True)
    monkeypatch.setenv("RATE_LIMIT_CHAT", "1/day")
    settings = runpy.run_path(rate_limit.__file__)
    monkeypatch.setattr(limiter, "enabled", settings["limiter"].enabled)
    class BothAgent(FakeAgent, StreamAgent):
        pass

    agent = BothAgent()
    app.dependency_overrides[get_agent] = lambda: agent
    limiter.reset()
    try:
        with TestClient(app) as client, TestClient(app) as stranger:
            session = None
            for i in range(24):
                body = {"message": "Hi", "session_id": session, "request_id": str(i)}
                if i % 2:
                    event, response = frames(client.post("/api/chat/stream", json=body))[-1]
                    assert event == "completed"
                else:
                    result = client.post("/api/chat", json=body)
                    assert result.status_code == 200
                    response = result.json()
                session = response["session_id"]
            usage = client.get(f"/api/chat/usage/{session}").json()
            assert usage["calls"] == 24 and usage["limit"] is None
            assert usage["resets_at"] is not None
            assert stranger.get(f"/api/chat/usage/{session}").status_code == 404
            assert stranger.post("/api/chat", json={"message": "Hi", "session_id": session}).status_code == 404
            assert frames(client.post("/api/chat/stream", json=body))[-1][0] == "completed"
            assert client.get(f"/api/chat/usage/{session}").json()["calls"] == 24
    finally:
        app.dependency_overrides.clear()
        limiter.reset()


def test_dev_accounting_window_and_return_to_prod(monkeypatch):
    monkeypatch.setattr(config, "IS_DEV", True)
    now = 1000
    monkeypatch.setattr(chat_usage.time, "time", lambda: now)
    for _ in range(9):
        chat_usage.session_usage("session", consume=True)
    assert chat_usage.session_usage("session")["calls"] == 9
    monkeypatch.setattr(config, "IS_DEV", False)
    assert chat_usage.session_usage("session")["limit"] == 7
    with pytest.raises(HTTPException) as error:
        chat_usage.session_usage("session", consume=True)
    assert error.value.headers["X-Error-Code"] == "session-limit"
    now += chat_usage.WINDOW_SECONDS
    monkeypatch.setattr(config, "IS_DEV", True)
    assert chat_usage.session_usage("session", consume=True)["calls"] == 1
