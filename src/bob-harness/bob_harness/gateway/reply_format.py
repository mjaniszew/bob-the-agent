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

__all__ = ["SplitReply", "split_reply", "with_split"]

_RESUME_HELP_RE = re.compile(r"^\s*Resume this session with:\s*$")
_FOOTER_KEY_RE = re.compile(r"^(Session|Title|Duration|Messages):\s")
_SESSION_KEY_RE = re.compile(r"^Session:\s+\S+\s*$")  # one-token hermes session id
_MESSAGES_COUNT_RE = re.compile(r"^Messages:\s+\d+ \(")
_HERMES_CMD_RE = re.compile(r"^\s+hermes\s")  # "  hermes --resume <id> -p simple"
_RESUMED_RE = re.compile(r"^\s*\u21bb Resumed session ")  # "↻ Resumed session <id> (…)"
_ACTIVITY_RE = (
    re.compile(r"^\s*\u250a"),            # "┊ 🐍 preparing execute_code…" tool progress
    _RESUMED_RE,
)
_WRAP_MAX_LINES = 3  # a wrapped "↻ Resumed session … (" line spans at most 3 lines


@dataclass(frozen=True)
class SplitReply:
    response: str
    info: str | None
    activity: list[str] = field(default_factory=list)


def _is_footer_tail(lines: list[str]) -> bool:
    """Whether every line after a "Resume this session with:" line is a
    hermes command line (indented ``hermes …``), a footer key or blank."""
    return all(
        not line.strip() or _HERMES_CMD_RE.match(line) or _FOOTER_KEY_RE.match(line)
        for line in lines
    )


def _footer_start(lines: list[str]) -> int | None:
    # The LAST resume-help line, and only when a real footer follows it: a
    # quoted mid-reply occurrence followed by prose never splits.
    for index in range(len(lines) - 1, -1, -1):
        if _RESUME_HELP_RE.match(lines[index]):
            if _is_footer_tail(lines[index + 1 :]):
                return index
            break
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


def _trim_blank_lines(lines: list[str]) -> list[str]:
    start, end = 0, len(lines)
    while start < end and not lines[start].strip():
        start += 1
    while end > start and not lines[end - 1].strip():
        end -= 1
    return lines[start:end]


def split_reply(text: str) -> SplitReply:
    # Trailing blank lines are ignored before the footer scan.
    lines = _trim_blank_lines((text or "").splitlines())
    cut = _footer_start(lines)
    body, footer = (lines, []) if cut is None else (lines[:cut], lines[cut:])
    activity: list[str] = []
    kept: list[str] = []
    index = 0
    while index < len(body):
        line = body[index]
        index += 1
        if not any(pattern.match(line) for pattern in _ACTIVITY_RE):
            kept.append(line)
            continue
        parts = [line.strip()]
        if _RESUMED_RE.match(line):
            # hermes wraps long lines: an unclosed "(" absorbs the following
            # line(s) until the ")" closes (bounded), joined into ONE entry.
            while (
                len(parts) < _WRAP_MAX_LINES
                and index < len(body)
                and " ".join(parts).count("(") > " ".join(parts).count(")")
            ):
                parts.append(body[index].strip())
                index += 1
        activity.append(" ".join(parts))
    info = "\n".join(footer).strip("\n")
    # Only blank lines around the response go: the first line's indentation
    # and the internal formatting stay.
    response = "\n".join(_trim_blank_lines(kept)).rstrip()
    return SplitReply(response=response, info=info or None, activity=activity)


def with_split(meta: dict, text: str) -> dict:
    """Add the ``response``/``info``/``activity`` split of an agent reply to
    a ``reply.final`` / ``agent_final`` meta (web and Discord runs alike).
    ``text`` itself stays untouched (Discord and other consumers send it
    verbatim); failed finals and already-split metas are returned as-is."""
    if meta.get("failed") or "response" in meta:
        return meta
    parts = split_reply(text)
    return {**meta, "response": parts.response, "info": parts.info, "activity": parts.activity}
