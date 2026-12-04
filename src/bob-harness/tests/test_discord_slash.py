"""Discord application (slash) commands built from the harness registry (UI2b).

The tree is built over a REAL ``discord.Client`` that is never started (no
login, no gateway, no HTTP): ``CommandTree`` only needs the client object.
``sync`` is exercised against a fake tree only — tests never talk to Discord.
"""

from __future__ import annotations

import logging

import discord
import pytest
from discord import app_commands

from bob_harness.commands import (
    CommandContext,
    CommandRegistry,
    CommandResult,
    Param,
    default_registry,
)
from bob_harness.gateway.discord_slash import SlashSync, build_tree, sync_enabled
from tests.mocks.discord_fakes import FakeChannel, FakeInteraction, FakeUser


def _client() -> discord.Client:
    return discord.Client(intents=discord.Intents.none())  # never started


class _Recorder:
    def __init__(self) -> None:
        self.calls: list[tuple[object, str, int]] = []

    async def __call__(self, interaction: FakeInteraction, text: str) -> None:
        # remember how many defers had happened when the harness got the call
        self.calls.append((interaction, text, len(interaction.response.deferred)))


def _commands(tree: app_commands.CommandTree) -> dict[str, app_commands.Command]:
    return {command.name: command for command in tree.get_commands()}


def test_tree_registers_exactly_the_discord_commands() -> None:
    registry = default_registry()
    tree = build_tree(_client(), registry, _Recorder())
    commands = _commands(tree)
    assert set(commands) == {"help", "sessions", "session", "new", "clear", "status", "stop"}
    summaries = {command.name: command.summary for command in registry.commands_for("discord")}
    for name, command in commands.items():
        assert command.description == summaries[name]
    (option,) = commands["session"].parameters
    assert option.name == "id"
    assert option.description == "session id (8 chars, see /sessions)"
    assert option.required is True
    assert option.type is discord.AppCommandOptionType.string
    for name in ("help", "sessions", "new", "status", "stop"):
        assert commands[name].parameters == []
    (target,) = commands["clear"].parameters  # task 26: optional id-or-status
    assert target.name == "target" and target.required is False
    assert target.type is discord.AppCommandOptionType.string
    # the payload tree.sync() would send serializes (no HTTP here)
    payload = {command.name: command.to_dict(tree) for command in tree.get_commands()}
    assert payload["session"]["options"] == [
        {"type": 3, "name": "id", "description": "session id (8 chars, see /sessions)",
         "required": True}
    ]


def test_session_payload_pins_the_signature_trick() -> None:
    """Guards the ``__signature__`` / private param-description attribute
    trick in ``_make_command``: if discord.py stops honouring it, the synced
    payload loses the ``id`` option (offline client, no HTTP)."""
    tree = build_tree(
        discord.Client(intents=discord.Intents.none()), default_registry(), _Recorder()
    )
    assert {command.name for command in tree.get_commands()} == {
        "help", "sessions", "session", "new", "clear", "status", "stop"
    }
    session = tree.get_command("session")
    assert session is not None
    assert session.to_dict(tree)["options"] == [
        {
            "type": 3,
            "name": "id",
            "description": "session id (8 chars, see /sessions)",
            "required": True,
        }
    ]


def test_tree_skips_commands_not_on_discord_and_caps_descriptions() -> None:
    registry = CommandRegistry()

    async def handler(context: CommandContext, args: str) -> CommandResult:
        return CommandResult(text="x")

    registry.register("termonly", handler, usage="/termonly", summary="t",
                      surfaces=frozenset({"terminal"}))
    registry.register("webonly", handler, usage="/webonly", summary="w",
                      surfaces=frozenset({"web"}))
    registry.register("wordy", handler, usage="/wordy [a]", summary="s" * 300,
                      params=(Param("a", "optional thing", False),))
    commands = _commands(build_tree(_client(), registry, _Recorder()))
    assert set(commands) == {"wordy"}
    assert len(commands["wordy"].description) <= 100
    (option,) = commands["wordy"].parameters
    assert option.name == "a" and option.required is False


async def test_callback_defers_then_invokes_with_command_text() -> None:
    recorder = _Recorder()
    commands = _commands(build_tree(_client(), default_registry(), recorder))
    interaction = FakeInteraction(FakeUser(5101), FakeChannel(5100))
    await commands["session"].callback(interaction, id="ABCD2345")
    assert interaction.response.deferred == [{"thinking": True, "ephemeral": False}]
    assert recorder.calls == [(interaction, "/session ABCD2345", 1)]

    plain = FakeInteraction(FakeUser(5101), FakeChannel(5100))
    await commands["sessions"].callback(plain)
    assert recorder.calls[-1] == (plain, "/sessions", 1)


async def test_clear_has_optional_target_option() -> None:
    """Task 26: /clear's ``target`` is an optional string; omitted -> ``/clear``
    (the current session), given -> ``/clear <target>``."""
    recorder = _Recorder()
    tree = build_tree(_client(), default_registry(), recorder)
    clear = tree.get_command("clear")
    assert clear is not None
    (option,) = clear.to_dict(tree)["options"]
    assert option["type"] == 3 and option["name"] == "target"
    assert option.get("required", False) is False
    bare = FakeInteraction(FakeUser(5101), FakeChannel(5100))
    await clear.callback(bare, target=None)
    assert recorder.calls[-1] == (bare, "/clear", 1)
    given = FakeInteraction(FakeUser(5101), FakeChannel(5100))
    await clear.callback(given, target="ABCD2345")
    assert recorder.calls[-1] == (given, "/clear ABCD2345", 1)


async def test_callback_optional_param_omitted() -> None:
    registry = CommandRegistry()

    async def handler(context: CommandContext, args: str) -> CommandResult:
        return CommandResult(text="x")

    registry.register("opt", handler, usage="/opt [a]", summary="o",
                      params=(Param("a", "optional", False),))
    recorder = _Recorder()
    commands = _commands(build_tree(_client(), registry, recorder))
    interaction = FakeInteraction(FakeUser(1), FakeChannel(2))
    await commands["opt"].callback(interaction, a=None)
    assert recorder.calls[-1][1] == "/opt"


async def test_callback_refuses_disallowed_user_ephemerally_before_defer() -> None:
    recorder = _Recorder()
    commands = _commands(
        build_tree(_client(), default_registry(), recorder, is_allowed=lambda _i: False)
    )
    interaction = FakeInteraction(FakeUser(9999), FakeChannel(5100))
    await commands["sessions"].callback(interaction)
    assert interaction.response.deferred == []
    assert interaction.response.messages == [("not allowed", True)]
    assert recorder.calls == []


async def test_callback_allowlist_error_is_denied_ephemerally(
    caplog: pytest.LogCaptureFixture,
) -> None:
    def broken(_interaction: object) -> bool:
        raise RuntimeError("allowlist exploded")

    recorder = _Recorder()
    commands = _commands(build_tree(_client(), default_registry(), recorder, is_allowed=broken))
    interaction = FakeInteraction(FakeUser(5101), FakeChannel(5100))
    with caplog.at_level(logging.WARNING, logger="bob_harness.gateway.discord"):
        await commands["sessions"].callback(interaction)
    assert interaction.response.deferred == []
    assert interaction.response.messages == [("not allowed", True)]
    assert recorder.calls == []
    assert any("allowlist exploded" in record.getMessage() for record in caplog.records)


# ----------------------------------------------------------------------
# sync: once per process, kill switch, never fatal (fake tree only)
# ----------------------------------------------------------------------
class _FakeTree:
    def __init__(self, *, fail: bool = False) -> None:
        self.syncs = 0
        self.fail = fail

    async def sync(self) -> list[object]:
        self.syncs += 1
        if self.fail:
            raise RuntimeError("HTTP 500 from discord")

        class _Cmd:
            def __init__(self, name: str) -> None:
                self.name = name

        return [_Cmd(name) for name in ("status", "help", "session", "new", "clear", "sessions")]


async def test_sync_runs_once_on_first_ready(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.delenv("BOB_HARNESS_DISCORD_SYNC_COMMANDS", raising=False)
    tree = _FakeTree()
    syncer = SlashSync(tree, log=logging.getLogger("test.slash"))
    with caplog.at_level(logging.INFO, logger="test.slash"):
        await syncer.on_ready()
        await syncer.on_ready()  # reconnect: no second sync
    assert tree.syncs == 1
    assert any(
        record.getMessage() == (
            "discord slash commands synced: clear, help, new, session, sessions, status"
        )
        for record in caplog.records
    )


@pytest.mark.parametrize("value", ["false", "0", "no", "FALSE", " No "])
async def test_sync_kill_switch(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, value: str
) -> None:
    monkeypatch.setenv("BOB_HARNESS_DISCORD_SYNC_COMMANDS", value)
    assert sync_enabled() is False
    tree = _FakeTree()
    with caplog.at_level(logging.INFO, logger="test.slash"):
        await SlashSync(tree, log=logging.getLogger("test.slash")).on_ready()
    assert tree.syncs == 0
    assert any("sync skipped" in record.getMessage() for record in caplog.records)


@pytest.mark.parametrize("value", [None, "", "true", "1", "yes"])
def test_sync_enabled_by_default(monkeypatch: pytest.MonkeyPatch, value: str | None) -> None:
    if value is None:
        monkeypatch.delenv("BOB_HARNESS_DISCORD_SYNC_COMMANDS", raising=False)
    else:
        monkeypatch.setenv("BOB_HARNESS_DISCORD_SYNC_COMMANDS", value)
    assert sync_enabled() is True


async def test_sync_failure_is_logged_not_fatal(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.delenv("BOB_HARNESS_DISCORD_SYNC_COMMANDS", raising=False)
    tree = _FakeTree(fail=True)
    with caplog.at_level(logging.WARNING, logger="test.slash"):
        await SlashSync(tree, log=logging.getLogger("test.slash")).on_ready()
    assert tree.syncs == 1
    assert any(
        "discord slash command sync failed" in record.getMessage() for record in caplog.records
    )
