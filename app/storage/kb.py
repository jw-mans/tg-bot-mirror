"""File-backed knowledge base with a SQLite index.

Layout under the storage root::

    storage/kb/notes/deploy/checklist.md   human-readable copy of the note
    storage/files/notes/deploy/plan.pdf    attachment of that note
    storage/index.db                       metadata, revisions, full-text index

SQLite is the source of truth for metadata and search; the ``.md`` files are
rendered copies so the KB stays readable (and git-diffable) without the service.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path

from app.storage import paths

log = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS notes (
    path                TEXT PRIMARY KEY,
    text                TEXT NOT NULL DEFAULT '',
    author_id           INTEGER,
    author_name         TEXT,
    source_chat_id      INTEGER,
    source_message_id   INTEGER,
    attachment_path     TEXT,
    attachment_name     TEXT,
    attachment_mime     TEXT,
    attachment_file_id  TEXT,
    created_at          REAL NOT NULL,
    updated_at          REAL NOT NULL,
    revision            INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS revisions (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    path        TEXT NOT NULL,
    revision    INTEGER NOT NULL,
    text        TEXT NOT NULL,
    author_id   INTEGER,
    author_name TEXT,
    created_at  REAL NOT NULL,
    UNIQUE (path, revision)
);
CREATE INDEX IF NOT EXISTS idx_notes_updated ON notes (updated_at DESC);
"""


class NotFound(KeyError):
    pass


@dataclass
class Author:
    id: int | None = None
    name: str | None = None


@dataclass
class Attachment:
    name: str
    mime: str | None = None
    file_id: str | None = None
    rel_path: str | None = None


@dataclass
class Note:
    path: str
    text: str = ""
    author_id: int | None = None
    author_name: str | None = None
    source_chat_id: int | None = None
    source_message_id: int | None = None
    attachment: Attachment | None = None
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    revision: int = 1

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> "Note":
        attachment = None
        if row["attachment_name"]:
            attachment = Attachment(
                name=row["attachment_name"],
                mime=row["attachment_mime"],
                file_id=row["attachment_file_id"],
                rel_path=row["attachment_path"],
            )
        return cls(
            path=row["path"],
            text=row["text"],
            author_id=row["author_id"],
            author_name=row["author_name"],
            source_chat_id=row["source_chat_id"],
            source_message_id=row["source_message_id"],
            attachment=attachment,
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            revision=row["revision"],
        )


@dataclass
class Listing:
    prefix: str
    folders: list[str]
    notes: list[Note]


class KnowledgeBase:
    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self._db: sqlite3.Connection | None = None
        self._lock = asyncio.Lock()
        self._fts = False

    # ---- lifecycle -----------------------------------------------------

    async def open(self) -> None:
        await asyncio.to_thread(self._open_sync)

    def _open_sync(self) -> None:
        (self.root / "kb").mkdir(parents=True, exist_ok=True)
        (self.root / "files").mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(
            self.root / "index.db", check_same_thread=False, isolation_level=None
        )
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript(SCHEMA)
        try:
            db.executescript(
                "CREATE VIRTUAL TABLE IF NOT EXISTS notes_fts"
                " USING fts5(path, text, tokenize='unicode61');"
            )
            self._fts = True
        except sqlite3.OperationalError as exc:
            # Some SQLite builds ship without FTS5; fall back to LIKE search.
            log.warning("FTS5 unavailable (%s), search falls back to LIKE", exc)
            self._fts = False
        self._db = db
        log.info("knowledge base at %s (fts5=%s)", self.root, self._fts)

    async def close(self) -> None:
        if self._db is not None:
            await asyncio.to_thread(self._db.close)
            self._db = None

    @property
    def db(self) -> sqlite3.Connection:
        if self._db is None:
            raise RuntimeError("knowledge base is not open")
        return self._db

    # ---- writes --------------------------------------------------------

    async def put(self, note: Note, *, mode: str = "replace") -> Note:
        """Create or update a note.

        mode="replace" overwrites the text, mode="append" adds to it. The
        previous text is archived in ``revisions`` first, so nothing is lost.
        """
        note.path = paths.normalize(note.path)
        async with self._lock:
            return await asyncio.to_thread(self._put_sync, note, mode)

    def _put_sync(self, note: Note, mode: str) -> Note:
        db = self.db
        now = time.time()
        existing = db.execute(
            "SELECT * FROM notes WHERE path = ?", (note.path,)
        ).fetchone()

        if existing:
            previous = Note.from_row(existing)
            db.execute(
                "INSERT OR IGNORE INTO revisions"
                " (path, revision, text, author_id, author_name, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (
                    previous.path,
                    previous.revision,
                    previous.text,
                    previous.author_id,
                    previous.author_name,
                    previous.updated_at,
                ),
            )
            if mode == "append" and previous.text:
                text = (previous.text + "\n\n" + note.text).strip()
            else:
                text = note.text
            note.created_at = previous.created_at
            note.revision = previous.revision + 1
            # Keep the previous attachment when this write carries none.
            note.attachment = note.attachment or previous.attachment
        else:
            text = note.text
            note.created_at = note.created_at or now
            note.revision = 1

        note.text = text
        note.updated_at = now
        attachment = note.attachment

        db.execute(
            "INSERT INTO notes (path, text, author_id, author_name, source_chat_id,"
            " source_message_id, attachment_path, attachment_name, attachment_mime,"
            " attachment_file_id, created_at, updated_at, revision)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT(path) DO UPDATE SET"
            " text=excluded.text, author_id=excluded.author_id,"
            " author_name=excluded.author_name, source_chat_id=excluded.source_chat_id,"
            " source_message_id=excluded.source_message_id,"
            " attachment_path=excluded.attachment_path,"
            " attachment_name=excluded.attachment_name,"
            " attachment_mime=excluded.attachment_mime,"
            " attachment_file_id=excluded.attachment_file_id,"
            " updated_at=excluded.updated_at, revision=excluded.revision",
            (
                note.path,
                note.text,
                note.author_id,
                note.author_name,
                note.source_chat_id,
                note.source_message_id,
                attachment.rel_path if attachment else None,
                attachment.name if attachment else None,
                attachment.mime if attachment else None,
                attachment.file_id if attachment else None,
                note.created_at,
                note.updated_at,
                note.revision,
            ),
        )
        self._reindex(note.path, note.text)
        self._write_file(note)
        return note

    async def delete(self, path: str) -> Note:
        path = paths.normalize(path)
        async with self._lock:
            return await asyncio.to_thread(self._delete_sync, path)

    def _delete_sync(self, path: str) -> Note:
        row = self.db.execute("SELECT * FROM notes WHERE path = ?", (path,)).fetchone()
        if row is None:
            raise NotFound(path)
        note = Note.from_row(row)
        self.db.execute("DELETE FROM notes WHERE path = ?", (path,))
        self.db.execute("DELETE FROM revisions WHERE path = ?", (path,))
        if self._fts:
            self.db.execute("DELETE FROM notes_fts WHERE path = ?", (path,))

        paths.note_file(self.root, path).unlink(missing_ok=True)
        if note.attachment and note.attachment.rel_path:
            (self.root / note.attachment.rel_path).unlink(missing_ok=True)
        return note

    async def revert(self, path: str, revision: int, author: Author) -> Note:
        path = paths.normalize(path)
        row = await asyncio.to_thread(
            lambda: self.db.execute(
                "SELECT * FROM revisions WHERE path = ? AND revision = ?",
                (path, revision),
            ).fetchone()
        )
        if row is None:
            raise NotFound(path + "@" + str(revision))
        return await self.put(
            Note(
                path=path,
                text=row["text"],
                author_id=author.id,
                author_name=author.name,
            )
        )

    # ---- reads ---------------------------------------------------------

    async def get(self, path: str) -> Note:
        path = paths.normalize(path)
        row = await asyncio.to_thread(
            lambda: self.db.execute(
                "SELECT * FROM notes WHERE path = ?", (path,)
            ).fetchone()
        )
        if row is None:
            raise NotFound(path)
        return Note.from_row(row)

    async def list(self, prefix: str | None = None, limit: int = 200) -> Listing:
        prefix = paths.normalize_prefix(prefix)
        rows = await asyncio.to_thread(self._list_sync, prefix, limit)
        folders: list[str] = []
        notes: list[Note] = []
        for row in rows:
            note = Note.from_row(row)
            child = paths.child_of(prefix, note.path)
            direct = (prefix + "/" + child) if prefix else child
            if note.path == direct:
                notes.append(note)
            elif child and child not in folders:
                folders.append(child)
        return Listing(prefix=prefix, folders=sorted(folders), notes=notes)

    def _list_sync(self, prefix: str, limit: int) -> list[sqlite3.Row]:
        if prefix:
            return self.db.execute(
                "SELECT * FROM notes WHERE path = ? OR path LIKE ?"
                " ORDER BY path LIMIT ?",
                (prefix, prefix + "/%", limit),
            ).fetchall()
        return self.db.execute(
            "SELECT * FROM notes ORDER BY path LIMIT ?", (limit,)
        ).fetchall()

    async def search(self, query: str, limit: int = 20) -> list[Note]:
        query = query.strip()
        if not query:
            return []
        rows = await asyncio.to_thread(self._search_sync, query, limit)
        return [Note.from_row(row) for row in rows]

    def _search_sync(self, query: str, limit: int) -> list[sqlite3.Row]:
        if self._fts:
            # Quote the whole query: user input must never be read as FTS syntax.
            escaped = '"' + query.replace('"', '""') + '"'
            try:
                return self.db.execute(
                    "SELECT n.* FROM notes_fts f JOIN notes n ON n.path = f.path"
                    " WHERE notes_fts MATCH ? ORDER BY rank LIMIT ?",
                    (escaped, limit),
                ).fetchall()
            except sqlite3.OperationalError as exc:
                log.warning("fts query failed (%s), using LIKE", exc)
        like = "%" + query + "%"
        return self.db.execute(
            "SELECT * FROM notes WHERE text LIKE ? OR path LIKE ?"
            " ORDER BY updated_at DESC LIMIT ?",
            (like, like, limit),
        ).fetchall()

    async def history(self, path: str, limit: int = 20) -> list[sqlite3.Row]:
        path = paths.normalize(path)
        return await asyncio.to_thread(
            lambda: self.db.execute(
                "SELECT revision, author_name, created_at, length(text) AS size"
                " FROM revisions WHERE path = ? ORDER BY revision DESC LIMIT ?",
                (path, limit),
            ).fetchall()
        )

    async def stats(self) -> dict:
        def query() -> dict:
            one = lambda sql: self.db.execute(sql).fetchone()["c"]  # noqa: E731
            return {
                "notes": one("SELECT COUNT(*) c FROM notes"),
                "revisions": one("SELECT COUNT(*) c FROM revisions"),
                "attachments": one(
                    "SELECT COUNT(*) c FROM notes WHERE attachment_name IS NOT NULL"
                ),
                "fts5": self._fts,
            }

        return await asyncio.to_thread(query)

    # ---- attachments ---------------------------------------------------

    def attachment_target(self, path: str, filename: str) -> tuple[Path, str]:
        """Absolute destination and root-relative path for an attachment."""
        safe_name = filename.replace("/", "_").replace("\\", "_")[:120] or "file.bin"
        directory = paths.attachment_dir(self.root, paths.normalize(path))
        directory.mkdir(parents=True, exist_ok=True)
        absolute = directory / safe_name
        return absolute, absolute.relative_to(self.root.resolve()).as_posix()

    # ---- internals -----------------------------------------------------

    def _reindex(self, path: str, text: str) -> None:
        if not self._fts:
            return
        self.db.execute("DELETE FROM notes_fts WHERE path = ?", (path,))
        self.db.execute(
            "INSERT INTO notes_fts (path, text) VALUES (?, ?)", (path, text)
        )

    def _write_file(self, note: Note) -> None:
        """Mirror the note to disk with a small frontmatter header."""
        target = paths.note_file(self.root, note.path)
        target.parent.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(note.updated_at))
        header = [
            "---",
            "path: " + note.path,
            "revision: " + str(note.revision),
            "author: " + (note.author_name or "-") + " (" + str(note.author_id or "-") + ")",
            "updated: " + stamp + "Z",
        ]
        if note.attachment:
            header.append("attachment: " + str(note.attachment.rel_path))
        header.append("---")
        body = "\n".join(header) + "\n\n" + note.text + "\n"
        target.write_text(body, encoding="utf-8")
