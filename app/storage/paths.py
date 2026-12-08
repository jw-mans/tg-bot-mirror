"""Knowledge-base path rules.

A KB path looks like ``notes/deploy/checklist``: slash-separated segments that
map onto directories under the storage root. Everything that reaches the
filesystem goes through :func:`normalize` first — it is the only guard against
traversal, so keep it strict.
"""

import re
from pathlib import Path

# Unicode letters are allowed, so Russian paths work too; the first
# character must be a letter or digit, never a dot or dash.
SEGMENT = re.compile(r"^[^\W_][\w.-]*$", re.UNICODE)
MAX_SEGMENTS = 8
MAX_SEGMENT_LEN = 64
MAX_PATH_LEN = 200


class BadPath(ValueError):
    pass


def normalize(raw: str) -> str:
    """Validate a user-supplied path and return its canonical form.

    Lowercases, collapses slashes, rejects anything that could escape the root
    or collide with the internal directories.
    """
    if not raw or not raw.strip():
        raise BadPath("path is empty")
    text = raw.strip().strip("/").replace("\\", "/").lower()
    if len(text) > MAX_PATH_LEN:
        raise BadPath(f"path is longer than {MAX_PATH_LEN} characters")

    segments = [s for s in text.split("/") if s]
    if not segments:
        raise BadPath("path is empty")
    if len(segments) > MAX_SEGMENTS:
        raise BadPath(f"path is deeper than {MAX_SEGMENTS} levels")

    for segment in segments:
        if segment in (".", ".."):
            raise BadPath("'.' and '..' are not allowed")
        if len(segment) > MAX_SEGMENT_LEN:
            raise BadPath(f"segment {segment!r} is longer than {MAX_SEGMENT_LEN}")
        if not SEGMENT.match(segment):
            raise BadPath(
                f"segment {segment!r} is invalid: letters, digits, '.', '_', '-'"
                " only, and it must start with a letter or digit"
            )
    return "/".join(segments)


def normalize_prefix(raw: str | None) -> str:
    """Same rules, but an empty prefix means the KB root."""
    if raw is None or not raw.strip().strip("/"):
        return ""
    return normalize(raw)


def note_file(root: Path, path: str) -> Path:
    """Where the human-readable copy of a note lives."""
    return _inside(root / "kb", Path(*path.split("/")).with_suffix(".md"), root / "kb")


def attachment_dir(root: Path, path: str) -> Path:
    """Where a note's attached file lives."""
    base = root / "files"
    return _inside(base, Path(*path.split("/")), base)


def _inside(base: Path, relative: Path, root: Path) -> Path:
    """Belt-and-braces check that the joined path stays under the root."""
    candidate = (base / relative).resolve()
    if not str(candidate).startswith(str(root.resolve())):
        raise BadPath("path escapes the storage root")
    return candidate


def parent_of(path: str) -> str:
    head, _, _ = path.rpartition("/")
    return head


def child_of(prefix: str, path: str) -> str:
    """The first segment of ``path`` below ``prefix``."""
    rest = path[len(prefix) :].lstrip("/") if prefix else path
    return rest.split("/", 1)[0]
