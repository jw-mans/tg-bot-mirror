"""Chat side: commands are fed to the real Dispatcher with a stubbed Bot."""

from __future__ import annotations

import time

import pytest
import pytest_asyncio

from app.bot.runner import BotRuntime
from app.config import get_settings
from app.storage.kb import KnowledgeBase, NotFound
from app.targets import TargetRegistry
from tests.fakes import FakeBot

ALICE = 111
OUTSIDER = 999

_update_id = iter(range(1, 10_000))


def update(text: str | None = None, *, user_id: int = ALICE, photo: bool = False,
           caption: str | None = None, reply_text: str | None = None) -> dict:
    """A minimal private-chat message update."""
    message: dict = {
        "message_id": next(_update_id),
        "date": int(time.time()),
        "chat": {"id": user_id, "type": "private"},
        "from": {"id": user_id, "is_bot": False, "first_name": "User"},
    }
    if text is not None:
        message["text"] = text
    if caption is not None:
        message["caption"] = caption
    if photo:
        message["photo"] = [
            {"file_id": "PHOTO-FID", "file_unique_id": "u", "width": 10,
             "height": 10, "file_size": 1024}
        ]
    if reply_text is not None:
        message["reply_to_message"] = {
            "message_id": next(_update_id),
            "date": int(time.time()),
            "chat": {"id": user_id, "type": "private"},
            "from": {"id": user_id, "is_bot": False, "first_name": "User"},
            "text": reply_text,
        }
    return {"update_id": next(_update_id), "message": message}


@pytest_asyncio.fixture
async def chat():
    settings = get_settings()
    kb = KnowledgeBase(settings.storage_root)
    await kb.open()
    registry = TargetRegistry(settings.chats_file, settings.allowed_user_ids)
    bot = FakeBot()
    runtime = BotRuntime(bot, kb, registry, settings)

    class Harness:
        def __init__(self) -> None:
            self.bot = bot
            self.kb = kb
            self.runtime = runtime

        async def send(self, *args, **kwargs) -> str:
            await runtime.feed_raw(update(*args, **kwargs))
            return bot.last_text()

    yield Harness()
    await kb.close()


@pytest.mark.asyncio
async def test_outsider_is_refused_and_writes_nothing(chat):
    reply = await chat.send("/save notes/x hacked", user_id=OUTSIDER)
    assert "No access" in reply
    with pytest.raises(NotFound):
        await chat.kb.get("notes/x")


@pytest.mark.asyncio
async def test_save_then_get_roundtrip(chat):
    reply = await chat.send("/save notes/deploy/checklist restart the worker")
    assert "notes/deploy/checklist" in reply and "revision 1" in reply

    note = await chat.kb.get("notes/deploy/checklist")
    assert note.text == "restart the worker"
    assert note.author_name == "alice"  # resolved from chats.test.yaml
    assert note.source_chat_id == ALICE

    shown = await chat.send("/get notes/deploy/checklist")
    assert "restart the worker" in shown


@pytest.mark.asyncio
async def test_append_keeps_old_text_as_revision(chat):
    await chat.send("/save notes/log first")
    await chat.send("/append notes/log second")

    note = await chat.kb.get("notes/log")
    assert note.text == "first\n\nsecond"
    assert note.revision == 2

    history = await chat.kb.history("notes/log")
    assert [row["revision"] for row in history] == [1]

    reply = await chat.send("/revert notes/log 1")
    assert "revision 3" in reply
    assert (await chat.kb.get("notes/log")).text == "first"


@pytest.mark.asyncio
async def test_save_from_reply_without_retyping_the_text(chat):
    reply = await chat.send("/save notes/quote", reply_text="words worth keeping")
    assert "notes/quote" in reply
    assert (await chat.kb.get("notes/quote")).text == "words worth keeping"


@pytest.mark.asyncio
async def test_photo_caption_command_stores_the_file(chat):
    reply = await chat.send(None, photo=True, caption="/save notes/pic the chart")
    assert "+ file" in reply
    assert chat.bot.downloads == ["PHOTO-FID"]

    note = await chat.kb.get("notes/pic")
    assert note.text == "the chart"
    assert note.attachment is not None
    assert (chat.kb.root / note.attachment.rel_path).exists()

    # /get resends the stored file by file_id instead of re-uploading it
    await chat.send("/get notes/pic")
    documents = [kw for name, kw in chat.bot.calls if name == "send_document"]
    assert documents and documents[-1]["document"] == "PHOTO-FID"


@pytest.mark.asyncio
async def test_ls_and_find(chat):
    await chat.send("/save notes/deploy/checklist restart the worker")
    await chat.send("/save notes/links https://example.com")

    root = await chat.send("/ls")
    assert "notes/" in root

    inside = await chat.send("/ls notes")
    assert "deploy/" in inside and "notes/links" in inside

    found = await chat.send("/find restart the worker")
    assert "notes/deploy/checklist" in found

    missing = await chat.send("/find nothing matches this")
    assert "Nothing found" in missing


@pytest.mark.asyncio
async def test_rm_deletes_note_and_file(chat):
    await chat.send(None, photo=True, caption="/save notes/pic x")
    note = await chat.kb.get("notes/pic")
    local = chat.kb.root / note.attachment.rel_path

    reply = await chat.send("/rm notes/pic")
    assert "Deleted" in reply
    assert not local.exists()
    with pytest.raises(NotFound):
        await chat.kb.get("notes/pic")


@pytest.mark.asyncio
async def test_path_traversal_is_rejected(chat):
    reply = await chat.send("/save ../../etc/passwd pwned")
    assert "Bad path" in reply
    assert not (chat.kb.root.parent / "etc").exists()


@pytest.mark.asyncio
async def test_plain_message_is_not_stored(chat):
    reply = await chat.send("just chatting")
    assert "Not saved" in reply
    assert (await chat.kb.stats())["notes"] == 0


@pytest.mark.asyncio
async def test_whoami_reports_ids(chat):
    reply = await chat.send("/whoami")
    assert str(ALICE) in reply and "alice" in reply
