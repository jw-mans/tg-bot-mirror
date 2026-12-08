"""HTTP face of the knowledge base, so n8n can read and write the same notes."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field

from app.security import require_token
from app.storage import paths
from app.storage.kb import Author, KnowledgeBase, Note, NotFound

router = APIRouter(prefix="/kb", tags=["knowledge base"], dependencies=[Depends(require_token)])


class AttachmentOut(BaseModel):
    name: str
    mime: str | None = None
    rel_path: str | None = None
    telegram_file_id: str | None = None


class NoteOut(BaseModel):
    path: str
    text: str
    revision: int
    author_id: int | None = None
    author_name: str | None = None
    source_chat_id: int | None = None
    source_message_id: int | None = None
    created_at: float
    updated_at: float
    attachment: AttachmentOut | None = None

    @classmethod
    def of(cls, note: Note) -> "NoteOut":
        attachment = None
        if note.attachment:
            attachment = AttachmentOut(
                name=note.attachment.name,
                mime=note.attachment.mime,
                rel_path=note.attachment.rel_path,
                telegram_file_id=note.attachment.file_id,
            )
        return cls(
            path=note.path,
            text=note.text,
            revision=note.revision,
            author_id=note.author_id,
            author_name=note.author_name,
            source_chat_id=note.source_chat_id,
            source_message_id=note.source_message_id,
            created_at=note.created_at,
            updated_at=note.updated_at,
            attachment=attachment,
        )


class NoteWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(default="", description="note body")
    mode: Literal["replace", "append"] = "replace"
    author_name: str | None = None
    author_id: int | None = None


class ListingOut(BaseModel):
    prefix: str
    folders: list[str]
    notes: list[NoteOut]


def _kb(request: Request) -> KnowledgeBase:
    return request.app.state.kb


def _guard_path(path: str) -> str:
    try:
        return paths.normalize(path)
    except paths.BadPath as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/list", response_model=ListingOut, summary="List folders and notes")
async def list_notes(
    request: Request,
    prefix: str | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=1000),
) -> ListingOut:
    try:
        listing = await _kb(request).list(prefix, limit=limit)
    except paths.BadPath as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return ListingOut(
        prefix=listing.prefix,
        folders=listing.folders,
        notes=[NoteOut.of(n) for n in listing.notes],
    )


@router.get("/search", response_model=list[NoteOut], summary="Full-text search")
async def search_notes(
    request: Request,
    q: str = Query(min_length=1),
    limit: int = Query(default=20, ge=1, le=100),
) -> list[NoteOut]:
    found = await _kb(request).search(q, limit=limit)
    return [NoteOut.of(n) for n in found]


@router.get("/note/{path:path}", response_model=NoteOut, summary="Read one note")
async def get_note(request: Request, path: str) -> NoteOut:
    try:
        note = await _kb(request).get(_guard_path(path))
    except NotFound:
        raise HTTPException(status_code=404, detail="no note at " + path) from None
    return NoteOut.of(note)


@router.put("/note/{path:path}", response_model=NoteOut, summary="Create or update a note")
async def put_note(request: Request, path: str, body: NoteWrite) -> NoteOut:
    if not body.text.strip():
        raise HTTPException(status_code=422, detail="text is empty")
    note = await _kb(request).put(
        Note(
            path=_guard_path(path),
            text=body.text,
            author_id=body.author_id,
            author_name=body.author_name or "http",
        ),
        mode=body.mode,
    )
    return NoteOut.of(note)


@router.delete("/note/{path:path}", summary="Delete a note")
async def delete_note(request: Request, path: str) -> dict:
    try:
        note = await _kb(request).delete(_guard_path(path))
    except NotFound:
        raise HTTPException(status_code=404, detail="no note at " + path) from None
    return {"deleted": note.path, "revisions": note.revision}


@router.get("/history/{path:path}", summary="Revisions of a note")
async def note_history(request: Request, path: str, limit: int = Query(20, ge=1, le=200)) -> dict:
    rows = await _kb(request).history(_guard_path(path), limit=limit)
    return {
        "path": _guard_path(path),
        "revisions": [
            {
                "revision": row["revision"],
                "author_name": row["author_name"],
                "created_at": row["created_at"],
                "chars": row["size"],
            }
            for row in rows
        ],
    }


@router.post("/revert/{path:path}", response_model=NoteOut, summary="Restore a revision")
async def revert_note(
    request: Request, path: str, revision: int = Query(ge=1), author_name: str = "http"
) -> NoteOut:
    try:
        note = await _kb(request).revert(
            _guard_path(path), revision, Author(name=author_name)
        )
    except NotFound:
        raise HTTPException(status_code=404, detail="no such revision") from None
    return NoteOut.of(note)


@router.get("/file/{path:path}", summary="Download a note's attachment")
async def get_attachment(request: Request, path: str) -> FileResponse:
    kb = _kb(request)
    try:
        note = await kb.get(_guard_path(path))
    except NotFound:
        raise HTTPException(status_code=404, detail="no note at " + path) from None
    if not note.attachment or not note.attachment.rel_path:
        raise HTTPException(status_code=404, detail="note has no attachment")
    local = kb.root / note.attachment.rel_path
    if not local.exists():
        raise HTTPException(status_code=410, detail="attachment file is gone")
    return FileResponse(
        local,
        filename=note.attachment.name,
        media_type=note.attachment.mime or "application/octet-stream",
    )


@router.get("/stats", summary="Knowledge base size")
async def kb_stats(request: Request) -> dict:
    return await _kb(request).stats()
