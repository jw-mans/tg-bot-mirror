"""Chat side of the service: commands that read and write the knowledge base.

Nothing is stored implicitly — a message becomes a note only through /save or
/append, exactly like a wiki edit.
"""

from __future__ import annotations

import html
import logging
import time
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware, Bot, F, Router
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import FSInputFile, Message, TelegramObject

from app.config import Settings
from app.sender import split_text
from app.storage import paths
from app.storage.kb import Attachment, Author, KnowledgeBase, Note, NotFound
from app.targets import TargetRegistry

log = logging.getLogger(__name__)

HELP = """<b>Knowledge base bot</b>

<code>/save &lt;path&gt; [text]</code> — write a note (replaces it)
<code>/append &lt;path&gt; [text]</code> — add to an existing note
<code>/get &lt;path&gt;</code> — read a note back, with its file
<code>/ls [path]</code> — list folders and notes
<code>/find &lt;query&gt;</code> — full-text search
<code>/history &lt;path&gt;</code> — revisions of a note
<code>/revert &lt;path&gt; &lt;revision&gt;</code> — restore an old revision
<code>/rm &lt;path&gt;</code> — delete a note
<code>/stats</code> — size of the base
<code>/whoami</code> — your ids and access

Paths look like <code>notes/deploy/checklist</code>.
Attach a photo or a file to /save (or reply to one) and it is stored next to the note.
"""


class AccessMiddleware(BaseMiddleware):
    """Allowlist guard. Unknown users are refused in DM, ignored in groups."""

    def __init__(self, registry: TargetRegistry) -> None:
        self._registry = registry

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        user = data.get("event_from_user")
        allowed = self._registry.allowed_user_ids
        if user and (not allowed or user.id in allowed):
            data["author"] = Author(
                id=user.id,
                name=self._registry.name_of(user.id) or user.username or user.full_name,
            )
            return await handler(event, data)

        log.info("rejected user %s", getattr(user, "id", None))
        if isinstance(event, Message) and event.chat.type == "private":
            await event.answer(
                "No access. Your id: <code>"
                + str(getattr(user, "id", "?"))
                + "</code> — ask an admin to add it to chats.yaml.",
                parse_mode=ParseMode.HTML,
            )
        return None


# ---- helpers -----------------------------------------------------------


def _esc(text: str) -> str:
    return html.escape(text, quote=False)


def _stamp(value: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(value))


def _split_path_and_text(command: CommandObject | None) -> tuple[str, str]:
    """First token of the arguments is the path, the rest is the body."""
    args = (command.args or "").strip() if command else ""
    if not args:
        return "", ""
    path, _, text = args.partition(" ")
    return path.strip(), text.strip()


def _media_of(message: Message) -> tuple[str, str, str | None] | None:
    """(file_id, filename, mime) of a photo or document, if there is one."""
    if message.photo:
        return message.photo[-1].file_id, f"photo_{message.message_id}.jpg", "image/jpeg"
    if message.document:
        doc = message.document
        return doc.file_id, doc.file_name or f"file_{message.message_id}", doc.mime_type
    return None


async def _collect_body(message: Message, inline_text: str) -> tuple[str, Message | None]:
    """Note text and the message carrying the attachment, if any.

    Sources, in order: the text typed after the command, the caption of the
    attached media, then the replied-to message.
    """
    reply = message.reply_to_message
    carrier = message if _media_of(message) else (reply if reply and _media_of(reply) else None)

    text = inline_text
    if not text and reply:
        text = (reply.text or reply.caption or "").strip()
    return text, carrier


async def _store_attachment(
    bot: Bot,
    kb: KnowledgeBase,
    settings: Settings,
    path: str,
    carrier: Message,
) -> Attachment | None:
    media = _media_of(carrier)
    if media is None:
        return None
    file_id, filename, mime = media

    size = carrier.document.file_size if carrier.document else (
        carrier.photo[-1].file_size if carrier.photo else None
    )
    if size and size > settings.max_attachment_bytes:
        raise ValueError(
            f"file is {size} bytes, limit is {settings.max_attachment_bytes}"
        )

    destination, rel_path = kb.attachment_target(path, filename)
    await bot.download(file_id, destination=destination)
    log.info("stored attachment %s for %s", rel_path, path)
    return Attachment(name=filename, mime=mime, file_id=file_id, rel_path=rel_path)


async def _write(
    message: Message,
    bot: Bot,
    kb: KnowledgeBase,
    settings: Settings,
    author: Author,
    command: CommandObject | None,
    mode: str,
) -> None:
    raw_path, inline_text = _split_path_and_text(command)
    if not raw_path:
        await message.answer(
            "Usage: <code>/" + mode_name(mode) + " path/to/note text</code>",
            parse_mode=ParseMode.HTML,
        )
        return
    try:
        path = paths.normalize(raw_path)
    except paths.BadPath as exc:
        await message.answer("Bad path: " + _esc(str(exc)), parse_mode=ParseMode.HTML)
        return

    text, carrier = await _collect_body(message, inline_text)
    attachment = None
    if carrier is not None:
        try:
            attachment = await _store_attachment(bot, kb, settings, path, carrier)
        except ValueError as exc:
            await message.answer("Rejected: " + _esc(str(exc)))
            return
    if not text and attachment is None:
        await message.answer("Nothing to save: add text, a file, or reply to a message.")
        return

    note = await kb.put(
        Note(
            path=path,
            text=text,
            author_id=author.id,
            author_name=author.name,
            source_chat_id=message.chat.id,
            source_message_id=message.message_id,
            attachment=attachment,
        ),
        mode=mode,
    )
    suffix = " + file " + _esc(attachment.name) if attachment else ""
    await message.answer(
        "Saved <code>" + _esc(note.path) + "</code> (revision " + str(note.revision) + ")" + suffix,
        parse_mode=ParseMode.HTML,
    )


def mode_name(mode: str) -> str:
    return "append" if mode == "append" else "save"


# ---- commands ----------------------------------------------------------


async def cmd_help(message: Message) -> None:
    await message.answer(HELP, parse_mode=ParseMode.HTML)


async def cmd_whoami(message: Message, author: Author, registry: TargetRegistry) -> None:
    lines = [
        "user_id: <code>" + str(message.from_user.id) + "</code>",
        "chat_id: <code>" + str(message.chat.id) + "</code>",
        "known as: " + _esc(author.name or "-"),
    ]
    if message.message_thread_id:
        lines.append("message_thread_id: <code>" + str(message.message_thread_id) + "</code>")
    lines.append("writers configured: " + str(len(registry.allowed_user_ids)))
    await message.answer("\n".join(lines), parse_mode=ParseMode.HTML)


async def cmd_save(
    message: Message,
    bot: Bot,
    kb: KnowledgeBase,
    settings: Settings,
    author: Author,
    command: CommandObject,
) -> None:
    await _write(message, bot, kb, settings, author, command, mode="replace")


async def cmd_append(
    message: Message,
    bot: Bot,
    kb: KnowledgeBase,
    settings: Settings,
    author: Author,
    command: CommandObject,
) -> None:
    await _write(message, bot, kb, settings, author, command, mode="append")


async def cmd_get(message: Message, kb: KnowledgeBase, settings: Settings, command: CommandObject) -> None:
    raw_path, _ = _split_path_and_text(command)
    if not raw_path:
        await message.answer("Usage: <code>/get path/to/note</code>", parse_mode=ParseMode.HTML)
        return
    try:
        note = await kb.get(raw_path)
    except paths.BadPath as exc:
        await message.answer("Bad path: " + _esc(str(exc)))
        return
    except NotFound:
        await message.answer("No note at <code>" + _esc(raw_path) + "</code>", parse_mode=ParseMode.HTML)
        return

    header = (
        "<b>" + _esc(note.path) + "</b>\n"
        "revision " + str(note.revision) + " · " + _esc(note.author_name or "-")
        + " · " + _stamp(note.updated_at)
    )
    body = note.text[: settings.kb_preview_chars]
    truncated = len(note.text) > settings.kb_preview_chars
    full = header + "\n\n" + _esc(body) + ("\n\n…truncated" if truncated else "")
    for chunk in split_text(full, settings.text_limit):
        await message.answer(chunk, parse_mode=ParseMode.HTML)

    if note.attachment:
        local = kb.root / (note.attachment.rel_path or "")
        # Resending by file_id is free; the local copy is the fallback.
        document = note.attachment.file_id or (
            FSInputFile(local) if local.exists() else None
        )
        if document is None:
            await message.answer("Attachment file is missing on disk.")
        else:
            await message.answer_document(document, caption=_esc(note.attachment.name))


async def cmd_ls(message: Message, kb: KnowledgeBase, command: CommandObject) -> None:
    prefix, _ = _split_path_and_text(command)
    try:
        listing = await kb.list(prefix or None)
    except paths.BadPath as exc:
        await message.answer("Bad path: " + _esc(str(exc)))
        return

    title = "<b>" + _esc(listing.prefix or "/") + "</b>"
    if not listing.folders and not listing.notes:
        await message.answer(title + "\n(empty)", parse_mode=ParseMode.HTML)
        return
    lines = [title]
    for folder in listing.folders:
        lines.append("📁 " + _esc(folder) + "/")
    for note in listing.notes:
        mark = "📎" if note.attachment else "📄"
        lines.append(
            mark + " <code>" + _esc(note.path) + "</code> · r" + str(note.revision)
            + " · " + _stamp(note.updated_at)
        )
    await message.answer("\n".join(lines), parse_mode=ParseMode.HTML)


async def cmd_find(message: Message, kb: KnowledgeBase, command: CommandObject) -> None:
    query = (command.args or "").strip()
    if not query:
        await message.answer("Usage: <code>/find words to look for</code>", parse_mode=ParseMode.HTML)
        return
    found = await kb.search(query)
    if not found:
        await message.answer("Nothing found for " + _esc(query))
        return
    lines = ["<b>" + str(len(found)) + " match(es)</b>"]
    for note in found:
        snippet = " ".join(note.text.split())[:120]
        lines.append("<code>" + _esc(note.path) + "</code>\n" + _esc(snippet))
    await message.answer("\n\n".join(lines), parse_mode=ParseMode.HTML)


async def cmd_history(message: Message, kb: KnowledgeBase, command: CommandObject) -> None:
    raw_path, _ = _split_path_and_text(command)
    if not raw_path:
        await message.answer("Usage: <code>/history path/to/note</code>", parse_mode=ParseMode.HTML)
        return
    try:
        rows = await kb.history(raw_path)
    except paths.BadPath as exc:
        await message.answer("Bad path: " + _esc(str(exc)))
        return
    if not rows:
        await message.answer("No earlier revisions of <code>" + _esc(raw_path) + "</code>", parse_mode=ParseMode.HTML)
        return
    lines = ["<b>" + _esc(raw_path) + "</b>"]
    for row in rows:
        lines.append(
            "r" + str(row["revision"]) + " · " + _esc(row["author_name"] or "-")
            + " · " + _stamp(row["created_at"]) + " · " + str(row["size"]) + " chars"
        )
    lines.append("\nRestore: <code>/revert " + _esc(raw_path) + " " + str(rows[0]["revision"]) + "</code>")
    await message.answer("\n".join(lines), parse_mode=ParseMode.HTML)


async def cmd_revert(
    message: Message, kb: KnowledgeBase, author: Author, command: CommandObject
) -> None:
    raw_path, rest = _split_path_and_text(command)
    if not raw_path or not rest.strip().isdigit():
        await message.answer("Usage: <code>/revert path/to/note 3</code>", parse_mode=ParseMode.HTML)
        return
    try:
        note = await kb.revert(raw_path, int(rest.strip()), author)
    except paths.BadPath as exc:
        await message.answer("Bad path: " + _esc(str(exc)))
        return
    except NotFound:
        await message.answer("No such revision.")
        return
    await message.answer(
        "Restored <code>" + _esc(note.path) + "</code> as revision " + str(note.revision),
        parse_mode=ParseMode.HTML,
    )


async def cmd_rm(message: Message, kb: KnowledgeBase, command: CommandObject) -> None:
    raw_path, _ = _split_path_and_text(command)
    if not raw_path:
        await message.answer("Usage: <code>/rm path/to/note</code>", parse_mode=ParseMode.HTML)
        return
    try:
        note = await kb.delete(raw_path)
    except paths.BadPath as exc:
        await message.answer("Bad path: " + _esc(str(exc)))
        return
    except NotFound:
        await message.answer("No note at <code>" + _esc(raw_path) + "</code>", parse_mode=ParseMode.HTML)
        return
    await message.answer(
        "Deleted <code>" + _esc(note.path) + "</code> with its "
        + str(note.revision) + " revision(s)",
        parse_mode=ParseMode.HTML,
    )


async def cmd_stats(message: Message, kb: KnowledgeBase) -> None:
    stats = await kb.stats()
    await message.answer(
        "notes: " + str(stats["notes"])
        + "\nrevisions: " + str(stats["revisions"])
        + "\nattachments: " + str(stats["attachments"])
        + "\nfull-text index: " + ("fts5" if stats["fts5"] else "LIKE fallback")
        + "\nroot: <code>" + _esc(str(kb.root)) + "</code>",
        parse_mode=ParseMode.HTML,
    )


async def fallback(message: Message) -> None:
    """Plain messages are not stored on purpose — tell the user how to store one."""
    await message.answer(
        "Not saved. Reply to this message with <code>/save path/to/note</code>,"
        " or send <code>/save path/to/note your text</code>.",
        parse_mode=ParseMode.HTML,
    )


def build_router(registry: TargetRegistry) -> Router:
    """A fresh Router per Dispatcher — routers cannot be attached twice."""
    router = Router(name="kb")
    guard = AccessMiddleware(registry)
    router.message.outer_middleware(guard)
    router.edited_message.outer_middleware(guard)

    router.message.register(cmd_help, CommandStart())
    router.message.register(cmd_help, Command("help"))
    router.message.register(cmd_whoami, Command("whoami"))
    router.message.register(cmd_save, Command("save"))
    router.message.register(cmd_append, Command("append"))
    router.message.register(cmd_get, Command("get"))
    router.message.register(cmd_ls, Command("ls"))
    router.message.register(cmd_find, Command("find"))
    router.message.register(cmd_history, Command("history"))
    router.message.register(cmd_revert, Command("revert"))
    router.message.register(cmd_rm, Command("rm"))
    router.message.register(cmd_stats, Command("stats"))
    # Anything else is answered with a hint, never stored.
    router.message.register(fallback, F.text | F.photo | F.document)
    return router


BOT_COMMANDS = [
    ("help", "what this bot can do"),
    ("save", "save a note: /save path text"),
    ("append", "add to a note: /append path text"),
    ("get", "read a note: /get path"),
    ("ls", "list the base: /ls [path]"),
    ("find", "search: /find words"),
    ("history", "revisions: /history path"),
    ("revert", "restore: /revert path revision"),
    ("rm", "delete: /rm path"),
    ("stats", "size of the base"),
    ("whoami", "your ids"),
]
