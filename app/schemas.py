from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

ChatId = int | str
ParseMode = Literal["HTML", "MarkdownV2", "Markdown"]


class ChatRef(BaseModel):
    """A chat, optionally a specific forum topic inside it."""

    model_config = ConfigDict(frozen=True)

    chat_id: ChatId
    message_thread_id: int | None = None

    @classmethod
    def parse(cls, raw: "ChatId | dict | ChatRef") -> "ChatRef":
        if isinstance(raw, ChatRef):
            return raw
        if isinstance(raw, dict):
            return cls(**raw)
        return cls(chat_id=raw)

    def key(self) -> str:
        return f"{self.chat_id}:{self.message_thread_id or 0}"


class SendBase(BaseModel):
    """Routing and formatting fields shared by every receiver."""

    model_config = ConfigDict(extra="forbid")

    # Where to send: a named target from chats.yaml, explicit chats, or both.
    target: str | list[str] | None = None
    chats: list[ChatId | ChatRef] | None = None

    text: str | None = None
    parse_mode: ParseMode | None = None
    disable_notification: bool = False
    protect_content: bool = False

    # Send the image as a document (no recompression, keeps original quality)
    as_document: bool = False

    @model_validator(mode="after")
    def check_destination(self) -> "SendBase":
        if not self.target and not self.chats:
            raise ValueError("provide 'target' and/or 'chats'")
        return self


class SendRequest(SendBase):
    """JSON body of POST /send.

    The image arrives either as a URL (Telegram downloads it itself, 5 MB cap)
    or as base64 (we upload it as multipart, 10 MB cap). For a raw file upload
    use POST /send/upload instead.
    """

    image_url: str | None = None
    image_base64: str | None = None
    image_filename: str = "image.jpg"

    @model_validator(mode="after")
    def check_content(self) -> "SendRequest":
        if self.image_url and self.image_base64:
            raise ValueError("provide only one of 'image_url' / 'image_base64'")
        if not self.text and not (self.image_url or self.image_base64):
            raise ValueError("provide 'text' and/or an image")
        return self


class UploadRequest(SendBase):
    """Non-file fields of POST /send/upload. The image is the uploaded file."""


class ChatResult(BaseModel):
    chat_id: ChatId
    message_thread_id: int | None = None
    ok: bool
    message_ids: list[int] = Field(default_factory=list)
    error: str | None = None


class JobAccepted(BaseModel):
    job_id: str
    status: Literal["queued"] = "queued"
    chats: int


class JobStatus(BaseModel):
    job_id: str
    status: Literal["queued", "running", "done", "failed"]
    created_at: float
    finished_at: float | None = None
    total: int
    sent: int
    failed: int
    results: list[ChatResult]

