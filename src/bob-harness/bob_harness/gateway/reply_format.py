"""Split an agent reply into the user-facing response and technical parts.

The hermes one-shot CLI appends a session footer to every reply (live
fixtures: tests/fixtures/hermes-*.out) and may print progress lines. The
gateway keeps ``reply.final.text`` verbatim (Discord etc. unchanged) and adds
the split under ``meta.response`` / ``meta.info`` / ``meta.activity`` for the
web UI (improvement 3, docs/plans/2026-11-30-ui3-message-formatting-plan.md).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

__all__ = ["SplitReply", "split_reply"]

_RESUME_HELP_RE = re.compile(r"^\s*Resume this session with:\s*$")
_FOOTER_KEY_RE = re.compile(r"^(Session|Title|Duration|Messages):\s")
_SESSION_KEY_RE = re.compile(r"^Session:\s+\S+\s*$")  # one-token hermes session id
_MESSAGES_COUNT_RE = re.compile(r"^Messages:\s+\d+ \(")
_ACTIVITY_RE = (
    re.compile(r"^\s*\u250a"),            # "┊ 🐍 preparing execute_code…" tool progress
    re.compile(r"^\s*\u21bb Resumed session "),  # "↻ Resumed session <id> (…)"
)


@dataclass(frozen=True)
class SplitReply:
    response: str
    info: str | None
    activity: list[str] = field(default_factory=list)


def _footer_start(lines: list[str]) -> int | None:
    for index, line in enumerate(lines):
        if _RESUME_HELP_RE.match(line):
            return index
    start = len(lines)
    while start > 0 and _FOOTER_KEY_RE.match(lines[start - 1]):
        start -= 1
    block = lines[start:]
    # Only a real hermes footer: it carries a one-token "Session: <id>" line
    # or the "Messages:  N (…)" counter — never a lone "Messages: 3 queued"
    # or a prose "Session: kickoff on Monday".
    if block and any(
        _SESSION_KEY_RE.match(line) or _MESSAGES_COUNT_RE.match(line) for line in block
    ):
        return start
    return None


def split_reply(text: str) -> SplitReply:
    lines = (text or "").splitlines()
    cut = _footer_start(lines)
    body, footer = (lines, []) if cut is None else (lines[:cut], lines[cut:])
    activity: list[str] = []
    kept: list[str] = []
    for line in body:
        if any(pattern.match(line) for pattern in _ACTIVITY_RE):
            activity.append(line.strip())
        else:
            kept.append(line)
    info = "\n".join(footer).strip("\n")
    return SplitReply(response="\n".join(kept).strip(), info=info or None, activity=activity)
