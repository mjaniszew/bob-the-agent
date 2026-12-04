"""Server-side web UI sessions (task 25 D4/D7).

The browser cookie is an opaque ``secrets.token_urlsafe(32)``: nothing in it
derives from the password, username or API key (no JWT, no HMAC of a
secret). This store keeps only ``sha256(token)`` -> {user, exp}, persisted
to ``<data_dir>/state/ui_sessions.json`` (0600, atomic replace) so sessions
survive restarts. ``fingerprint`` (an HMAC of the configured credentials,
computed by the caller, never sent to clients) scopes the file: a
credential change drops every session on load.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import secrets
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

_LOG = logging.getLogger(__name__)


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class UiSessionStore:
    MAX_SESSIONS = 100

    def __init__(self, path: Path, *, fingerprint: str, ttl_s: int,
                 clock: Callable[[], float] = time.time) -> None:
        self._path = Path(path)
        self._fingerprint = fingerprint
        self._ttl_s = ttl_s
        self._clock = clock
        self._sessions: dict[str, dict] = self._load()

    def _load(self) -> dict[str, dict]:
        try:
            data = json.loads(self._path.read_text())
        except FileNotFoundError:
            return {}
        except (OSError, ValueError):
            _LOG.warning("ui sessions: unreadable store, starting empty")
            return {}
        if not isinstance(data, dict) or not hmac.compare_digest(
            str(data.get("fingerprint", "")), self._fingerprint
        ):
            return {}  # credentials changed (or foreign file): every session dropped
        sessions = data.get("sessions")
        if not isinstance(sessions, dict):
            return {}
        # A hand-edited/tampered file must never crash validate/_prune: keep
        # only dict entries with a numeric (non-bool) ``exp``.
        return {
            k: v for k, v in sessions.items()
            if isinstance(k, str) and isinstance(v, dict)
            and isinstance(v.get("exp"), (int, float)) and not isinstance(v.get("exp"), bool)
        }

    def _save(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps({"fingerprint": self._fingerprint, "sessions": self._sessions})
        fd, tmp = tempfile.mkstemp(dir=self._path.parent, prefix=".ui_sessions.")
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w") as fh:
                fh.write(payload)
            os.replace(tmp, self._path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    def _prune(self) -> None:
        now = self._clock()
        self._sessions = {k: v for k, v in self._sessions.items() if v.get("exp", 0) > now}
        if len(self._sessions) > self.MAX_SESSIONS:
            keep = sorted(self._sessions.items(), key=lambda kv: kv[1]["exp"])[-self.MAX_SESSIONS:]
            self._sessions = dict(keep)

    def issue(self, username: str) -> str:
        token = secrets.token_urlsafe(32)
        before = dict(self._sessions)
        self._sessions[_digest(token)] = {"user": username, "exp": self._clock() + self._ttl_s}
        self._prune()
        try:
            self._save()
        except BaseException:
            self._sessions = before  # memory must keep matching the file
            raise
        return token

    def validate(self, token: str | None) -> bool:
        if not token:
            return False
        entry = self._sessions.get(_digest(token))
        return bool(entry) and entry.get("exp", 0) > self._clock()

    def revoke(self, token: str | None) -> None:
        if not token:
            return
        key = _digest(token)
        entry = self._sessions.pop(key, None)
        if entry is None:
            return
        try:
            self._save()
        except BaseException:
            self._sessions[key] = entry  # memory must keep matching the file
            raise
