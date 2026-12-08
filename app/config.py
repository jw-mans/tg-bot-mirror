import json
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    tg_bot_token: str
    api_token: str

    chats_file: Path = Path("chats.yaml")
    workers: int = 2

    global_rate_per_sec: float = 25.0
    per_chat_per_minute: int = 18

    max_image_bytes: int = 10 * 1024 * 1024
    allow_paid_broadcast: bool = False
    job_ttl_seconds: int = 3600

    # --- inbound side -------------------------------------------------
    # polling needs nothing; webhook needs a public HTTPS base URL.
    tg_mode: Literal["polling", "webhook", "off"] = "polling"
    webhook_path: str = "/tg/webhook"
    webhook_base_url: str | None = None
    webhook_secret: str | None = None
    drop_pending_updates: bool = True

    # --- knowledge base ------------------------------------------------
    storage_root: Path = Path("storage")
    # Empty means "everyone listed under users: in chats.yaml".
    # NoDecode turns off the JSON pre-parse pydantic-settings applies to list
    # fields: without it ALLOWED_USER_IDS=123 decodes to the int 123 and fails
    # validation before the validator below ever runs.
    allowed_user_ids: Annotated[list[int], NoDecode] = []
    max_attachment_bytes: int = 20 * 1024 * 1024
    kb_preview_chars: int = 3500

    # Telegram hard limits, not configurable
    text_limit: int = 4096
    caption_limit: int = 1024

    @field_validator("allowed_user_ids", mode="before")
    @classmethod
    def split_ids(cls, value):
        """Accept every shape a human or a config file can produce.

        ALLOWED_USER_IDS=111 · =111,222 · ="111, 222" · =[111,222] · unset · empty,
        plus a real list when Settings(...) is built in code.
        """
        if value is None:
            return []
        if isinstance(value, int):
            return [value]
        if isinstance(value, str):
            text = value.strip()
            if not text:
                return []
            if text.startswith("["):
                return json.loads(text)
            return [int(part) for part in text.replace(" ", "").split(",") if part]
        return value

    @model_validator(mode="after")
    def check_webhook_mode(self) -> "Settings":
        if self.tg_mode != "webhook":
            return self
        if not self.webhook_base_url:
            raise ValueError("TG_MODE=webhook requires WEBHOOK_BASE_URL")
        if not self.webhook_secret or len(self.webhook_secret) < 16:
            raise ValueError(
                "TG_MODE=webhook requires WEBHOOK_SECRET of at least 16 characters:"
                " it is the only proof an update really came from Telegram"
            )
        return self

    @property
    def webhook_url(self) -> str:
        if not self.webhook_base_url:
            raise ValueError("WEBHOOK_BASE_URL is required when TG_MODE=webhook")
        return self.webhook_base_url.rstrip("/") + self.webhook_path


@lru_cache
def get_settings() -> Settings:
    return Settings()
