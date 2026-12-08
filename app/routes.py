import base64
import binascii
import json
import logging

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Request,
    UploadFile,
    status,
)

from app.config import Settings, get_settings
from app.jobs import JobStore
from app.schemas import JobAccepted, JobStatus, SendBase, SendRequest, UploadRequest
from app.security import require_token
from app.sender import Outbound
from app.targets import TargetRegistry
from app.worker import DeliveryQueue

log = logging.getLogger(__name__)

router = APIRouter(dependencies=[Depends(require_token)])


def _registry(request: Request) -> TargetRegistry:
    return request.app.state.registry


def _jobs(request: Request) -> JobStore:
    return request.app.state.jobs


def _queue(request: Request) -> DeliveryQueue:
    return request.app.state.queue


def _decode_base64(raw: str, settings: Settings) -> bytes:
    # Accept both bare base64 and a data: URI, which is what browsers and some
    # n8n nodes produce.
    if raw.startswith("data:"):
        _, _, raw = raw.partition(",")
    try:
        data = base64.b64decode(raw, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise HTTPException(status_code=422, detail=f"bad base64: {exc}") from exc
    if len(data) > settings.max_image_bytes:
        raise HTTPException(
            status_code=413,
            detail=f"image is {len(data)} bytes, limit is {settings.max_image_bytes}",
        )
    return data


def _resolve(registry: TargetRegistry, payload: SendBase):
    try:
        chats = registry.resolve(payload.target, payload.chats)
    except KeyError as exc:
        raise HTTPException(
            status_code=404,
            detail=f"unknown target {exc.args[0]!r}; known: {registry.names}",
        ) from exc
    if not chats:
        raise HTTPException(status_code=422, detail="resolved chat list is empty")
    return chats


async def _accept(request: Request, out: Outbound) -> JobAccepted:
    job = await _jobs(request).create(total=len(out.chats))
    await _queue(request).submit(job.job_id, out)
    return JobAccepted(job_id=job.job_id, chats=len(out.chats))


@router.post(
    "/send",
    response_model=JobAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Send text and/or an image (by URL or base64) as JSON",
)
async def send(
    request: Request,
    payload: SendRequest,
    settings: Settings = Depends(get_settings),
) -> JobAccepted:
    chats = _resolve(_registry(request), payload)
    out = Outbound(
        chats=chats,
        text=payload.text,
        parse_mode=payload.parse_mode,
        image_url=payload.image_url,
        image_bytes=(
            _decode_base64(payload.image_base64, settings)
            if payload.image_base64
            else None
        ),
        image_filename=payload.image_filename,
        as_document=payload.as_document,
        disable_notification=payload.disable_notification,
        protect_content=payload.protect_content,
    )
    return await _accept(request, out)


@router.post(
    "/send/upload",
    response_model=JobAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Send text and/or an image uploaded as multipart/form-data",
)
async def send_upload(
    request: Request,
    file: UploadFile = File(..., description="image file"),
    payload: str | None = Form(
        default=None, description="full JSON body, same shape as POST /send"
    ),
    target: str | None = Form(default=None),
    chats: str | None = Form(default=None, description="JSON array or comma-separated"),
    text: str | None = Form(default=None),
    parse_mode: str | None = Form(default=None),
    as_document: bool = Form(default=False),
    disable_notification: bool = Form(default=False),
    protect_content: bool = Form(default=False),
    settings: Settings = Depends(get_settings),
) -> JobAccepted:
    data = await file.read()
    if not data:
        raise HTTPException(status_code=422, detail="empty file")
    if len(data) > settings.max_image_bytes:
        raise HTTPException(
            status_code=413,
            detail=f"image is {len(data)} bytes, limit is {settings.max_image_bytes}",
        )

    if payload:
        try:
            fields = json.loads(payload)
        except json.JSONDecodeError as exc:
            raise HTTPException(
                status_code=422, detail=f"bad 'payload' JSON: {exc}"
            ) from exc
    else:
        fields = {
            "target": target,
            "chats": _parse_chats_form(chats),
            "text": text,
            "parse_mode": parse_mode,
            "as_document": as_document,
            "disable_notification": disable_notification,
            "protect_content": protect_content,
        }
    fields = {k: v for k, v in fields.items() if v is not None}
    # The uploaded file is the image, so any image_* field in 'payload' is noise.
    for key in ("image_url", "image_base64", "image_filename"):
        fields.pop(key, None)

    try:
        parsed = UploadRequest.model_validate(fields)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    out = Outbound(
        chats=_resolve(_registry(request), parsed),
        text=parsed.text,
        parse_mode=parsed.parse_mode,
        image_bytes=data,
        image_filename=file.filename or "image.jpg",
        as_document=parsed.as_document,
        disable_notification=parsed.disable_notification,
        protect_content=parsed.protect_content,
    )
    return await _accept(request, out)


def _parse_chats_form(raw: str | None) -> list | None:
    """Form field accepts a JSON array or a comma-separated list."""
    if not raw:
        return None
    raw = raw.strip()
    if raw.startswith("["):
        return json.loads(raw)
    out: list = []
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        out.append(int(part) if part.lstrip("-").isdigit() else part)
    return out or None


@router.get("/send/{job_id}", response_model=JobStatus, summary="Per-chat job status")
async def job_status(request: Request, job_id: str) -> JobStatus:
    job = await _jobs(request).get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="unknown or expired job")
    return job


@router.get("/targets", summary="List named chat targets")
async def list_targets(request: Request) -> dict:
    registry = _registry(request)
    return {
        "targets": registry.names,
        "users": sorted(registry.users),
        # Entries the chats file could not resolve: a typo shows up here
        # instead of killing the service at startup.
        "issues": registry.issues,
    }


@router.post("/targets/reload", summary="Re-read the chats file from disk")
async def reload_targets(request: Request) -> dict:
    registry = _registry(request)
    registry.reload()
    return {
        "targets": registry.names,
        "users": sorted(registry.users),
        "issues": registry.issues,
    }
