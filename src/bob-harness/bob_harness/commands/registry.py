"""Harness command layer (the start of the bob-harness CLI).

Commands are executed by the harness itself — never routed to the router or
an agent. Every surface (web chat, Discord, terminal) calls
:meth:`CommandRegistry.dispatch`; ``None`` means "not a command" and the
surface continues with normal routing. Modeled on Pax's slash commands
(registry + generated /help).

Parsing: *command-shaped* text is ``/<name>`` (a letter, then letters, digits,
``_`` or ``-``) followed by whitespace + arguments or the end of the text, so
``/etc/hosts what is this`` is NOT a command (normal routing). Command-shaped
but unregistered text (``/foo``) is an error result — never routed to an agent.
"""

from __future__ import annotations

import dataclasses
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from bob_harness.config import HarnessConfig
from bob_harness.session_manager import SessionManager

if TYPE_CHECKING:
    from bob_harness.runs import RunRegistry

__all__ = [
    "SURFACES",
    "Command",
    "CommandContext",
    "CommandRegistry",
    "CommandResult",
    "Handler",
    "Param",
]

SURFACES = frozenset({"web", "discord", "terminal"})
_COMMAND_RE = re.compile(r"^\s*/([A-Za-z][A-Za-z0-9_-]*)(?:\s+(.*?))?\s*$", re.DOTALL)


@dataclass(frozen=True)
class CommandContext:
    """Per-dispatch context: the surface asking and its current session.

    ``trusted`` is False when the caller is not authenticated beyond reaching
    the surface (Discord with no user/role allowlist): session commands then
    only see that surface's own sessions.

    ``runs`` is the live run registry; ``None`` means the manager's own
    (``manager.runs``) — see :meth:`run_registry`."""

    cfg: HarnessConfig
    manager: SessionManager
    surface: str
    current_session_id: str | None = None
    history_limit: int = 50
    trusted: bool = True
    runs: RunRegistry | None = None

    def run_registry(self) -> RunRegistry:
        return self.runs if self.runs is not None else self.manager.runs


@dataclass(frozen=True)
class CommandResult:
    """Command outcome. ``switch_session`` / ``new_session`` are *intents*
    the surface applies; handlers never switch/create sessions themselves
    (``/clear`` deletes via ``SessionManager.delete`` and reports the ids in
    ``data["cleared"]``)."""

    text: str
    ok: bool = True
    command: str | None = None
    switch_session: str | None = None
    new_session: bool = False
    data: dict[str, Any] = field(default_factory=dict)


Handler = Callable[[CommandContext, str], Awaitable[CommandResult]]


@dataclass(frozen=True)
class Param:
    """One declared command argument (Discord slash commands expose these as
    string options; text surfaces still pass the raw argument string)."""

    name: str
    description: str
    required: bool = False


@dataclass(frozen=True)
class Command:
    name: str
    handler: Handler
    usage: str
    summary: str
    surfaces: frozenset[str] = SURFACES
    params: tuple[Param, ...] = ()
    # appended to "/<name> is not available in <surface>" on other surfaces
    unavailable_hint: str | None = None


class CommandRegistry:
    """Named commands with usage/summary and per-surface availability."""

    def __init__(self) -> None:
        self._commands: dict[str, Command] = {}

    def register(
        self,
        name: str,
        handler: Handler,
        *,
        usage: str,
        summary: str,
        surfaces: frozenset[str] = SURFACES,
        params: tuple[Param, ...] = (),
        unavailable_hint: str | None = None,
    ) -> None:
        key = name.lower().lstrip("/")
        if key in self._commands:
            raise ValueError(f"command /{key} already registered")
        self._commands[key] = Command(
            key, handler, usage, summary, frozenset(surfaces), tuple(params), unavailable_hint
        )

    def commands_for(self, surface: str) -> list[Command]:
        return [command for command in self._commands.values() if surface in command.surfaces]

    @staticmethod
    def parse(text: str) -> tuple[str, str] | None:
        """``(name, args)`` for command-shaped text (name lower-cased), else ``None``."""
        match = _COMMAND_RE.match(text or "")
        if match is None:
            return None
        return match.group(1).lower(), (match.group(2) or "").strip()

    async def dispatch(self, text: str, ctx: CommandContext) -> CommandResult | None:
        parsed = self.parse(text)
        if parsed is None:
            return None
        name, args = parsed
        command = self._commands.get(name)
        if command is None:
            return CommandResult(
                text=f"unknown command /{name} — try /help", ok=False, command=name
            )
        if ctx.surface not in command.surfaces:
            text = f"/{name} is not available in {ctx.surface}"
            if command.unavailable_hint:
                text += f" — {command.unavailable_hint}"
            return CommandResult(text=text, ok=False, command=name)
        result = await command.handler(ctx, args)
        return result if result.command else dataclasses.replace(result, command=name)
