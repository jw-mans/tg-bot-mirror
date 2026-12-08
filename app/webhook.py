"""Telegram webhook endpoint.

Not guarded by the service bearer token — Telegram cannot send it. Instead the
request must carry the secret registered with setWebhook, which is what proves
the call came from the webhook we created.
"""

from __future__ import annotations

import logging
import secrets

from fastapi import FastAPI, Header, HTTPException, Request, Response, status

from app.config import Settings

log = logging.getLogger(__name__)


async def telegram_webhook(
    request: Request,
    x_telegram_bot_api_secret_token: str | None = Header(default=None),
) -> Response:
    settings: Settings = request.app.state.settings
    expected = settings.webhook_secret
    if not expected:
        # Should be unreachable: config validation requires the secret.
        log.error("webhook called while WEBHOOK_SECRET is unset")
        raise HTTPException(status_code=503, detail="webhook secret is not configured")
    if not secrets.compare_digest(x_telegram_bot_api_secret_token or "", expected):
        log.warning("webhook call with a bad secret token")
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="bad secret")

    runtime = getattr(request.app.state, "runtime", None)
    if runtime is None:
        raise HTTPException(status_code=503, detail="bot runtime is not ready")

    payload = await request.json()
    try:
        await runtime.feed_raw(payload)
    except Exception:
        # A 5xx makes Telegram retry the same update for hours; log and ack instead.
        log.exception("failed to process update %s", payload.get("update_id"))
    return Response(status_code=status.HTTP_200_OK)


def register(app: FastAPI, settings: Settings) -> None:
    app.add_api_route(
        settings.webhook_path,
        telegram_webhook,
        methods=["POST"],
        include_in_schema=False,
        name="telegram_webhook",
    )
