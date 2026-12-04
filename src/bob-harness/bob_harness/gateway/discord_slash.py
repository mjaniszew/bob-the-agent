"""Discord application (slash) commands owned by bob-harness (UI2b).

Typing ``/sessions`` in a Discord client selects an *application command*
and Discord sends an INTERACTION (not a message) that must be acknowledged
within 3 s. :func:`build_tree` registers one app command per harness command
available on the ``discord`` surface (name, summary as description, string
options from :attr:`Command.params`); each callback defers (``thinking``)
and hands ``"/<name> <args>"`` to the harness command layer — never an agent.

:class:`SlashSync` overwrites the app's GLOBAL command list with the tree on
the first ``on_ready`` (this removes stale commands registered by earlier
gateways, e.g. the legacy Hermes list). ``BOB_HARNESS_DISCORD_SYNC_COMMANDS``
= ``false``/``0``/``no`` skips the sync; a failed sync is logged, never fatal.

Imported lazily by :func:`bob_harness.gateway.discord_bot.spawn_bot` only.
"""

from __future__ import annotations

import inspect
import logging
import os
from collections.abc import Awaitable, Callable
from typing import Any

import discord
from discord import app_commands

from bob_harness.commands import Command, CommandRegistry

__all__ = ["SYNC_ENV", "SlashSync", "build_tree", "sync_enabled"]

SYNC_ENV = "BOB_HARNESS_DISCORD_SYNC_COMMANDS"
_DESCRIPTION_MAX = 100  # Discord limit for command/option descriptions
_FALSE_VALUES = frozenset({"false", "0", "no"})
_NOT_ALLOWED = "not allowed"
_LOG = logging.getLogger("bob_harness.gateway.discord")

OnInvoke = Callable[[Any, str], Awaitable[None]]
IsAllowed = Callable[[Any], bool]


def _description(text: str) -> str:
    text = (text or "").strip() or "…"
    return text if len(text) <= _DESCRIPTION_MAX else text[: _DESCRIPTION_MAX - 1] + "…"


def _make_command(
    command: Command, on_invoke: OnInvoke, is_allowed: IsAllowed | None
) -> app_commands.Command:
    names = [param.name for param in command.params]

    async def callback(interaction: discord.Interaction, **values: Any) -> None:
        if is_allowed is not None:
            try:
                allowed = is_allowed(interaction)
            except Exception as exc:  # noqa: BLE001 — fail closed, still answer in 3 s
                _LOG.warning("discord slash allowlist check failed (denying): %s", exc)
                allowed = False
            if not allowed:
                # refuse BEFORE deferring: a deferred (public) response cannot
                # be turned ephemeral afterwards
                await interaction.response.send_message(_NOT_ALLOWED, ephemeral=True)
                return
        await interaction.response.defer(thinking=True)
        args = [str(values[name]).strip() for name in names if values.get(name) is not None]
        text = " ".join(["/" + command.name, *[arg for arg in args if arg]])
        await on_invoke(interaction, text)

    # discord.py derives the options from the callback signature: give it one
    # keyword-only ``str`` parameter per declared Param (optional -> None).
    parameters = [
        inspect.Parameter(
            "interaction", inspect.Parameter.POSITIONAL_OR_KEYWORD,
            annotation=discord.Interaction,
        )
    ]
    for param in command.params:
        parameters.append(
            inspect.Parameter(
                param.name,
                inspect.Parameter.KEYWORD_ONLY,
                annotation=str if param.required else str | None,
                default=inspect.Parameter.empty if param.required else None,
            )
        )
    callback.__signature__ = inspect.Signature(parameters)  # type: ignore[attr-defined]
    callback.__discord_app_commands_param_description__ = {  # type: ignore[attr-defined]
        param.name: _description(param.description) for param in command.params
    }
    return app_commands.Command(
        name=command.name, description=_description(command.summary), callback=callback
    )


def build_tree(
    client: discord.Client,
    registry: CommandRegistry,
    on_invoke: OnInvoke,
    *,
    is_allowed: IsAllowed | None = None,
) -> app_commands.CommandTree:
    """A :class:`CommandTree` on ``client`` holding the registry's Discord
    commands. ``on_invoke(interaction, "/<name> <args>")`` runs after the
    defer; ``is_allowed(interaction)`` False (or raising) -> ephemeral
    refusal, no defer."""
    tree = app_commands.CommandTree(client)
    for command in registry.commands_for("discord"):
        tree.add_command(_make_command(command, on_invoke, is_allowed))
    return tree


def sync_enabled() -> bool:
    """``BOB_HARNESS_DISCORD_SYNC_COMMANDS``: default true; false/0/no disable."""
    raw = os.environ.get(SYNC_ENV)
    return raw is None or raw.strip().lower() not in _FALSE_VALUES


class SlashSync:
    """Global bulk-overwrite of the app commands, once per process."""

    def __init__(self, tree: Any, *, log: logging.Logger) -> None:
        self._tree = tree
        self._log = log
        self._done = False

    async def on_ready(self) -> None:
        if self._done:
            return  # reconnects re-fire on_ready; one sync per process
        self._done = True
        if not sync_enabled():
            self._log.info("discord slash command sync skipped (%s=false)", SYNC_ENV)
            return
        try:
            synced = await self._tree.sync()
        except Exception as exc:  # noqa: BLE001 — never fatal: text commands still work
            self._log.warning("discord slash command sync failed: %s", exc)
            return
        names = ", ".join(sorted(str(getattr(command, "name", "?")) for command in synced))
        self._log.info("discord slash commands synced: %s", names)
