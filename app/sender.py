import asyncio
import logging
from dataclasses import dataclass, field

from aiogram import Bot
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramNetworkError,
    TelegramRetryAfter,
)
from aiogram.types import BufferedInputFile, Message, URLInputFile

from app.config import Settings
from app.limiter import RateLimiter
from app.schemas import ChatRef, ChatResult

log = logging.getLogger(__name__)

MAX_ATTEMPTS = 3


@dataclass
class Outbound:
    """One normalized message, already resolved to a chat list."""

    chats: list[ChatRef]
    text: str | None = None
    parse_mode: str | None = None
    image_url: str | None = None
    image_bytes: bytes | None = None
    image_filename: str = "image.jpg"
    as_document: bool = False
    disable_notification: bool = False
    protect_content: bool = False

    # Filled after the first successful upload and reused for the rest of the
    # chats: Telegram imposes no size limits on resending by file_id.
    file_id: str | None = field(default=None, init=False)

    @property
    def has_image(self) -> bool:
        return bool(self.image_url or self.image_bytes)


def split_text(text: str, limit: int) -> list[str]:
    """Split into Telegram-sized chunks, preferring newline boundaries."""
    if len(text) <= limit:
        return [text]
    chunks: list[str] = []
    rest = text
    while len(rest) > limit:
        cut = rest.rfind("\n", 0, limit)
        if cut <= 0:
            cut = rest.rfind(" ", 0, limit)
        if cut <= 0:
            cut = limit
        chunks.append(rest[:cut])
        rest = rest[cut:].lstrip("\n")
    if rest:
        chunks.append(rest)
    return chunks


class Sender:
    def __init__(self, bot: Bot, limiter: RateLimiter, settings: Settings) -> None:
        self._bot = bot
        self._limiter = limiter
        self._settings = settings

    async def send_to_chat(self, out: Outbound, chat: ChatRef) -> ChatResult:
        try:
            ids = await self._send(out, chat)
            return ChatResult(
                chat_id=chat.chat_id,
                message_thread_id=chat.message_thread_id,
                ok=True,
                message_ids=ids,
            )
        except Exception as exc:  # one bad chat must not kill the fan-out
            log.warning("send to %s failed: %s", chat.key(), exc)
            return ChatResult(
                chat_id=chat.chat_id,
                message_thread_id=chat.message_thread_id,
                ok=False,
                error=f"{type(exc).__name__}: {exc}",
            )

    async def _send(self, out: Outbound, chat: ChatRef) -> list[int]:
        ids: list[int] = []
        caption_limit = self._settings.caption_limit

        if out.has_image:
            # Text short enough rides along as the caption; otherwise the image
            # goes first and the full text follows as its own message.
            caption = out.text if out.text and len(out.text) <= caption_limit else None
            msg = await self._attempt(self._send_image, out, chat, caption)
            ids.append(msg.message_id)
            if out.file_id is None:
                out.file_id = _extract_file_id(msg)
            if caption is not None:
                return ids

        if out.text:
            for chunk in split_text(out.text, self._settings.text_limit):
                msg = await self._attempt(self._send_text, out, chat, chunk)
                ids.append(msg.message_id)
        return ids

    async def _send_image(
        self, out: Outbound, chat: ChatRef, caption: str | None
    ) -> Message:
        media = out.file_id
        if media is None:
            if out.image_bytes is not None:
                media = BufferedInputFile(out.image_bytes, filename=out.image_filename)
            else:
                media = URLInputFile(out.image_url, filename=out.image_filename)

        kwargs = self._common_kwargs(out, chat)
        kwargs.update(caption=caption, parse_mode=out.parse_mode if caption else None)
        if out.as_document:
            return await self._bot.send_document(document=media, **kwargs)
        return await self._bot.send_photo(photo=media, **kwargs)

    async def _send_text(self, out: Outbound, chat: ChatRef, chunk: str) -> Message:
        return await self._bot.send_message(
            text=chunk, parse_mode=out.parse_mode, **self._common_kwargs(out, chat)
        )

    def _common_kwargs(self, out: Outbound, chat: ChatRef) -> dict:
        kwargs: dict = {
            "chat_id": chat.chat_id,
            "disable_notification": out.disable_notification,
            "protect_content": out.protect_content,
        }
        if chat.message_thread_id is not None:
            kwargs["message_thread_id"] = chat.message_thread_id
        if self._settings.allow_paid_broadcast:
            kwargs["allow_paid_broadcast"] = True
        return kwargs

    async def _attempt(self, fn, out: Outbound, chat: ChatRef, arg) -> Message:
        """Rate-limit, call, and retry on 429 / transient network errors."""
        last: Exception | None = None
        for attempt in range(1, MAX_ATTEMPTS + 1):
            await self._limiter.acquire(chat.key())
            try:
                return await fn(out, chat, arg)
            except TelegramRetryAfter as exc:
                # Flood limit hit: Telegram tells us exactly how long to wait.
                self._limiter.penalize(chat.key(), exc.retry_after)
                log.info("429 on %s, sleeping %ss", chat.key(), exc.retry_after)
                await asyncio.sleep(exc.retry_after)
                last = exc
            except TelegramNetworkError as exc:
                await asyncio.sleep(2**attempt)
                last = exc
            except (TelegramForbiddenError, TelegramBadRequest):
                # Bot kicked / chat not found / bad markup — retrying won't help.
                raise
        raise last  # type: ignore[misc]


def _extract_file_id(msg: Message) -> str | None:
    if msg.photo:
        return msg.photo[-1].file_id  # largest size
    if msg.document:
        return msg.document.file_id
    return None
