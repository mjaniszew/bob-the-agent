"""Discord presentation helpers (pure, no bot): what an agent reply looks like
in Discord.

Discord shows ONLY the user-facing response (``meta.response``); the route
line, stream chunks, hermes footer (``meta.info``) and activity stay in the
transcript and the web UI. While a run streams, Discord shows a short
placeholder (:func:`placeholder`) that the final edits into the response.
Long texts are cut by :func:`split_for_discord` on paragraph / line
boundaries, keeping ``` code fences balanced in every part.
"""

from __future__ import annotations

import re
from collections.abc import Mapping

from bob_harness.gateway.reply_format import split_reply

__all__ = [
    "DISCORD_LIMIT",
    "code_block",
    "placeholder",
    "render_final",
    "route_title",
    "split_for_discord",
]

DISCORD_LIMIT = 1900  # per-message ceiling (Discord's hard limit is 2000)

_FAILED_PREFIX = "[run failed]"
_ROUTE_RE = re.compile(r"^\[routed to [^\]]*\]\s*(.*)$")
_PIPELINE_SUFFIX_RE = re.compile(r"\s*\[pipeline [^\]]*\]\s*$")
_STATUS_MAX = 150
_FENCE = "```"
_CLOSE_RESERVE = len("\n" + _FENCE)
_LANG_MAX = 20
_TITLE_MAX = 120
# smallest usable limit: the longest reopen marker + the close + room for text
_MIN_LIMIT = 64
_ELLIPSIS = "…"


def placeholder(title: str | None, status: str | None = None) -> str:
    """The streaming preview: ``-# ⏳ working on: <title>`` (Discord subtext),
    plus a ``-# <status>`` line with the latest pipeline milestone if any."""
    title = " ".join((title or "").split())[:_TITLE_MAX]
    head = f"-# ⏳ working on: {title}" if title else "-# ⏳ working…"
    status = " ".join((status or "").split())[:_STATUS_MAX]
    return f"{head}\n-# {status}" if status else head


def route_title(text: str) -> str | None:
    """The task title of a router chunk ``[routed to X] <title>``, else None."""
    match = _ROUTE_RE.match((text or "").strip().split("\n", 1)[0])
    if not match:
        return None
    return _PIPELINE_SUFFIX_RE.sub("", match.group(1)).strip()


def render_final(text: str, meta: Mapping | None = None) -> str:
    """The Discord text of a ``reply.final``: the response only (``meta.response``,
    or the split of ``text`` for legacy finals); ``(empty reply)`` when blank;
    ``⚠️ run failed: <reason>`` for failed runs; a user stop is not a failure:
    ``⏹️ [stopped] <reason>``."""
    meta = meta or {}
    if meta.get("stopped"):
        reason = (text or "").strip()
        if reason.startswith("[stopped]"):
            reason = reason[len("[stopped]") :].strip()
        return f"⏹️ [stopped] {reason or 'stopped by user'}"
    if meta.get("failed"):
        reason = (text or "").strip()
        if reason.startswith(_FAILED_PREFIX):
            reason = reason[len(_FAILED_PREFIX) :].strip()
        return f"⚠️ run failed: {reason or 'unknown error'}"
    response = meta.get("response")
    if not isinstance(response, str):
        response = split_reply(text or "").response
    return response if response.strip() else "(empty reply)"


def code_block(text: str) -> str:
    """Wrap ``text`` in a ```text fence (aligned columns for command output)."""
    return f"{_FENCE}text\n{text}\n{_FENCE}"


def _fence_state(chunk: str, lang: str | None) -> str | None:
    """Fence state after ``chunk``: None outside a fence, else its language."""
    for line in chunk.split("\n"):
        stripped = line.strip()
        if not stripped.startswith(_FENCE):
            continue
        if lang is None:
            tag = stripped[len(_FENCE) :].strip().split()
            lang = tag[0][:_LANG_MAX] if tag else ""
        else:
            lang = None
    return lang


def _cut(rest: str, room: int) -> int:
    """Cut position (``<= room``, ``> 0``) for ``rest``: the last paragraph
    break in the second half of the window, else the last line break, else
    the last space in the second half, else a hard cut."""
    index = rest.rfind("\n\n", 0, room - 1)
    if index > room // 2:
        return index + 2
    index = rest.rfind("\n", 0, room)
    if index > 0:
        return index + 1
    index = rest.rfind(" ", 0, room)
    if index > room // 2:
        return index + 1
    return room


def _opener_only_start(piece: str, state: str | None) -> int | None:
    """Start of the fence opener line when ``piece`` ends inside a fence it
    opened with nothing after the opener (an empty code-block part), else None."""
    if state is None:
        return None
    end = len(piece.rstrip())
    start = piece.rfind("\n", 0, end) + 1
    if not piece[start:end].strip().startswith(_FENCE):
        return None
    return start


def split_for_discord(
    text: str, limit: int = DISCORD_LIMIT, max_parts: int | None = None
) -> list[str]:
    """Split ``text`` into parts of ``<= limit`` chars, preferring paragraph
    breaks, then line breaks; only a line longer than the limit is hard-cut.
    A cut inside a ``` fence closes it at the end of the part and reopens it
    (same language tag) at the start of the next; a part never holds only a
    fence opener. Separators stay at the end of a part, so the parts minus the
    added fence markers join back into ``text`` exactly. ``max_parts`` caps
    the count; the last kept part then ends with ``…`` (inside its fence when
    fenced). ``limit`` is clamped up to a sane minimum (64)."""
    if not text:
        return []
    limit = max(limit, _MIN_LIMIT)
    if max_parts is not None and max_parts > 0:
        parts = _split(text, limit)
        if len(parts) <= max_parts:
            return parts
        parts = _split(text, limit - 2 * len(_ELLIPSIS) - 2)[:max_parts]
        last = parts[-1]
        if last.endswith(_FENCE) and _fence_state(last, None) is None and last[:-3].endswith("\n"):
            parts[-1] = last[: -len(_FENCE)] + _ELLIPSIS + "\n" + _FENCE
        else:
            parts[-1] = last + "\n" + _ELLIPSIS
        return parts
    return _split(text, limit)


def _split(text: str, limit: int) -> list[str]:
    parts: list[str] = []
    rest = text
    lang: str | None = None  # fence state at the start of ``rest``
    while rest:
        reopen = "" if lang is None else f"{_FENCE}{lang}\n"
        room = limit - len(reopen)
        if len(rest) <= room:
            parts.append(reopen + rest)
            break
        cut = _cut(rest, room)
        state = _fence_state(rest[:cut], lang)
        if state is not None:  # the part ends inside a fence: room to close it
            cut = _cut(rest, room - _CLOSE_RESERVE)
            state = _fence_state(rest[:cut], lang)
            opener = _opener_only_start(rest[:cut], state)
            if opener is not None:  # the part would be an empty code block
                if opener > 0:  # cut before the opener line instead
                    cut = opener
                else:  # the opener starts the part: hard-cut inside the fence
                    cut = room - _CLOSE_RESERVE
                state = _fence_state(rest[:cut], lang)
        piece = rest[:cut]
        if state is not None:
            piece += _FENCE if piece.endswith("\n") else "\n" + _FENCE
        parts.append(reopen + piece)
        rest = rest[cut:]
        lang = state
    return parts
