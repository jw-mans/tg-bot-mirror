"""A broken chats.yaml must degrade, not kill the service.

A single typo - "user:pavel_ovcharenko" with no such key under users: - used to
raise during startup and send the container into a restart loop.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.targets import TargetRegistry


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "chats.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def test_unknown_alias_is_skipped_not_raised(tmp_path):
    registry = TargetRegistry(
        write(
            tmp_path,
            """
users:
  danil: 111
targets:
  errors:
    - "user:danil"
    - "user:pavel_ovcharenko"
  other:
    - -100222
""",
        )
    )

    # The service is up, the good entries work.
    assert registry.names == ["errors", "other"]
    assert [c.chat_id for c in registry.resolve("errors", None)] == [111]
    assert [c.chat_id for c in registry.resolve("other", None)] == [-100222]

    # And the mistake is reported rather than swallowed.
    assert len(registry.issues) == 1
    assert "pavel_ovcharenko" in registry.issues[0]
    assert "errors" in registry.issues[0]


def test_bad_user_id_is_reported(tmp_path):
    registry = TargetRegistry(
        write(tmp_path, "users:\n  danil: not-a-number\n  kolya: 222\n")
    )
    assert registry.users == {"kolya": 222}
    assert registry.issues and "danil" in registry.issues[0]


def test_broken_yaml_does_not_raise(tmp_path):
    registry = TargetRegistry(write(tmp_path, "users: [unclosed\n"))
    assert registry.names == []
    assert registry.issues and "YAML" in registry.issues[0]


def test_missing_file_is_reported(tmp_path):
    registry = TargetRegistry(tmp_path / "nope.yaml")
    assert registry.names == []
    assert registry.issues and "not found" in registry.issues[0]


def test_reload_clears_old_issues(tmp_path):
    path = write(tmp_path, 'users: {}\ntargets:\n  a:\n    - "user:ghost"\n')
    registry = TargetRegistry(path)
    assert registry.issues

    path.write_text('users:\n  ghost: 777\ntargets:\n  a:\n    - "user:ghost"\n', encoding="utf-8")
    registry.reload()
    assert registry.issues == []
    assert [c.chat_id for c in registry.resolve("a", None)] == [777]


def test_unknown_target_name_still_raises(tmp_path):
    """Resolution of a name that does not exist stays an error: it becomes 404."""
    registry = TargetRegistry(write(tmp_path, "users:\n  danil: 111\n"))
    with pytest.raises(KeyError):
        registry.resolve("nope", None)
