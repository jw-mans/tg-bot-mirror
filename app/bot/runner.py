"""Wiring for the inbound half: Dispatcher plus either polling or a webhook."""

from __future__ import annotations

import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.types import BotCommand, Update

from app.bot.handlers import BOT_COMMANDS, build_router
from app.config import Settings
from app.storage.kb import KnowledgeBase
from app.targets import TargetRegistry

log = logging.getLogger(__name__)

# Only message updates are needed; asking for less keeps the webhook quiet.
ALLOWED_UPDATES = ["message", "edited_message"]


class BotRuntime:
    def __init__(
        self,
        bot: Bot,
        kb: KnowledgeBase,
        registry: TargetRegistry,
        settings: Settings,
    ) -> None:
        self._bot = bot
        self._settings = settings
        # Dispatcher kwargs become workflow data, injected into handlers by name.
        self._dp = Dispatcher(kb=kb, registry=registry, settings=settings)
        self._dp.include_router(build_router(registry))
        self._polling: asyncio.Task | None = None

    @property
    def dispatcher(self) -> Dispatcher:
        return self._dp

    async def start(self) -> None:
        mode = self._settings.tg_mode
        if mode == "off":
            log.info("inbound disabled (TG_MODE=off)")
            return
        await self._publish_commands()
        if mode == "polling":
            # A webhook and getUpdates are mutually exclusive.
            await self._bot.delete_webhook(
                drop_pending_updates=self._settings.drop_pending_updates
            )
            self._polling = asyncio.create_task(
                self._dp.start_polling(
                    self._bot,
                    allowed_updates=ALLOWED_UPDATES,
                    handle_signals=False,
                ),
                name="tg-polling",
            )
            log.info("polling started")
            return

        url = self._settings.webhook_url
        await self._bot.set_webhook(
            url=url,
            secret_token=self._settings.webhook_secret,
            allowed_updates=ALLOWED_UPDATES,
            drop_pending_updates=self._settings.drop_pending_updates,
        )
        log.info("webhook set to %s", url)

    async def _publish_commands(self) -> None:
        """Fill the in-app command menu so users see what exists."""
        try:
            await self._bot.set_my_commands(
                [BotCommand(command=name, description=text) for name, text in BOT_COMMANDS]
            )
        except Exception as exc:  # cosmetic only, never fatal
            log.warning("could not publish the command list: %s", exc)

    async def stop(self) -> None:
        if self._polling is not None:
            await self._dp.stop_polling()
            self._polling.cancel()
            await asyncio.gather(self._polling, return_exceptions=True)
            self._polling = None
            log.info("polling stopped")
        elif self._settings.tg_mode == "webhook":
            # Leave Telegram with no dangling endpoint pointing at a dead process.
            await self._bot.delete_webhook()
            log.info("webhook removed")

    async def feed_raw(self, payload: dict) -> None:
        """Hand a raw webhook body to the dispatcher."""
        update = Update.model_validate(payload, context={"bot": self._bot})
        await self._dp.feed_update(self._bot, update)
