"""Webhook endpoint: the secret header is the only thing proving an update
really came from Telegram, so these checks are security-relevant."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app import webhook
from app.config import Settings

SECRET = "0123456789abcdef-secret"


class SpyRuntime:
    def __init__(self) -> None:
        self.fed: list[dict] = []

    async def feed_raw(self, payload: dict) -> None:
        self.fed.append(payload)


@pytest.fixture
def hooked():
    settings = Settings(
        tg_bot_token="1:X",
        api_token="t",
        tg_mode="webhook",
        webhook_base_url="https://relay.example.com",
        webhook_secret=SECRET,
    )
    app = FastAPI()
    app.state.settings = settings
    app.state.runtime = SpyRuntime()
    webhook.register(app, settings)
    return TestClient(app), app


def test_update_with_the_right_secret_is_fed(hooked):
    client, app = hooked
    payload = {"update_id": 1, "message": {"message_id": 1}}
    r = client.post(
        "/tg/webhook", json=payload, headers={"X-Telegram-Bot-Api-Secret-Token": SECRET}
    )
    assert r.status_code == 200
    assert app.state.runtime.fed == [payload]


def test_missing_or_wrong_secret_is_rejected(hooked):
    client, app = hooked
    assert client.post("/tg/webhook", json={"update_id": 1}).status_code == 403
    bad = client.post(
        "/tg/webhook",
        json={"update_id": 1},
        headers={"X-Telegram-Bot-Api-Secret-Token": "wrong"},
    )
    assert bad.status_code == 403
    assert app.state.runtime.fed == []


def test_broken_update_is_acked_not_retried(hooked):
    """A 5xx would make Telegram resend the same update for hours."""
    client, app = hooked

    class Boom:
        async def feed_raw(self, payload):
            raise RuntimeError("handler exploded")

    app.state.runtime = Boom()
    r = client.post(
        "/tg/webhook", json={"update_id": 1}, headers={"X-Telegram-Bot-Api-Secret-Token": SECRET}
    )
    assert r.status_code == 200


def test_webhook_mode_demands_url_and_strong_secret():
    with pytest.raises(ValidationError):
        Settings(tg_bot_token="1:X", api_token="t", tg_mode="webhook")
    with pytest.raises(ValidationError):
        Settings(
            tg_bot_token="1:X",
            api_token="t",
            tg_mode="webhook",
            webhook_base_url="https://relay.example.com",
            webhook_secret="short",
        )
    ok = Settings(
        tg_bot_token="1:X",
        api_token="t",
        tg_mode="webhook",
        webhook_base_url="https://relay.example.com/",
        webhook_secret=SECRET,
    )
    assert ok.webhook_url == "https://relay.example.com/tg/webhook"
