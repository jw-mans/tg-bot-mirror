"""A stand-in for aiogram's Bot: records calls, never touches the network.

Two call paths have to work, because the code uses both:

* ``bot.send_photo(...)`` — what the outbound Sender calls directly
* ``await message.answer(...)`` — aiogram shortcuts, which end up in
  ``Bot.__call__`` with a method object
"""

from __future__ import annotations

import time
from pathlib import Path

from aiogram.types import Chat, Message, PhotoSize, User

PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08"
    b"\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01\x00\x00"
    b"\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)


class FakeBot:
    id = 424242

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.downloads: list[str] = []
        self._next_id = 100

    # ---- aiogram shortcut path ----------------------------------------

    async def __call__(self, method, request_timeout: float | None = None):
        name = type(method).__name__
        data = {
            key: value
            for key, value in method.model_dump(warnings=False).items()
            if value is not None
        }
        handlers = {
            "SendMessage": self.send_message,
            "SendPhoto": self.send_photo,
            "SendDocument": self.send_document,
        }
        if name not in handlers:
            raise AssertionError("unexpected API call: " + name)
        return await handlers[name](**data)

    # ---- direct calls --------------------------------------------------

    async def get_me(self) -> User:
        return User(id=self.id, is_bot=True, first_name="Test", username="test_bot")

    async def send_message(self, **kwargs) -> Message:
        self.calls.append(("send_message", kwargs))
        return self._message(kwargs["chat_id"])

    async def send_photo(self, **kwargs) -> Message:
        self.calls.append(("send_photo", kwargs))
        return self._message(kwargs["chat_id"], photo=True)

    async def send_document(self, **kwargs) -> Message:
        self.calls.append(("send_document", kwargs))
        return self._message(kwargs["chat_id"], photo=True)

    async def download(self, file_id, destination: Path, **kwargs) -> None:
        self.downloads.append(str(file_id))
        Path(destination).parent.mkdir(parents=True, exist_ok=True)
        Path(destination).write_bytes(PNG)

    async def set_my_commands(self, *args, **kwargs) -> bool:
        self.calls.append(("set_my_commands", {}))
        return True

    async def delete_webhook(self, **kwargs) -> bool:
        self.calls.append(("delete_webhook", kwargs))
        return True

    async def set_webhook(self, **kwargs) -> bool:
        self.calls.append(("set_webhook", kwargs))
        return True

    class _Session:
        async def close(self) -> None:
            return None

    session = _Session()

    # ---- helpers -------------------------------------------------------

    def _message(self, chat_id, photo: bool = False) -> Message:
        self._next_id += 1
        payload: dict = {
            "message_id": self._next_id,
            "date": int(time.time()),
            "chat": Chat(
                id=-1 if isinstance(chat_id, str) else chat_id, type="channel"
            ).model_dump(),
        }
        if photo:
            payload["photo"] = [
                PhotoSize(
                    file_id="FILEID-REUSED", file_unique_id="u", width=1, height=1
                ).model_dump()
            ]
        else:
            payload["text"] = "x"
        return Message.model_validate(payload)

    # ---- assertions ----------------------------------------------------

    def texts(self) -> list[str]:
        return [
            kwargs.get("text", "")
            for name, kwargs in self.calls
            if name == "send_message"
        ]

    def last_text(self) -> str:
        texts = self.texts()
        assert texts, "bot sent no text message"
        return texts[-1]
