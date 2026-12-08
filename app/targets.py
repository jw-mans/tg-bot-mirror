import logging
from pathlib import Path

import yaml

from app.schemas import ChatId, ChatRef

log = logging.getLogger(__name__)

USER_PREFIX = "user:"


class TargetRegistry:
    """People and named chat groups, loaded from YAML, reloadable at runtime.

    ``users:`` maps a short name to a Telegram user id. Those ids are both the
    DM destinations (``user:alice`` inside a target) and the knowledge-base
    allowlist, so one file describes the whole team.
    """

    def __init__(self, path: Path, allowed_user_ids: list[int] | None = None) -> None:
        self._path = path
        self._override_allowlist = list(allowed_user_ids or [])
        self._users: dict[str, int] = {}
        self._targets: dict[str, list[ChatRef]] = {}
        self._issues: list[str] = []
        self.reload()

    def reload(self) -> None:
        """Re-read the file.

        A broken entry is skipped and recorded in :attr:`issues`, never raised:
        one typo in a chat list must not take the whole service down on start.
        The issues are logged and returned by GET /targets, so the mistake is
        still visible.
        """
        self._issues = []
        if not self._path.exists():
            log.warning("chats file %s not found: no users, no named targets", self._path)
            self._users, self._targets = {}, {}
            self._issues.append(f"{self._path} not found")
            return
        try:
            raw = yaml.safe_load(self._path.read_text(encoding="utf-8")) or {}
        except yaml.YAMLError as exc:
            log.error("chats file %s is not valid YAML: %s", self._path, exc)
            self._users, self._targets = {}, {}
            self._issues.append(f"invalid YAML: {exc}")
            return

        self._users = {}
        for name, user_id in (raw.get("users") or {}).items():
            try:
                self._users[str(name)] = int(user_id)
            except (TypeError, ValueError):
                self._issues.append(f"users.{name}: {user_id!r} is not a user id")

        self._targets = {}
        for name, items in (raw.get("targets") or {}).items():
            refs: list[ChatRef] = []
            for item in items or []:
                try:
                    refs.append(self._parse_entry(item))
                except (KeyError, TypeError, ValueError) as exc:
                    self._issues.append(f"targets.{name}: skipped {item!r} ({exc})")
            self._targets[str(name)] = refs

        for issue in self._issues:
            log.warning("chats file: %s", issue)
        log.info(
            "loaded %d users and %d targets from %s (%d issue(s))",
            len(self._users),
            len(self._targets),
            self._path,
            len(self._issues),
        )

    @property
    def issues(self) -> list[str]:
        """Entries the last reload could not understand."""
        return list(self._issues)

    def _parse_entry(self, item) -> ChatRef:
        """A target entry is a chat id, a dict, or a 'user:<name>' alias."""
        if isinstance(item, str) and item.startswith(USER_PREFIX):
            name = item[len(USER_PREFIX) :]
            if name not in self._users:
                raise KeyError(f"unknown user alias {item!r}")
            return ChatRef(chat_id=self._users[name])
        return ChatRef.parse(item)

    # ---- people --------------------------------------------------------

    @property
    def users(self) -> dict[str, int]:
        return dict(self._users)

    @property
    def allowed_user_ids(self) -> set[int]:
        """Who may talk to the bot. ALLOWED_USER_IDS wins over chats.yaml."""
        if self._override_allowlist:
            return set(self._override_allowlist)
        return set(self._users.values())

    def name_of(self, user_id: int) -> str | None:
        for name, uid in self._users.items():
            if uid == user_id:
                return name
        return None

    # ---- chats ---------------------------------------------------------

    @property
    def names(self) -> list[str]:
        return sorted(self._targets)

    def resolve(
        self,
        target: str | list[str] | None,
        chats: list[ChatId | ChatRef] | None,
    ) -> list[ChatRef]:
        """Expand named targets, merge with explicit chats, drop duplicates.

        Raises KeyError for an unknown target name or user alias.
        """
        out: list[ChatRef] = []
        names = [target] if isinstance(target, str) else list(target or [])
        for name in names:
            if name.startswith(USER_PREFIX):
                out.append(self._parse_entry(name))
                continue
            if name not in self._targets:
                raise KeyError(name)
            out.extend(self._targets[name])
        for chat in chats or []:
            out.append(self._parse_entry(chat) if isinstance(chat, str) else ChatRef.parse(chat))

        seen: set[str] = set()
        unique: list[ChatRef] = []
        for ref in out:
            if ref.key() in seen:
                continue
            seen.add(ref.key())
            unique.append(ref)
        return unique
