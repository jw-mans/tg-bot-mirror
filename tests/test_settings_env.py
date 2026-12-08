"""Settings loaded the way production loads them: real env vars and a real
.env file.

Building Settings(...) with keyword arguments in a test proves nothing about
the env path - pydantic-settings pre-parses list fields as JSON before any
validator runs, so ALLOWED_USER_IDS=123 used to arrive as the int 123 and blow
up with "Input should be a valid list". Everything here goes through the env.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.config import Settings

BASE_ENV = {
    "TG_BOT_TOKEN": "123456:AA-dummy-token",
    "API_TOKEN": "dummy-api-token-for-tests",
}


def build(monkeypatch, **env: str) -> Settings:
    """Load Settings from environment variables only, ignoring any local .env."""
    for key, value in {**BASE_ENV, **env}.items():
        monkeypatch.setenv(key, value)
    return Settings(_env_file=None)


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("8903013554", [8903013554]),          # one id: the shape that broke prod
        ("111,222", [111, 222]),
        ("111, 222 ,333", [111, 222, 333]),    # spaces around separators
        ("[111,222]", [111, 222]),             # JSON array still accepted
        ("", []),                              # present but empty
    ],
)
def test_allowed_user_ids_from_env(monkeypatch, raw, expected):
    assert build(monkeypatch, ALLOWED_USER_IDS=raw).allowed_user_ids == expected


def test_allowed_user_ids_unset(monkeypatch):
    monkeypatch.delenv("ALLOWED_USER_IDS", raising=False)
    assert build(monkeypatch).allowed_user_ids == []


def test_allowed_user_ids_as_python_list():
    """The in-code path must keep working too."""
    settings = Settings(_env_file=None, allowed_user_ids=[1, 2], **BASE_ENV)
    assert settings.allowed_user_ids == [1, 2]


def test_garbage_is_rejected_with_a_readable_error(monkeypatch):
    with pytest.raises((ValidationError, ValueError)):
        build(monkeypatch, ALLOWED_USER_IDS="alice,bob")


def test_full_env_file(tmp_path, monkeypatch):
    """The deployed file shape, loaded as a .env, with placeholder secrets."""
    for key in ("TG_BOT_TOKEN", "API_TOKEN", "ALLOWED_USER_IDS", "TG_MODE"):
        monkeypatch.delenv(key, raising=False)

    env_file = tmp_path / ".env"
    env_file.write_text(
        """APP_PORT=8081
DOMAIN=tg.example.sslip.io

TG_BOT_TOKEN=123456:AA-dummy-token

TG_MODE=webhook
WEBHOOK_PATH=/tg/webhook
WEBHOOK_BASE_URL=https://tg.example.sslip.io
WEBHOOK_SECRET=dummy-webhook-secret-32-chars-ok
DROP_PENDING_UPDATES=true

API_TOKEN=dummy-api-token-for-tests

CHATS_FILE=chats.yaml
ALLOWED_USER_IDS=8903013554

WORKERS=2
GLOBAL_RATE_PER_SEC=25
PER_CHAT_PER_MINUTE=18
MAX_IMAGE_BYTES=10485760
ALLOW_PAID_BROADCAST=false
JOB_TTL_SECONDS=3600

STORAGE_ROOT=storage
MAX_ATTACHMENT_BYTES=20971520
KB_PREVIEW_CHARS=3500
""",
        encoding="utf-8",
    )

    settings = Settings(_env_file=str(env_file))
    assert settings.allowed_user_ids == [8903013554]
    assert settings.tg_mode == "webhook"
    assert settings.webhook_url == "https://tg.example.sslip.io/tg/webhook"
    assert settings.workers == 2
    assert settings.allow_paid_broadcast is False
    assert settings.drop_pending_updates is True
    assert settings.max_image_bytes == 10_485_760


def test_webhook_mode_still_demands_its_fields(monkeypatch):
    with pytest.raises(ValidationError):
        build(monkeypatch, TG_MODE="webhook")
