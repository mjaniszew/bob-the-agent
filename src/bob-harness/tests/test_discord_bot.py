"""Discord bot adapter tests (plan phase R7, TEST_PLAN row 14 parity) — the
parity path driven entirely through the zero-network fakes (no gateway, no
LLM, no disk network I/O): allowlist matrix (R-6), /new (thread + fallback +
busy: fresh session, running one untouched), /status (disk-built, honest), gate answers (bus publish IS the
contract), edit-in-place coalescing, >1900-char final chunking, failed finals
("[run failed] ..." parity row 9) and the Q4 home-channel notices. The spawn
disabled paths run without touching the real ``import discord`` (the real
client path is a smoke-test duty, not unit-tested here)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from bob_harness.adapters.base import RunSpec, StreamEvent
from bob_harness.bus import Bus
from bob_harness.commands import CommandContext, CommandRegistry, CommandResult
from bob_harness.config import HarnessConfig
from bob_harness.gateway.discord_bot import DiscordBot, spawn_bot
from bob_harness.persist import read_jsonl
from bob_harness.router import RouterBrain
from bob_harness.session_manager import SessionManager
from tests.mocks.discord_fakes import (
    FakeBotClient,
    FakeInteraction,
    FakeMember,
    FakeRole,
    FakeUser,
    make_message,
)
from tests.mocks.router_model import make_fake_model


class ScriptedAdapter:
    """Gateway-parity scripted adapter (local copy — tests stay independent
    of ``tests.test_gateway_app``): replays fixed StreamEvents, one per
    ``delay_s`` seconds, recording the RunSpecs it received."""

    def __init__(self, events: list[StreamEvent], delay_s: float = 0.15) -> None:
        self._events = list(events)
        self._delay_s = delay_s
        self.specs: list[RunSpec] = []

    async def run(self, spec: RunSpec) -> AsyncIterator[StreamEvent]:
        self.specs.append(spec)
        for event in self._events:
            if self._delay_s:
                await asyncio.sleep(self._delay_s)
            yield event


class GatedAdapter:
    """Event-gated adapter (no timing): each run yields one milestone
    ``[status]`` line, signals ``entered(i)``, waits until the test calls
    ``release(i)``, then a final ``done <i>``. ``closed`` records every run
    whose generator was closed (stand-in for the process-group kill)."""

    STATUS = "[status] phase plan started"

    def __init__(self) -> None:
        self.specs: list[RunSpec] = []
        self.closed: list[int] = []
        self._gates: dict[int, asyncio.Event] = {}
        self._entered: dict[int, asyncio.Event] = {}

    @staticmethod
    def _event(table: dict[int, asyncio.Event], index: int) -> asyncio.Event:
        return table.setdefault(index, asyncio.Event())

    def release(self, index: int = 0) -> None:
        self._event(self._gates, index).set()

    async def entered(self, index: int = 0) -> None:
        await asyncio.wait_for(self._event(self._entered, index).wait(), 5)

    async def run(self, spec: RunSpec) -> AsyncIterator[StreamEvent]:
        index = len(self.specs)
        self.specs.append(spec)
        try:
            yield StreamEvent(kind="system", text=self.STATUS)
            self._event(self._entered, index).set()
            await self._event(self._gates, index).wait()
            yield StreamEvent(kind="final", final_text=f"done {index}")
        finally:
            self.closed.append(index)


def transcript_records(cfg: HarnessConfig, session_id: str) -> list[dict]:
    return read_jsonl(
        Path(cfg.storage.data_dir) / "sessions" / session_id / "transcript.jsonl"
    )


def session_dir_count(manager: SessionManager) -> int:
    root = manager.sessions_root
    if not root.is_dir():
        return 0
    return sum(1 for entry in root.iterdir() if entry.is_dir())


def drain_probe(queue: asyncio.Queue) -> list[tuple[str, dict]]:
    items: list[tuple[str, dict]] = []
    while not queue.empty():
        items.append(queue.get_nowait())
    return items


async def settle(chunk_ms: float, *, margin_s: float = 0.03) -> None:
    """Deterministic drain: pump ticks, then one real wait longer than the
    coalescing window so every pending edit task has fired."""
    for _ in range(4):
        await asyncio.sleep(0)
    await asyncio.sleep(chunk_ms / 1000 + margin_s)


async def _make_bot(
    cfg: HarnessConfig,
    monkeypatch: pytest.MonkeyPatch,
    events: list[StreamEvent] | None = None,
    *,
    outputs: list | None = None,
    users: str | None = None,
    roles: str | None = None,
    home: str | None = None,
    chunk_ms: float = 1.0,
    allow_threads: bool = True,
    delay_s: float = 0.15,
    guild_channel_id: int = 5100,
    commands: CommandRegistry | None = None,
    adapter: object | None = None,
) -> tuple[DiscordBot, Bus, SessionManager, ScriptedAdapter, FakeBotClient]:
    """Fresh bot over the R-3 seams: fake router model + scripted adapter +
    FakeBotClient (six-method shim). cfg.discord is model_copy'd per test;
    env allowlist vars are set per ``users``/``roles`` (None -> cleared)."""
    for name in ("DISCORD_ALLOWED_USERS", "DISCORD_ALLOWED_ROLES"):
        monkeypatch.delenv(name, raising=False)
    if users is not None:
        monkeypatch.setenv("DISCORD_ALLOWED_USERS", users)
    if roles is not None:
        monkeypatch.setenv("DISCORD_ALLOWED_ROLES", roles)
    updates: dict = {"chunk_ms": chunk_ms}
    if home is not None:
        updates["home_channel_id"] = home
    discord = cfg.discord.model_copy(update=updates)
    cfg = cfg.model_copy(update={"discord": discord})
    bus = Bus()
    manager = SessionManager(cfg, bus=bus)
    brain = RouterBrain(cfg, model=make_fake_model(outputs or [
        {"agent": "opencode", "task_title": "discord turn"}
    ]))
    adapter = adapter if adapter is not None else ScriptedAdapter(
        events
        if events is not None
        else [
            StreamEvent(kind="chunk", text="a"),
            StreamEvent(kind="chunk", text="b"),
            StreamEvent(kind="final", final_text="done"),
        ],
        delay_s=delay_s,
    )
    client = FakeBotClient()
    guild = client.text_channel(guild_channel_id)
    guild.allow_threads = allow_threads
    bot = DiscordBot(cfg, bus, manager, client=client, brain=brain, adapters={
        "opencode": adapter,
        "hermes": adapter,
    }, commands=commands)
    await bot.start()
    return bot, bus, manager, adapter, client


async def test_spawn_disabled_without_token(
    cfg: HarnessConfig, caplog: pytest.LogCaptureFixture
) -> None:
    bus = Bus()
    manager = SessionManager(cfg, bus=bus)
    with caplog.at_level(logging.INFO):
        assert await spawn_bot(cfg, bus, manager) is None
        assert any("discord bot disabled" in record.getMessage() for record in caplog.records)
        discord_off = cfg.discord.model_copy(update={"enabled": False})
        cfg_off = cfg.model_copy(update={"discord": discord_off})
        caplog.clear()
        assert await spawn_bot(cfg_off, bus, manager) is None
    assert any("discord bot disabled" in record.getMessage() for record in caplog.records)


async def test_allowlist_matrix(
    cfg: HarnessConfig,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    bot, bus, manager, adapter, client = await _make_bot(
        cfg, monkeypatch, users="1234", roles="707"
    )
    with caplog.at_level(logging.INFO, logger="bob_harness.gateway.discord"):
        chan = client.text_channel(501)
        allowed = make_message(
            client,
            "build the widget",
            channel=chan,
            user=FakeMember(1234, roles=[FakeRole(88)]),
        )
        async with bus.subscriber("probe-allowed") as queue:
            await bot.on_message(allowed)
            assert session_dir_count(manager) == 1
            session = await manager.get_or_create(channel_handle=f"discord:{chan.id}")
            records = transcript_records(cfg, session.id)
            assert any(
                record["kind"] == "user" and record["data"]["text"] == "build the widget"
                for record in records
            )
            assert any(
                topic == "reply.chunk" for topic, _payload in drain_probe(queue)
            )
        await bot.wait_turns()  # the allowed turn drains before the probe swaps

        async with bus.subscriber("probe-denied") as queue:
            denied = make_message(
                client, "sneaky", channel=chan, user=FakeUser(9999, "mallory")
            )
            sent_before = len(client.sent)
            runs_before = len(adapter.specs)
            await bot.on_message(denied)
            assert session_dir_count(manager) == 1  # no session created
            assert drain_probe(queue) == []  # no bus emission at all
            assert len(client.sent) == sent_before  # silent: no reply, no ack
            assert len(adapter.specs) == runs_before  # no adapter run

            # role-only member (user not in the users list, roles member match)
            role_chan = client.text_channel(502)
            role_msg = make_message(
                client,
                "role path",
                channel=role_chan,
                user=FakeMember(4242, roles=[FakeRole(707)], name="roles-only"),
            )
            await bot.on_message(role_msg)
            assert session_dir_count(manager) == 2
            await bot.wait_turns()
            assert any(
                topic == "reply.chunk" for topic, _payload in drain_probe(queue)
            )

            # DM (member None) with a role allowlist configured -> honest denial
            dm = client.dm(8801)
            dm_msg = make_message(client, "dm hello", channel=dm, user=FakeUser(4242))
            sent_before = len(client.sent)
            await bot.on_message(dm_msg)
            assert session_dir_count(manager) == 2
            assert len(client.sent) == sent_before
            assert any(
                "user-id allowlist only" in record.getMessage()
                for record in caplog.records
                if record.name == "bob_harness.gateway.discord"
            )


async def test_role_allowlist_uses_guild_author_roles(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A real discord.Message has no ``.member``: in a guild the AUTHOR is the
    Member carrying ``.roles``; in a DM the author is a role-less User, so
    only the user-id allowlist can admit it."""
    bot, _bus, manager, _adapter, client = await _make_bot(
        cfg, monkeypatch, users="1234", roles="707", delay_s=0.0
    )
    chan = client.text_channel(503)
    role_author = FakeMember(4242, roles=[FakeRole(707)], name="roles-only")
    guild_msg = make_message(client, "role text", channel=chan, user=role_author)
    assert not hasattr(guild_msg, "member")
    assert bot.is_allowed(guild_msg) is True
    await bot.on_message(guild_msg)
    await bot.wait_turns()
    assert session_dir_count(manager) == 1

    wrong_role = make_message(
        client, "nope", channel=chan, user=FakeMember(4243, roles=[FakeRole(1)])
    )
    assert bot.is_allowed(wrong_role) is False

    dm_by_id = make_message(client, "dm ok", channel=client.dm(1234), user=FakeUser(1234))
    assert bot.is_allowed(dm_by_id) is True
    dm_other = make_message(client, "dm no", channel=client.dm(4242), user=FakeUser(4242))
    assert bot.is_allowed(dm_other) is False


async def test_allowlist_empty_allows_all(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    bot, _bus, manager, _adapter, client = await _make_bot(cfg, monkeypatch)
    dm = client.dm(6600)
    chan = client.text_channel(6601)
    dm_msg = make_message(client, "dm hello", channel=dm, user=FakeUser(6602))
    guild_msg = make_message(
        client, "guild hello", channel=chan, user=FakeMember(6603, roles=[FakeRole(1)]),
    )
    await bot.on_message(dm_msg)
    await bot.on_message(guild_msg)
    assert session_dir_count(manager) == 2
    await bot.wait_turns()


async def _guild_turn(bot: DiscordBot, client: FakeBotClient, cid: int, uid: int, text: str):
    """Send one guild message through the allow-all path and return the session."""
    message = make_message(
        client, text, channel=client.channels[cid], user=FakeMember(uid, roles=[]),
    )
    await bot.on_message(message)
    await bot.wait_turns()
    await settle(getattr(bot._cfg.discord, "chunk_ms", 1.0))
    return await bot._manager.get_or_create(channel_handle=f"discord:{cid}")


async def test_dm_turn_roundtrip(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    bot, _bus, manager, _adapter, client = await _make_bot(cfg, monkeypatch, chunk_ms=1.0)
    dm = client.dm(8800)
    dm_msg = make_message(client, "hello there", channel=dm, user=FakeUser(8801, "kevin"))
    await bot.on_message(dm_msg)
    session = await manager.get_or_create(channel_handle=f"discord:{dm.id}")
    assert session.channel == f"discord:{dm.id}"
    await bot.wait_turns()
    await settle(0.001)
    records = transcript_records(cfg, session.id)
    final_records = [record for record in records if record.get("kind") == "agent_final"]
    assert final_records and final_records[-1]["data"]["text"] == "done"
    sends = client.sent_to[dm.id]
    # Discord shows a short placeholder (never the raw route line / chunks)
    # that the final edits in place into the response.
    assert sends == ["-# ⏳ working on: discord turn"]
    assert client.edits and client.edits[-1][1] == "done"
    shown = sends + [edit[1] for edit in client.edits]
    assert not any("[routed to" in text for text in shown)


async def test_new_thread_and_session(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    bot, _bus, manager, _adapter, client = await _make_bot(cfg, monkeypatch, chunk_ms=1.0)
    chan = client.text_channel(5200)
    session_a = await _guild_turn(bot, client, 5200, 5201, "first")
    assert session_a.state == "idle"
    await _guild_turn(bot, client, 5200, 5201, "hello again")
    await bot.on_message(make_message(client, "/new", channel=chan, user=FakeUser(5201)))
    assert client.channels[5200].threads_created and len(client.channels[5200].threads_created) == 1
    thread = client.channels[5200].threads_created[0]
    assert "🆕 conversation started" in client.sent_to[thread.id]
    session_b = await manager.get_or_create(channel_handle=f"discord:{thread.id}")
    assert session_b.id != session_a.id
    assert session_b.channel == f"discord:{thread.id}"
    archived = await manager.get_or_create(session_a.id)
    assert archived.archived is True
    records = transcript_records(cfg, session_a.id)
    assert records[-1]["kind"] == "state_change" and records[-1]["state"] == "archived"
    bot_records = transcript_records(cfg, session_b.id)
    assert any(
        record["kind"] == "note" and record["data"]["prior"] == session_a.id
        for record in bot_records
    )


async def test_new_falls_back_without_threads(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    bot, _bus, manager, _adapter, client = await _make_bot(
        cfg, monkeypatch, chunk_ms=1.0, allow_threads=False
    )
    chan = client.channels[5100]
    assert chan.allow_threads is False
    session_a = await _guild_turn(bot, client, 5100, 5101, "first")
    await bot.on_message(make_message(client, "/new", channel=chan, user=FakeUser(5101)))
    assert chan.threads_created == []  # no thread support on this channel
    assert client.sent_to[chan.id][-1] == "🆕 conversation started"
    session_b = await manager.get_or_create(channel_handle=f"discord:{chan.id}")
    assert session_b.id != session_a.id
    assert session_b.channel == f"discord:{chan.id}"
    archived = await manager.get_or_create(session_a.id)
    assert archived.archived is True


async def test_new_message_reports_session_resolve_error(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    bot, _bus, manager, adapter, client = await _make_bot(cfg, monkeypatch, delay_s=0.0)
    chan = client.channels[5100]

    async def broken(*_args: object, **_kwargs: object) -> None:
        raise ValueError("handle bound to an archived session")

    monkeypatch.setattr(manager, "get_or_create", broken)
    await bot.on_message(make_message(client, "/new", channel=chan, user=FakeUser(5101)))
    assert client.sent_to[chan.id] == ["command failed: handle bound to an archived session"]
    assert chan.threads_created == [] and adapter.specs == []


async def test_new_while_busy_starts_fresh_without_archiving(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    bot, _bus, manager, _adapter, client = await _make_bot(cfg, monkeypatch, chunk_ms=1.0)
    chan = client.channels[5100]
    session = await _guild_turn(bot, client, 5100, 5101, "start work")
    await manager.move(session, "routing")  # simulate a busy turn
    await manager.move(session, "agent_running")
    await bot.on_message(make_message(client, "/new", channel=chan, user=FakeUser(5101)))
    await settle(0.001)
    assert len(chan.threads_created) == 1
    thread = chan.threads_created[0]
    assert "🆕 conversation started" in client.sent_to[thread.id]
    old = await manager.get_or_create(session.id)
    assert old.archived is False and old.state == "agent_running"
    fresh = manager.find_by_channel(f"discord:{thread.id}")
    assert fresh is not None and fresh.id != session.id
    assert bot._session_channels[session.id] == chan.id  # output stays in the channel
    assert bot._session_channels[fresh.id] == thread.id
    notes = [r for r in transcript_records(cfg, fresh.id) if r.get("kind") == "note"]
    assert notes and notes[-1]["data"]["prior"] == session.id


async def test_new_while_busy_without_threads_rebinds_same_channel(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R6: the fallback must not resolve the channel's (busy) session again."""
    bot, _bus, manager, _adapter, client = await _make_bot(
        cfg, monkeypatch, chunk_ms=1.0, allow_threads=False
    )
    chan = client.channels[5100]
    session = await _guild_turn(bot, client, 5100, 5101, "start work")
    await manager.move(session, "routing")
    await manager.move(session, "agent_running")
    await bot.on_message(make_message(client, "/new", channel=chan, user=FakeUser(5101)))
    assert client.sent_to[chan.id][-1] == "🆕 conversation started"
    fresh = manager.find_by_channel(f"discord:{chan.id}")
    assert fresh is not None and fresh.id != session.id
    old = await manager.get_or_create(session.id)
    assert old.archived is False and old.state == "agent_running"
    assert old.channel is None
    assert bot._session_channels[session.id] == chan.id
    assert bot._session_channels[fresh.id] == chan.id


async def test_status_command(cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch) -> None:
    bot, _bus, _manager, adapter, client = await _make_bot(cfg, monkeypatch, chunk_ms=1.0)
    chan = client.channels[5100]
    first = await _guild_turn(bot, client, 5100, 5101, "first")
    dm = client.dm(5103)
    await bot.on_message(
        make_message(client, "second conversation", channel=dm, user=FakeUser(5104))
    )
    await bot.wait_turns()
    await settle(0.001)
    first.archive()  # one archived + one live == two session dirs
    assert first.archived is True
    runs_before = len(adapter.specs)
    await bot.on_message(make_message(client, "/status", channel=chan, user=FakeUser(5101)))
    await settle(0.001)
    reply = client.sent_to[chan.id][-1]
    assert "harness status" in reply
    assert "sessions: 2" in reply
    assert "scheduled jobs: 0" in reply or "no scheduled jobs" in reply
    assert len(adapter.specs) == runs_before  # /status never routes (no LLM call)


async def test_gate_answer_parses_and_publishes(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    bot, bus, _manager, adapter, client = await _make_bot(cfg, monkeypatch, chunk_ms=1.0)
    chan = client.channels[5100]
    queue = bus.subscriber("probe9")
    async with queue as events_queue:
        answer = make_message(
            client, "answer TAB12 fix the flaky login test", channel=chan,
            user=FakeUser(5101),
        )
        await bot.on_message(answer)
        await settle(0.001)
        events = drain_probe(events_queue)
        gate = [payload for topic, payload in events if topic == "gate.answered"]
        assert len(gate) == 1
        assert gate[0]["task_id"] == "TAB12"
        assert gate[0]["answer"] == "fix the flaky login test"
        assert gate[0]["channel"] == str(chan.id)
        assert client.sent_to[chan.id] == ["✓ answer recorded for TAB12"]
        assert adapter.specs == []  # no adapter run on the gate path
        # negative: not a gate answer -> normal chat turn
        before = len(adapter.specs)
        chat = make_message(
            client, "answer this question without an id", channel=chan,
            user=FakeUser(5101),
        )
        await bot.on_message(chat)
        await bot.wait_turns()
        await settle(0.001)
        assert not any(
            topic == "gate.answered" for topic, _payload in drain_probe(events_queue)
        )
        assert len(adapter.specs) == before + 1


async def test_edit_in_place_coalescing(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """chunk_ms=40 with the real clock (spec's deterministic coalescing test):
    6 rapid handle_chunk calls fire as three same-tick bursts 60ms apart. The
    stream is shown as ONE placeholder message (never the raw chunks, never an
    edit per chunk); the final edits that same message into the reply."""
    bot, _bus, _manager, _adapter, client = await _make_bot(
        cfg, monkeypatch, chunk_ms=40.0
    )
    chan = client.channels[5100]
    sid = "AAAA2222"
    bot._session_channels[sid] = chan.id

    async def burst(index: int) -> None:
        await asyncio.sleep(0.06 * index)
        await asyncio.gather(
            bot.handle_chunk(sid, f"t{2 * index}"),
            bot.handle_chunk(sid, f"t{2 * index + 1}"),
        )

    await asyncio.gather(*(burst(index) for index in range(3)))
    await asyncio.sleep(0.15)
    assert client.sent_to[chan.id] == ["-# ⏳ working…"]  # one placeholder send
    assert client.edits == []  # unchanged placeholder: no edit per chunk
    placeholder_msg = bot._stream[sid].message
    await bot.handle_final(sid, "FINAL", failed=False)
    await settle(0.001)
    assert client.edits == [(placeholder_msg, "FINAL")]


async def test_final_chunking_max_1900(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    long_text = "x" * 4200
    bot, _bus, manager, _adapter, client = await _make_bot(
        cfg,
        monkeypatch,
        events=[
            StreamEvent(kind="chunk", text="a"),
            StreamEvent(kind="final", final_text=long_text),
        ],
        chunk_ms=1.0,
    )
    dm = client.dm(9500)
    await bot.on_message(make_message(client, "go long", channel=dm, user=FakeUser(9501)))
    session = await manager.get_or_create(channel_handle=f"discord:{dm.id}")
    await bot.wait_turns()
    await settle(0.001)
    sends = client.sent_to[dm.id]
    assert len(client.edits) >= 1 and len(client.edits[-1][1]) <= 1900
    remains = sends[1:]  # everything after the route line send
    assert all(len(piece) <= 1900 for piece in remains)
    assert "".join([client.edits[-1][1], *remains]) == long_text
    # final with NO prior chunks (direct handle_final): ceil(n / 1900) sends
    dm2 = client.dm(9600)
    bot._session_channels["BBBB2222"] = dm2.id
    await bot.handle_final("BBBB2222", long_text, failed=False)
    import math

    assert len(client.sent_to[dm2.id]) == math.ceil(len(long_text) / 1900)
    sid_rows = transcript_records(cfg, session.id)
    assert any(row.get("kind") == "agent_final" for row in sid_rows)


async def test_failed_final_honest(cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch) -> None:
    bot, _bus, manager, _adapter, client = await _make_bot(
        cfg,
        monkeypatch,
        events=[StreamEvent(kind="failed", error="boom")],
        chunk_ms=1.0,
    )
    chan = client.channels[5100]
    await bot.on_message(
        make_message(client, "break it", channel=chan, user=FakeMember(5101, roles=[]))
    )
    session = await manager.get_or_create(channel_handle=f"discord:{chan.id}")
    await bot.wait_turns()
    await settle(0.001)
    assert client.edits and client.edits[-1][1] == "⚠️ run failed: boom"
    records = transcript_records(cfg, session.id)
    final_rows = [row for row in records if row.get("kind") == "agent_final"]
    assert final_rows and final_rows[-1]["data"]["text"].startswith("[run failed] boom")


async def test_home_channel_notice(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _bot, bus, _manager, _adapter, client = await _make_bot(cfg, monkeypatch, chunk_ms=1.0)
    home = client.text_channel(6700)
    monkeypatch.setenv("BOB_HARNESS_DISCORD_HOME_CHANNEL", str(home.id))
    await bus.publish("gate.opened", {"task_id": "T9", "question": "need the prod URL?"})
    await bus.publish("task.state", {"task_id": "TA2", "old": "inbox", "new": "running"})
    await settle(0.001)
    assert client.sent_to[home.id] == [
        "⏸ task T9: need the prod URL?",
        "↻ task TA2: inbox → running",
    ]
    monkeypatch.delenv("BOB_HARNESS_DISCORD_HOME_CHANNEL")
    with caplog.at_level(logging.INFO, logger="bob_harness.gateway.discord"):
        await bus.publish("gate.notify", {"task_id": "T9", "question": "again?", "kind": "open"})
        await settle(0.001)
    assert any(
        "notice dropped (no home channel configured)" in record.message
        for record in caplog.records
        if record.name == "bob_harness.gateway.discord"
    )
    assert len(client.sent_to.get(home.id, [])) == 2  # no home-channel send after unset


# ----------------------------------------------------------------------
# Task 22: hermes profile + opencode workdir + inbound/denial logging
# ----------------------------------------------------------------------


async def test_chat_runspec_hermes_profile(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    bot, _bus, _manager, adapter, client = await _make_bot(
        cfg,
        monkeypatch,
        outputs=[{"agent": "hermes", "profile": "researcher", "task_title": "Research"}],
        delay_s=0.0,
    )
    await _guild_turn(bot, client, 5100, 5101, "deep research topic")
    assert adapter.specs and adapter.specs[0].profile == "researcher"


async def test_chat_runspec_hermes_profile_default(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    bot, _bus, _manager, adapter, client = await _make_bot(
        cfg, monkeypatch,
        outputs=[{"agent": "hermes", "task_title": "t"}],
        delay_s=0.0,
    )
    await _guild_turn(bot, client, 5100, 5101, "hello there")
    assert adapter.specs and adapter.specs[0].profile == "simple"


async def test_chat_runspec_opencode_workdir(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    bot, _bus, _manager, adapter, client = await _make_bot(cfg, monkeypatch, delay_s=0.0)
    await _guild_turn(bot, client, 5100, 5101, "fix this bug")
    assert adapter.specs, "opencode run never captured a RunSpec"
    workdir = adapter.specs[0].workdir
    assert workdir is not None
    assert workdir.startswith(cfg.agents.opencode.workdir_root + "/bob-harness-sessions/")


async def test_inbound_logged_at_info(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    bot, _bus, _manager, _adapter, client = await _make_bot(cfg, monkeypatch, delay_s=0.0)
    with caplog.at_level(logging.INFO, logger="bob_harness.gateway.discord"):
        await _guild_turn(bot, client, 5100, 5101, "hello there")
    assert any(
        "discord inbound" in record.getMessage() for record in caplog.records
    )


async def test_denial_logged_at_info(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    bot, _bus, _manager, _adapter, client = await _make_bot(
        cfg, monkeypatch, users="999", delay_s=0.0
    )
    message = make_message(
        client, "hello", channel=client.channels[5100],
        user=FakeMember(5101, roles=[]),
    )
    with caplog.at_level(logging.INFO, logger="bob_harness.gateway.discord"):
        await bot.on_message(message)
    assert any(
        "denied by allowlist" in record.getMessage() for record in caplog.records
    )


# ---------------------------------------------------------------------------
# Task: discord-bot-failing — production wiring never injects a brain.
# spawn_bot(cfg, bus, manager) (supervisor path) builds DiscordBot WITHOUT a
# brain; the bot must lazily build the real RouterBrain instead of crashing
# with "'NoneType' object has no attribute 'route_async'".
# ---------------------------------------------------------------------------


def _patch_lazy_wiring(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> tuple[list[tuple], ScriptedAdapter]:
    """Patch the two production seams the bot resolves on its own: the
    RouterBrain constructor (records calls, fake model) and the adapter
    registry (scripted adapter). Returns (brain_calls, adapter)."""
    import bob_harness.gateway.discord_bot as discord_bot_mod

    for name in ("DISCORD_ALLOWED_USERS", "DISCORD_ALLOWED_ROLES"):
        monkeypatch.delenv(name, raising=False)
    calls: list[tuple] = []

    def fake_brain(brain_cfg: HarnessConfig, *, bus: Bus | None = None) -> RouterBrain:
        calls.append((brain_cfg, bus))
        return RouterBrain(
            brain_cfg,
            bus=bus,
            model=make_fake_model([{"agent": "opencode", "task_title": "lazy turn"}] * 4),
        )

    adapter = ScriptedAdapter([StreamEvent(kind="final", final_text="lazy done")], delay_s=0.0)
    monkeypatch.setattr(discord_bot_mod, "RouterBrain", fake_brain)
    monkeypatch.setattr(discord_bot_mod, "registry_get", lambda agent, _cfg: adapter)
    return calls, adapter


async def test_spawn_bot_dm_turn_without_injected_brain(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls, adapter = _patch_lazy_wiring(cfg, monkeypatch)
    monkeypatch.setenv("DISCORD_BOT_TOKEN", "test-token")
    bus = Bus()
    manager = SessionManager(cfg, bus=bus)
    client = FakeBotClient()
    bot = await spawn_bot(cfg, bus, manager, client_factory=lambda: client)
    assert bot is not None
    dm = client.dm(9100)
    await bot.on_message(make_message(client, "hi bob", channel=dm, user=FakeUser(9101)))
    await bot.wait_turns()
    await settle(getattr(cfg.discord, "chunk_ms", 1.0))
    assert len(calls) == 1 and calls[0][1] is bus
    assert adapter.specs, "router output never reached an agent adapter"
    session = await manager.get_or_create(channel_handle=f"discord:{dm.id}")
    routed = [r for r in transcript_records(cfg, session.id) if r.get("kind") == "router"]
    assert routed and routed[-1]["data"]["task_title"] == "lazy turn"
    sends = client.sent_to[dm.id]
    shown = sends + [edit[1] for edit in client.edits]
    assert any("lazy done" in text for text in shown), "agent output not sent back to the DM"


async def test_guild_turn_without_injected_brain_replies_in_channel(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls, _adapter = _patch_lazy_wiring(cfg, monkeypatch)
    bus = Bus()
    manager = SessionManager(cfg, bus=bus)
    client = FakeBotClient()
    client.text_channel(5200)
    bot = DiscordBot(cfg, bus, manager, client=client)
    await bot.start()
    session = await _guild_turn(bot, client, 5200, 9201, "first")
    await _guild_turn(bot, client, 5200, 9201, "second")
    assert len(calls) == 1, "RouterBrain must be built once and cached"
    records = transcript_records(cfg, session.id)
    assert sum(1 for record in records if record.get("kind") == "agent_final") == 2
    shown = client.sent_to[5200] + [edit[1] for edit in client.edits]
    assert any("lazy done" in text for text in shown)


async def test_spawn_bot_forwards_injected_brain(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls, _adapter = _patch_lazy_wiring(cfg, monkeypatch)
    monkeypatch.setenv("DISCORD_BOT_TOKEN", "test-token")
    bus = Bus()
    manager = SessionManager(cfg, bus=bus)
    client = FakeBotClient()
    injected = RouterBrain(
        cfg, model=make_fake_model([{"agent": "opencode", "task_title": "injected turn"}])
    )
    bot = await spawn_bot(cfg, bus, manager, client_factory=lambda: client, brain=injected)
    assert bot is not None
    dm = client.dm(9300)
    await bot.on_message(make_message(client, "hey", channel=dm, user=FakeUser(9301)))
    await bot.wait_turns()
    await settle(getattr(cfg.discord, "chunk_ms", 1.0))
    assert calls == [], "an injected brain must be used verbatim"
    session = await manager.get_or_create(channel_handle=f"discord:{dm.id}")
    routed = [r for r in transcript_records(cfg, session.id) if r.get("kind") == "router"]
    assert routed and routed[-1]["data"]["task_title"] == "injected turn"
    assert "lazy done" in client.sent_to[dm.id]


async def test_stream_preview_capped_to_discord_limit(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A streamed buffer past Discord's 2000-char ceiling must never be sent or
    edited verbatim (live: 400 Invalid Form Body, the stream then died). The
    preview is a short placeholder no matter how much streams in; the full
    reply arrives via handle_final's splitter."""
    bot, _bus, _manager, _adapter, client = await _make_bot(cfg, monkeypatch, chunk_ms=1.0)
    chan = client.channels[5100]
    sid = "CCCC3333"
    bot._session_channels[sid] = chan.id
    await bot.handle_chunk(sid, "a" * 1500)
    await asyncio.sleep(0.02)
    await bot.handle_chunk(sid, "b" * 1500 + "END")
    await asyncio.sleep(0.02)
    shown = client.sent_to[chan.id] + [edit[1] for edit in client.edits]
    assert shown, "stream never reached the channel"
    assert shown == ["-# ⏳ working…"]
    assert sid in bot._stream, "stream must stay alive (no failed edit)"


# ----------------------------------------------------------------------
# UI2 Task 2.6: harness command layer on Discord + /session channel rebinding
# ----------------------------------------------------------------------


async def _web_session(manager: SessionManager, *, title: str = "Web chat") -> object:
    """A finished web-origin session (idle, one hermes ref) to resume from Discord."""
    session = await manager.get_or_create(title=title)
    await session.append_event("user", {"text": "hi bob", "source": "web"})
    await manager.move(session, "routing")
    await manager.move(session, "agent_running")
    await manager.move(session, "relaying")
    await manager.move(session, "idle")
    await session.set_agent_ref("hermes:simple", "hermes-ref-web-1")
    return session


async def test_sessions_command_lists_without_routing(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    bot, _bus, manager, adapter, client = await _make_bot(cfg, monkeypatch, users="5101", delay_s=0.0)
    chan = client.channels[5100]
    await _web_session(manager)
    await bot.on_message(make_message(client, "/sessions", channel=chan, user=FakeUser(5101)))
    await settle(0.001)
    sends = client.sent_to[chan.id]
    assert len(sends) == 1
    # command tables are a ```text code block so the columns align
    assert sends[0].startswith("```text\nsessions (newest first)")
    assert sends[0].endswith("\n```")
    assert adapter.specs == []  # never routed / no agent run
    assert bot.turn_tasks == ()


async def test_session_command_rebinds_channel_and_continues(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    bot, _bus, manager, adapter, client = await _make_bot(
        cfg,
        monkeypatch,
        outputs=[{"agent": "hermes", "task_title": "continue"}],
        users="5101",
        delay_s=0.0,
    )
    chan = client.channels[5100]
    own = await _guild_turn(bot, client, 5100, 5101, "channel's own conversation")
    target = await _web_session(manager)
    dirs_before = session_dir_count(manager)
    await bot.on_message(
        make_message(client, f'/session "{target.id}"', channel=chan, user=FakeUser(5101))
    )
    assert client.sent_to[chan.id][-1].startswith(f"```text\nresumed session {target.id}")
    bound = manager.find_by_channel("discord:5100")
    assert bound is not None and bound.id == target.id
    assert (await manager.get_or_create(own.id)).channel is None
    assert bot._session_channels[target.id] == chan.id
    await _guild_turn(bot, client, 5100, 5101, "and one more thing")
    assert session_dir_count(manager) == dirs_before  # no new session
    assert adapter.specs[-1].resume_ref == "hermes-ref-web-1"
    users = [r for r in transcript_records(cfg, target.id) if r.get("kind") == "user"]
    assert users[-1]["data"]["text"] == "and one more thing"


async def test_session_command_resumes_busy_target(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    bot, _bus, manager, adapter, client = await _make_bot(cfg, monkeypatch, users="5101", delay_s=0.0)
    chan = client.channels[5100]
    target = await manager.get_or_create(title="Long run")
    await target.append_event("user", {"text": "do the long thing", "source": "web"})
    await manager.move(target, "routing")
    await manager.move(target, "agent_running")
    manager.runs.register(target.id, None, agent="hermes", pipeline=None, surface="web")
    await bot.on_message(
        make_message(client, f"/session {target.id}", channel=chan, user=FakeUser(5101))
    )
    reply = client.sent_to[chan.id][-1]
    assert f"resumed session {target.id}" in reply
    assert "agent running:" in reply
    assert "[you] do the long thing" in reply
    bound = manager.find_by_channel("discord:5100")
    assert bound is not None and bound.id == target.id
    assert bot._session_channels[target.id] == chan.id
    assert adapter.specs == []


async def test_session_switch_away_from_running_keeps_its_output_channel(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    bot, _bus, manager, _adapter, client = await _make_bot(cfg, monkeypatch, users="5101", delay_s=0.0)
    chan = client.channels[5100]
    own = await _guild_turn(bot, client, 5100, 5101, "start")
    await manager.move(own, "routing")  # simulate a turn in flight
    await manager.move(own, "agent_running")
    target = await _web_session(manager)
    await bot.on_message(
        make_message(client, f"/session {target.id}", channel=chan, user=FakeUser(5101))
    )
    assert client.sent_to[chan.id][-1].startswith(f"```text\nresumed session {target.id}")
    assert manager.find_by_channel("discord:5100").id == target.id
    assert own.state == "agent_running"
    assert bot._channel_for(own.id) == 5100  # its output continues here
    assert bot._session_channels[target.id] == 5100


async def test_unknown_command_not_routed(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    bot, _bus, manager, adapter, client = await _make_bot(cfg, monkeypatch, delay_s=0.0)
    chan = client.channels[5100]
    await bot.on_message(make_message(client, "/foo", channel=chan, user=FakeUser(5101)))
    await settle(0.001)
    assert client.sent_to[chan.id] == ["unknown command /foo — try /help"]
    assert adapter.specs == []
    assert session_dir_count(manager) == 0


async def test_help_lists_discord_commands(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    bot, _bus, _manager, adapter, client = await _make_bot(cfg, monkeypatch, delay_s=0.0)
    chan = client.channels[5100]
    await bot.on_message(make_message(client, "/help", channel=chan, user=FakeUser(5101)))
    reply = "\n".join(client.sent_to[chan.id])
    assert "/new" in reply and "/status" in reply and "/sessions" in reply
    assert adapter.specs == []


async def test_long_session_output_split_max_three(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    bot, _bus, manager, _adapter, client = await _make_bot(cfg, monkeypatch, users="5101", delay_s=0.0)
    chan = client.channels[5100]
    target = await manager.get_or_create(title="Wordy")
    for index in range(6):
        await target.append_event("user", {"text": f"{index}" + "x" * 1500})
    await bot.on_message(
        make_message(client, f"/session {target.id}", channel=chan, user=FakeUser(5101))
    )
    sends = client.sent_to[chan.id]
    assert 2 <= len(sends) <= 3
    assert all(len(text) <= 1900 for text in sends)
    assert sends[0].startswith(f"```text\nresumed session {target.id}")
    # fences stay balanced across the parts; the overflow ends in "…"
    assert all(text.startswith("```text\n") and text.endswith("```") for text in sends)


async def test_untrusted_discord_cannot_see_or_resume_web_sessions(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No user/role allowlist: anyone can talk to the bot, so /sessions and
    /session stay scoped to Discord sessions (no web/task leak)."""
    bot, _bus, manager, _adapter, client = await _make_bot(cfg, monkeypatch, delay_s=0.0)
    chan = client.channels[5100]
    web = await _web_session(manager)
    dm = await _guild_turn(bot, client, 5100, 5101, "discord conversation")
    await settle(0.001)
    await bot.on_message(make_message(client, "/sessions", channel=chan, user=FakeUser(5101)))
    listing = client.sent_to[chan.id][-1]
    assert dm.id in listing and web.id not in listing
    await bot.on_message(
        make_message(client, f"/session {web.id}", channel=chan, user=FakeUser(5101))
    )
    assert client.sent_to[chan.id][-1] == f"unknown session: {web.id}"
    assert manager.find_by_channel("discord:5100").id == dm.id
    assert web.channel is None


async def test_trusted_discord_sees_web_sessions(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    bot, _bus, manager, _adapter, client = await _make_bot(
        cfg, monkeypatch, users="5101", delay_s=0.0
    )
    chan = client.channels[5100]
    web = await _web_session(manager)
    await bot.on_message(make_message(client, "/sessions", channel=chan, user=FakeUser(5101)))
    assert web.id in client.sent_to[chan.id][-1]


async def test_session_command_archived_target_reply(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    bot, _bus, manager, _adapter, client = await _make_bot(
        cfg, monkeypatch, users="5101", delay_s=0.0
    )
    chan = client.channels[5100]
    target = await _web_session(manager)
    target.archive()
    await bot.on_message(
        make_message(client, f"/session {target.id}", channel=chan, user=FakeUser(5101))
    )
    assert client.sent_to[chan.id][-1] == f"session {target.id} is archived"
    assert manager.find_by_channel("discord:5100") is None


class _DecliningRegistry(CommandRegistry):
    """Parses command-shaped text but ``dispatch`` declines (returns None)."""

    async def dispatch(self, text: str, ctx: CommandContext) -> CommandResult | None:
        return None


async def test_declined_command_is_never_routed(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    bot, _bus, manager, adapter, client = await _make_bot(
        cfg, monkeypatch, delay_s=0.0, commands=_DecliningRegistry()
    )
    chan = client.channels[5100]
    with caplog.at_level(logging.WARNING):
        await bot.on_message(make_message(client, "/sessions", channel=chan, user=FakeUser(5101)))
        await bot.wait_turns()
        await settle(0.001)
    assert client.sent_to[chan.id] == ["command failed: not handled"]
    assert adapter.specs == []
    assert bot.turn_tasks == ()
    assert session_dir_count(manager) == 0
    assert any("not handled" in record.getMessage() for record in caplog.records)


async def test_command_appends_nothing_to_channel_transcript(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    bot, _bus, manager, adapter, client = await _make_bot(cfg, monkeypatch, delay_s=0.0)
    chan = client.channels[5100]
    own = await _guild_turn(bot, client, 5100, 5101, "hello")
    transcript = manager.sessions_root / own.id / "transcript.jsonl"
    before = transcript.read_bytes()
    runs = len(adapter.specs)
    for text in ("/sessions", "/help", "/status", f"/session {own.id}"):
        await bot.on_message(make_message(client, text, channel=chan, user=FakeUser(5101)))
    await settle(0.001)
    assert transcript.read_bytes() == before
    assert len(adapter.specs) == runs


# ----------------------------------------------------------------------
# UI2b: slash-command INTERACTIONS answered by the harness (never an agent)
# ----------------------------------------------------------------------


async def test_sessions_interaction_answers_via_followup(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    bot, bus, manager, adapter, client = await _make_bot(
        cfg, monkeypatch, users="5101", delay_s=0.0
    )
    chan = client.channels[5100]
    await _web_session(manager)
    interaction = FakeInteraction(FakeUser(5101), chan)
    with caplog.at_level(logging.INFO, logger="bob_harness.gateway.discord"):
        async with bus.subscriber("probe-interaction") as queue:
            await bot.handle_interaction_command(interaction, "/sessions")
            await settle(0.001)
            assert drain_probe(queue) == []  # nothing routed / published
    assert any("sessions (newest first)" in text for text in interaction.followup.texts)
    assert client.sent == []  # answered via the interaction, not channel.send
    assert adapter.specs == [] and bot.turn_tasks == ()
    assert any(
        record.getMessage() == "command /sessions surface=discord ok=True"
        for record in caplog.records
    )


async def test_session_interaction_rebinds_channel_and_continues(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    bot, _bus, manager, adapter, client = await _make_bot(
        cfg,
        monkeypatch,
        outputs=[{"agent": "hermes", "task_title": "continue"}],
        users="5101",
        delay_s=0.0,
    )
    chan = client.channels[5100]
    target = await _web_session(manager)
    interaction = FakeInteraction(FakeMember(5101, roles=[]), chan)
    await bot.handle_interaction_command(interaction, f"/session {target.id}")
    assert interaction.followup.texts[0].startswith(f"```text\nresumed session {target.id}")
    bound = manager.find_by_channel("discord:5100")
    assert bound is not None and bound.id == target.id
    assert bot._session_channels[target.id] == chan.id
    dirs_before = session_dir_count(manager)
    await _guild_turn(bot, client, 5100, 5101, "carry on")
    assert session_dir_count(manager) == dirs_before
    assert adapter.specs[-1].resume_ref == "hermes-ref-web-1"
    users = [r for r in transcript_records(cfg, target.id) if r.get("kind") == "user"]
    assert users[-1]["data"]["text"] == "carry on"


async def test_session_interaction_busy_target_resumed_via_followup(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    bot, _bus, manager, _adapter, client = await _make_bot(
        cfg, monkeypatch, users="5101", delay_s=0.0
    )
    chan = client.channels[5100]
    target = await manager.get_or_create(title="Long run")
    await target.append_event("user", {"text": "busy work", "source": "web"})
    await manager.move(target, "routing")
    interaction = FakeInteraction(FakeUser(5101), chan)
    await bot.handle_interaction_command(interaction, f"/session {target.id}")
    assert len(interaction.followup.texts) == 1
    text = interaction.followup.texts[0]
    assert text.startswith(f"```text\nresumed session {target.id}")
    assert "(routing)" in text and "[you] busy work" in text
    assert manager.find_by_channel("discord:5100").id == target.id


async def test_interaction_not_allowed_after_defer_is_refused_plainly(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defence in depth: handle_interaction_command runs AFTER the public
    ``defer(thinking=True)``, where Discord ignores ``ephemeral`` — so the
    refusal is a plain followup. The ephemeral pre-defer refusal lives in the
    tree callback (tests/test_discord_slash.py)."""
    bot, _bus, manager, adapter, client = await _make_bot(
        cfg, monkeypatch, users="5101", delay_s=0.0
    )
    chan = client.channels[5100]
    intruder = FakeInteraction(FakeMember(9999, roles=[FakeRole(1)]), chan)
    assert bot.interaction_allowed(intruder) is False
    await bot.handle_interaction_command(intruder, "/sessions")
    assert intruder.followup.sent == [("not allowed", False)]
    assert client.sent == [] and adapter.specs == []
    assert session_dir_count(manager) == 0
    # the allowlist adapter honours roles of a guild member
    monkeypatch.setenv("DISCORD_ALLOWED_ROLES", "707")
    member = FakeInteraction(FakeMember(4242, roles=[FakeRole(707)]), chan)
    assert bot.interaction_allowed(member) is True
    assert bot.interaction_allowed(FakeInteraction(FakeUser(5101), chan)) is True


async def test_interaction_handler_exception_ends_in_followup(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    registry = CommandRegistry()

    async def boom(ctx: CommandContext, args: str) -> CommandResult:
        raise RuntimeError("boom")

    registry.register("sessions", boom, usage="/sessions", summary="explodes")
    bot, _bus, _manager, adapter, client = await _make_bot(
        cfg, monkeypatch, delay_s=0.0, commands=registry
    )
    interaction = FakeInteraction(FakeUser(5101), client.channels[5100])
    with caplog.at_level(logging.INFO, logger="bob_harness.gateway.discord"):
        await bot.handle_interaction_command(interaction, "/sessions")
    assert interaction.followup.texts == ["command failed: boom"]
    assert adapter.specs == []
    assert any(
        record.getMessage() == "command /sessions surface=discord ok=False"
        for record in caplog.records
    )


async def test_interaction_unexpected_error_still_answers(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    bot, _bus, _manager, _adapter, client = await _make_bot(cfg, monkeypatch, delay_s=0.0)

    async def explode(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("apply exploded")

    monkeypatch.setattr(bot, "_apply_command", explode)
    interaction = FakeInteraction(FakeUser(5101), client.channels[5100])
    await bot.handle_interaction_command(interaction, "/help")
    assert interaction.followup.texts == ["command failed: apply exploded"]


async def test_new_interaction_runs_new_flow_and_follows_up(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    bot, _bus, manager, _adapter, client = await _make_bot(cfg, monkeypatch, chunk_ms=1.0)
    chan = client.channels[5100]
    session_a = await _guild_turn(bot, client, 5100, 5101, "first")
    interaction = FakeInteraction(FakeUser(5101), chan)
    await bot.handle_interaction_command(interaction, "/new")
    assert len(chan.threads_created) == 1
    thread = chan.threads_created[0]
    assert "🆕 conversation started" in client.sent_to[thread.id]
    assert interaction.followup.texts and "conversation started" in interaction.followup.texts[0]
    assert (await manager.get_or_create(session_a.id)).archived is True
    session_b = manager.find_by_channel(f"discord:{thread.id}")
    assert session_b is not None and session_b.id != session_a.id


async def test_new_interaction_without_threads_follows_up_once(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    bot, _bus, _manager, _adapter, client = await _make_bot(
        cfg, monkeypatch, chunk_ms=1.0, allow_threads=False
    )
    chan = client.channels[5100]
    await _guild_turn(bot, client, 5100, 5101, "first")
    sent_before = list(client.sent_to[chan.id])
    interaction = FakeInteraction(FakeUser(5101), chan)
    await bot.handle_interaction_command(interaction, "/new")
    assert interaction.followup.texts == ["🆕 conversation started"]
    assert client.sent_to[chan.id] == sent_before  # no duplicate channel message


async def test_long_interaction_output_max_three_followups(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    bot, _bus, manager, _adapter, client = await _make_bot(
        cfg, monkeypatch, users="5101", delay_s=0.0
    )
    target = await manager.get_or_create(title="Wordy")
    for index in range(6):
        await target.append_event("user", {"text": f"{index}" + "x" * 1500})
    interaction = FakeInteraction(FakeUser(5101), client.channels[5100])
    await bot.handle_interaction_command(interaction, f"/session {target.id}")
    texts = interaction.followup.texts
    assert 2 <= len(texts) <= 3
    assert all(len(text) <= 1900 for text in texts)
    assert client.sent == []


async def test_status_interaction_follows_up(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    bot, _bus, _manager, adapter, client = await _make_bot(cfg, monkeypatch, delay_s=0.0)
    interaction = FakeInteraction(FakeUser(5101), client.channels[5100])
    await bot.handle_interaction_command(interaction, "/status")
    assert len(interaction.followup.texts) == 1
    assert 0 < len(interaction.followup.texts[0]) <= 1900
    assert adapter.specs == []


async def test_message_command_logs_surface_line(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    bot, _bus, _manager, _adapter, client = await _make_bot(cfg, monkeypatch, delay_s=0.0)
    chan = client.channels[5100]
    with caplog.at_level(logging.INFO, logger="bob_harness.gateway.discord"):
        await bot.on_message(make_message(client, "/help", channel=chan, user=FakeUser(5101)))
        await bot.on_message(make_message(client, "/foo", channel=chan, user=FakeUser(5101)))
    messages = [record.getMessage() for record in caplog.records]
    assert "command /help surface=discord ok=True" in messages
    assert "command /foo surface=discord ok=False" in messages


_HERMES_FOOTER = (
    "Resume this session with:\n"
    "  hermes --resume 20261130_152549_924281 -p simple\n"
    "Session:        20261130_152549_924281\n"
    "Messages:       2 (1 user, 0 tool calls)"
)


async def test_discord_final_carries_response_info_split(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    # UI improvement 3 parity: a Discord-run final persists the same
    # response/info split as a web run (the web UI replays it). Discord
    # itself shows ONLY the response: the placeholder is edited into it.
    final_text = f"Yo!\n{_HERMES_FOOTER}"
    bot, bus, manager, _adapter, client = await _make_bot(
        cfg,
        monkeypatch,
        [StreamEvent(kind="final", final_text=final_text)],
        outputs=[{"agent": "hermes", "task_title": "greet"}],
        delay_s=0.01,
    )
    probe = bus.subscribe("split-probe")
    dm = client.dm(8810)
    await bot.on_message(make_message(client, "hi", channel=dm, user=FakeUser(8811, "kev")))
    await bot.wait_turns()
    await settle(1.0)
    session = await manager.get_or_create(channel_handle=f"discord:{dm.id}")
    finals = [r for r in transcript_records(cfg, session.id) if r.get("kind") == "agent_final"]
    assert finals[-1]["data"]["text"] == final_text
    meta = finals[-1]["data"]["meta"]
    assert meta["response"] == "Yo!"
    assert meta["info"] == _HERMES_FOOTER
    assert meta["activity"] == []
    assert client.sent_to[dm.id] == ["-# ⏳ working on: greet"]
    assert client.edits and client.edits[-1][1] == "Yo!"
    shown = client.sent_to[dm.id] + [edit[1] for edit in client.edits]
    for text in shown:
        assert "Resume this session" not in text
        assert "Session:" not in text
        assert "[routed to" not in text
    bus_finals = [p for topic, p in drain_probe(probe) if topic == "reply.final"]
    assert bus_finals and bus_finals[-1]["text"] == final_text
    assert bus_finals[-1]["meta"]["response"] == "Yo!"
    assert bus_finals[-1]["meta"]["info"] == _HERMES_FOOTER


# ----------------------------------------------------------------------
# Discord presentation: response only, placeholder preview, clean splitting
# ----------------------------------------------------------------------


async def test_placeholder_shows_task_title_not_raw_chunks(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    bot, _bus, _manager, _adapter, client = await _make_bot(cfg, monkeypatch, chunk_ms=1.0)
    chan = client.channels[5100]
    sid = "DDDD4444"
    bot._session_channels[sid] = chan.id
    await bot.handle_chunk(sid, "routed by fallback rules", source="system")
    await bot.handle_chunk(sid, "[routed to hermes] Plan the trip", source="router")
    await bot.handle_chunk(sid, "┊ 🔍 searching flights", source="agent")
    await bot.handle_chunk(sid, "partial answer", source="agent")
    await settle(1.0)
    assert client.sent_to[chan.id] == ["-# ⏳ working on: Plan the trip"]
    assert client.edits == []
    placeholder_msg = bot._stream[sid].message
    await bot.handle_final(
        sid,
        "Here is the plan.\n" + _HERMES_FOOTER,
        failed=False,
        meta={"response": "Here is the plan.", "info": _HERMES_FOOTER, "activity": []},
    )
    assert client.edits == [(placeholder_msg, "Here is the plan.")]
    assert client.sent_to[chan.id] == ["-# ⏳ working on: Plan the trip"]


async def test_long_response_sent_as_multiple_messages(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    bot, _bus, _manager, _adapter, client = await _make_bot(cfg, monkeypatch, chunk_ms=1.0)
    chan = client.channels[5100]
    sid = "EEEE5555"
    bot._session_channels[sid] = chan.id
    await bot.handle_chunk(sid, "[routed to hermes] Write an essay", source="router")
    await settle(1.0)
    paragraphs = [f"Paragraph {index}. " + "word " * 150 for index in range(6)]
    response = "\n\n".join(paragraph.strip() for paragraph in paragraphs)
    await bot.handle_final(
        sid, response + "\n" + _HERMES_FOOTER, failed=False, meta={"response": response}
    )
    edited = client.edits[-1][1]
    rest = client.sent_to[chan.id][1:]  # after the placeholder
    parts = [edited, *rest]
    assert len(parts) >= 2
    assert all(len(part) <= 1900 for part in parts)
    assert parts[0].startswith("Paragraph 0.")
    assert all(part.lstrip().startswith("Paragraph") for part in parts)  # para cuts
    assert "".join(parts) == response  # nothing dropped
    assert not any("Resume this session" in part for part in parts)


async def test_final_without_meta_response_is_split_on_the_fly(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    bot, _bus, _manager, _adapter, client = await _make_bot(cfg, monkeypatch, chunk_ms=1.0)
    chan = client.channels[5100]
    sid = "FFFF6666"
    bot._session_channels[sid] = chan.id
    await bot.handle_final(sid, f"Yo!\n{_HERMES_FOOTER}", failed=False)
    assert client.sent_to[chan.id] == ["Yo!"]
    await bot.handle_final(sid, "", failed=False, meta={"response": ""})
    assert client.sent_to[chan.id][-1] == "(empty reply)"


async def test_failed_run_shows_warning_via_pump(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    bot, bus, _manager, _adapter, client = await _make_bot(cfg, monkeypatch, chunk_ms=1.0)
    chan = client.channels[5100]
    sid = "GGGG7777"
    bot._session_channels[sid] = chan.id
    await bus.publish(
        "reply.final",
        {
            "session_id": sid,
            "text": "[run failed] adapter stream ended without a final event",
            "meta": {"failed": True},
        },
    )
    await settle(1.0)
    assert client.sent_to[chan.id] == [
        "⚠️ run failed: adapter stream ended without a final event"
    ]


async def test_pump_renders_response_only_for_hermes_footer(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    bot, bus, _manager, _adapter, client = await _make_bot(cfg, monkeypatch, chunk_ms=1.0)
    chan = client.channels[5100]
    sid = "HHHH8888"
    bot._session_channels[sid] = chan.id
    await bus.publish(
        "reply.chunk",
        {"session_id": sid, "seq": 0, "text": "[routed to hermes] Greet", "source": "router"},
    )
    await bus.publish(
        "reply.chunk", {"session_id": sid, "seq": 1, "text": "Yo", "source": "agent"}
    )
    await settle(1.0)
    final_text = f"Yo! 👋 What can I help you with?\n\n{_HERMES_FOOTER}"
    await bus.publish(
        "reply.final",
        {
            "session_id": sid,
            "text": final_text,
            "meta": {
                "agent": "hermes",
                "response": "Yo! 👋 What can I help you with?",
                "info": _HERMES_FOOTER,
                "activity": ["↻ Resumed session 20261130_152549_924281 (1 user message)"],
            },
        },
    )
    await settle(1.0)
    assert client.sent_to[chan.id] == ["-# ⏳ working on: Greet"]
    assert client.edits[-1][1] == "Yo! 👋 What can I help you with?"
    shown = client.sent_to[chan.id] + [edit[1] for edit in client.edits]
    for text in shown:
        assert "Resume this session" not in text and "Session:" not in text
        assert "[routed to" not in text and "Resumed session" not in text


# ----------------------------------------------------------------------
# Review fixes: final delivery robustness, placeholder races, command blocks
# ----------------------------------------------------------------------


async def _placeholder_up(bot: DiscordBot, client: FakeBotClient, sid: str, cid: int = 5100):
    bot._session_channels[sid] = cid
    await bot.handle_chunk(sid, "[routed to hermes] Do it", source="router")
    await settle(1.0)
    assert client.sent_to[cid] == ["-# ⏳ working on: Do it"]
    return bot._stream[sid].message


async def test_failed_final_edit_still_delivers_the_response(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    bot, _bus, _manager, _adapter, client = await _make_bot(cfg, monkeypatch, chunk_ms=1.0)
    await _placeholder_up(bot, client, "IIII2222")

    async def broken_edit(message: object, text: str) -> object:
        raise RuntimeError("edit failure injected")

    monkeypatch.setattr(client, "edit_message", broken_edit)
    response = "\n\n".join(f"Paragraph {index}. " + "word " * 150 for index in range(4))
    await bot.handle_final("IIII2222", response, failed=False, meta={"response": response})
    sent = client.sent_to[5100][1:]  # after the placeholder
    assert len(sent) >= 2 and "".join(sent) == response  # every slice arrives


async def test_final_during_inflight_placeholder_send_edits_that_placeholder(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Discord has created the placeholder but the send has not returned yet
    when the final arrives: the final must edit it, not leave it stale."""
    bot, _bus, _manager, _adapter, client = await _make_bot(cfg, monkeypatch, chunk_ms=1.0)
    sid = "JJJJ3333"
    bot._session_channels[sid] = 5100
    started, release = asyncio.Event(), asyncio.Event()
    real_send = client.send_message

    async def slow_send(channel: object, text: str) -> object:
        message = await real_send(channel, text)  # Discord created it...
        started.set()
        await release.wait()  # ...but the HTTP response is still in flight
        return message

    monkeypatch.setattr(client, "send_message", slow_send)
    await bot.handle_chunk(sid, "[routed to hermes] Slow one", source="router")
    await asyncio.wait_for(started.wait(), 2.0)
    final = asyncio.create_task(bot.handle_final(sid, "RESPONSE", failed=False))
    await asyncio.sleep(0.02)
    release.set()
    await asyncio.wait_for(final, 2.0)
    await settle(1.0)
    assert client.sent_to[5100] == ["-# ⏳ working on: Slow one"]  # no second message
    assert [text for _msg, text in client.edits] == ["RESPONSE"]
    assert client.edits[0][0].edited == ["RESPONSE"]  # the placeholder became the reply


async def test_placeholder_send_failure_is_not_retried_per_chunk(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    bot, _bus, _manager, _adapter, client = await _make_bot(cfg, monkeypatch, chunk_ms=1.0)
    sid = "KKKK4444"
    bot._session_channels[sid] = 5100
    attempts: list[str] = []
    real_send = client.send_message

    async def counting_send(channel: object, text: str) -> object:
        attempts.append(text)
        return await real_send(channel, text)

    monkeypatch.setattr(client, "send_message", counting_send)
    client.send_fail_for.add(5100)
    await bot.handle_chunk(sid, "[routed to hermes] First", source="router")
    await settle(1.0)
    await bot.handle_chunk(sid, "[routed to hermes] Second", source="router")
    await settle(1.0)
    await bot.handle_chunk(sid, "more", source="agent")
    await settle(1.0)
    assert attempts == ["-# ⏳ working on: First"]  # one placeholder attempt per run
    client.send_fail_for.discard(5100)
    await bot.handle_final(sid, "RESPONSE", failed=False)
    assert client.sent_to[5100] == ["RESPONSE"]  # the final still goes out fresh
    assert client.edits == []


async def test_title_change_during_inflight_send_is_shown(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    bot, _bus, _manager, _adapter, client = await _make_bot(cfg, monkeypatch, chunk_ms=1.0)
    sid = "LLLL5555"
    bot._session_channels[sid] = 5100
    started, release = asyncio.Event(), asyncio.Event()
    real_send = client.send_message

    async def slow_send(channel: object, text: str) -> object:
        started.set()
        await release.wait()
        return await real_send(channel, text)

    monkeypatch.setattr(client, "send_message", slow_send)
    await bot.handle_chunk(sid, "routing", source="agent")
    await asyncio.wait_for(started.wait(), 2.0)
    await bot.handle_chunk(sid, "[routed to hermes] Late title", source="router")
    release.set()
    await settle(1.0)
    await settle(1.0)
    assert client.sent_to[5100] == ["-# ⏳ working…"]
    assert [text for _msg, text in client.edits] == ["-# ⏳ working on: Late title"]


async def test_final_chunk_chars_is_clamped(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    bot, _bus, _manager, _adapter, client = await _make_bot(cfg, monkeypatch, chunk_ms=1.0)
    for chars, low, high in ((5000, 1, 1900), (10, 150, 200)):
        discord = bot._cfg.discord.model_copy(update={"chunk_chars": chars})
        bot._cfg = bot._cfg.model_copy(update={"discord": discord})
        cid = 7000 + chars
        client.text_channel(cid)
        bot._session_channels[f"MMMM{chars}"] = cid
        response = "\n".join(f"line {index:04d} " + "z" * 40 for index in range(120))
        await bot.handle_final(f"MMMM{chars}", response, failed=False, meta={"response": response})
        sent = client.sent_to[cid]
        assert all(len(part) <= high for part in sent), (chars, max(map(len, sent)))
        assert max(map(len, sent)) >= low
        assert "".join(sent) == response


async def test_help_and_sessions_wrapped_errors_plain(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    bot, _bus, manager, _adapter, client = await _make_bot(cfg, monkeypatch, users="5101", delay_s=0.0)
    chan = client.channels[5100]
    await _web_session(manager)
    for command in ("/help", "/sessions"):
        await bot.on_message(make_message(client, command, channel=chan, user=FakeUser(5101)))
        reply = client.sent_to[chan.id][-1]
        assert reply.startswith("```text\n") and reply.endswith("\n```"), (command, reply[:40])
    await bot.on_message(make_message(client, "/foo", channel=chan, user=FakeUser(5101)))
    error = client.sent_to[chan.id][-1]
    assert error == "unknown command /foo — try /help"
    assert "```" not in error


async def test_concurrent_sessions_get_their_own_responses(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    bot, _bus, _manager, _adapter, client = await _make_bot(cfg, monkeypatch, chunk_ms=1.0)
    client.text_channel(5200)
    bot._session_channels["NNNN1111"] = 5100
    bot._session_channels["PPPP2222"] = 5200
    await asyncio.gather(
        bot.handle_chunk("NNNN1111", "[routed to hermes] Task A", source="router"),
        bot.handle_chunk("PPPP2222", "[routed to opencode] Task B", source="router"),
    )
    await bot.handle_chunk("NNNN1111", "a1", source="agent")
    await settle(1.0)
    await bot.handle_chunk("PPPP2222", "b1", source="agent")
    await asyncio.gather(
        bot.handle_final("PPPP2222", "RESPONSE B", failed=False),
        bot.handle_final("NNNN1111", "RESPONSE A", failed=False),
    )
    await settle(1.0)
    assert client.sent_to[5100] == ["-# ⏳ working on: Task A"]
    assert client.sent_to[5200] == ["-# ⏳ working on: Task B"]
    by_channel = {msg.channel.id: text for msg, text in client.edits}
    assert by_channel == {5100: "RESPONSE A", 5200: "RESPONSE B"}
    assert bot._stream == {}


def _mark_agent_failed(cfg: HarnessConfig, session_id: str) -> None:
    """Simulate boot replay: meta.json state rewritten to agent_failed on disk."""
    from bob_harness.persist import AtomicCounter

    AtomicCounter(Path(cfg.storage.data_dir, "sessions", session_id, "meta.json")).set(
        {"state": "agent_failed"}
    )


async def test_chat_resumes_agent_failed_session_after_restart(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    bot, _bus, _manager, _adapter, client = await _make_bot(cfg, monkeypatch, delay_s=0.0)
    own = await _guild_turn(bot, client, 5100, 5101, "start")
    _mark_agent_failed(cfg, own.id)
    bot2, _bus2, manager2, adapter2, client2 = await _make_bot(cfg, monkeypatch, delay_s=0.0)
    again = await _guild_turn(bot2, client2, 5100, 5101, "resume please")
    assert again.id == own.id
    assert not any("busy" in text for text in client2.sent_to[5100])
    assert len(adapter2.specs) == 1
    users = [r for r in transcript_records(cfg, own.id) if r.get("kind") == "user"]
    assert users[-1]["data"]["text"] == "resume please"
    assert (await manager2.get_or_create(own.id)).state == "idle"


async def test_session_command_switches_to_agent_failed_target(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = await _web_session(SessionManager(cfg))
    _mark_agent_failed(cfg, target.id)
    bot, _bus, manager, _adapter, client = await _make_bot(
        cfg, monkeypatch, users="5101", delay_s=0.0
    )
    chan = client.channels[5100]
    await bot.on_message(
        make_message(client, f"/session {target.id}", channel=chan, user=FakeUser(5101))
    )
    assert client.sent_to[chan.id][-1].startswith(f"```text\nresumed session {target.id}")
    assert manager.find_by_channel("discord:5100").id == target.id


async def test_status_milestones_update_placeholder_ticks_do_not(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Chunk-3 review: the placeholder shows the latest pipeline milestone
    (coalesced by chunk_ms); periodic ticks never change it."""
    bot, _bus, _manager, _adapter, client = await _make_bot(cfg, monkeypatch, chunk_ms=1.0)
    chan = client.channels[5100]
    sid = "DDDD4444"
    bot._session_channels[sid] = chan.id
    await bot.handle_chunk(sid, "[routed to opencode] news app [pipeline coding]", source="router")
    await asyncio.sleep(0.02)
    await bot.handle_chunk(sid, "[status] phase plan started (agent=opencode)", source="status")
    await asyncio.sleep(0.02)
    await bot.handle_chunk(sid, "[status] plan: running 1m00s, last activity: x", source="status")
    await asyncio.sleep(0.02)
    shown = client.sent_to[chan.id] + [edit[1] for edit in client.edits]
    assert shown == [
        "-# ⏳ working on: news app",
        "-# ⏳ working on: news app\n-# phase plan started (agent=opencode)",
    ]


# ----------------------------------------------------------------------
# Task 26: /clear applies like /new when the channel's session is deleted
# ----------------------------------------------------------------------


async def test_clear_current_deletes_and_opens_fresh_thread(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    bot, _bus, manager, adapter, client = await _make_bot(cfg, monkeypatch, chunk_ms=1.0)
    chan = client.channels[5100]
    session_s = await _guild_turn(bot, client, 5100, 5101, "first")
    assert session_s.state == "idle"
    specs_before = len(adapter.specs)
    await bot.on_message(make_message(client, "/clear", channel=chan, user=FakeUser(5101)))
    assert not (manager.sessions_root / session_s.id).exists()
    assert len(chan.threads_created) == 1
    thread = chan.threads_created[0]
    assert thread.name.startswith("New chat ")
    assert client.sent_to[thread.id] == ["🆕 conversation started"]
    lead = client.sent_to[chan.id][-1]
    assert lead.startswith(f"cleared session {session_s.id} — ")
    assert "new conversation" not in lead  # the web-oriented line is dropped
    fresh = manager.find_by_channel(f"discord:{thread.id}")
    assert fresh is not None and fresh.id != session_s.id
    notes = [r for r in transcript_records(cfg, fresh.id) if r.get("kind") == "note"]
    assert notes and notes[-1]["data"] == {
        "note": "new conversation started", "cleared": session_s.id
    }
    assert len(adapter.specs) == specs_before  # never routed
    assert session_s.id not in bot._session_channels
    assert bot._session_channels[fresh.id] == thread.id


async def test_clear_current_without_threads_rebinds_channel(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    bot, _bus, manager, _adapter, client = await _make_bot(
        cfg, monkeypatch, chunk_ms=1.0, allow_threads=False
    )
    chan = client.channels[5100]
    session_s = await _guild_turn(bot, client, 5100, 5101, "first")
    sent_before = len(client.sent_to[chan.id])
    await bot.on_message(make_message(client, "/clear", channel=chan, user=FakeUser(5101)))
    replies = client.sent_to[chan.id][sent_before:]
    assert len(replies) == 2
    assert replies[0].startswith(f"cleared session {session_s.id}")
    assert replies[1] == "🆕 conversation started"
    assert chan.threads_created == []
    fresh = manager.find_by_channel(f"discord:{chan.id}")
    assert fresh is not None and fresh.id != session_s.id
    assert not (manager.sessions_root / session_s.id).exists()


async def test_clear_other_session_keeps_channel_session(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    bot, _bus, manager, _adapter, client = await _make_bot(cfg, monkeypatch, chunk_ms=1.0)
    chan = client.channels[5100]
    client.text_channel(5300)
    own = await _guild_turn(bot, client, 5100, 5101, "mine")
    other = await _guild_turn(bot, client, 5300, 5101, "elsewhere")
    await bot.on_message(
        make_message(client, f"/clear {other.id}", channel=chan, user=FakeUser(5101))
    )
    assert client.sent_to[chan.id][-1].startswith(f"cleared session {other.id} — ")
    assert "new conversation" not in client.sent_to[chan.id][-1]
    assert not (manager.sessions_root / other.id).exists()
    assert manager.find_by_channel("discord:5100").id == own.id
    assert chan.threads_created == []
    assert other.id not in bot._session_channels


async def test_clear_status_including_current(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    bot, _bus, manager, _adapter, client = await _make_bot(cfg, monkeypatch, chunk_ms=1.0)
    chan = client.channels[5100]
    client.text_channel(5300)
    own = await _guild_turn(bot, client, 5100, 5101, "mine")
    other = await _guild_turn(bot, client, 5300, 5101, "elsewhere")
    assert own.id in bot._session_channels and other.id in bot._session_channels
    await bot.on_message(make_message(client, "/clear idle", channel=chan, user=FakeUser(5101)))
    assert not (manager.sessions_root / own.id).exists()
    assert not (manager.sessions_root / other.id).exists()
    assert client.sent_to[chan.id][-1].startswith("cleared 2 idle sessions: ")
    assert len(chan.threads_created) == 1
    thread = chan.threads_created[0]
    assert client.sent_to[thread.id] == ["🆕 conversation started"]
    assert own.id not in bot._session_channels
    assert other.id not in bot._session_channels
    fresh = manager.find_by_channel(f"discord:{thread.id}")
    assert fresh is not None and fresh.id not in {own.id, other.id}


async def test_clear_busy_current_refused(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    bot, _bus, manager, _adapter, client = await _make_bot(cfg, monkeypatch, chunk_ms=1.0)
    chan = client.channels[5100]
    session_s = await _guild_turn(bot, client, 5100, 5101, "start")
    await manager.move(session_s, "routing")
    await manager.move(session_s, "agent_running")
    await bot.on_message(make_message(client, "/clear", channel=chan, user=FakeUser(5101)))
    assert "busy (agent_running)" in client.sent_to[chan.id][-1]
    assert (manager.sessions_root / session_s.id).is_dir()
    assert chan.threads_created == []
    assert manager.find_by_channel("discord:5100").id == session_s.id


async def test_clear_no_active_session_replies_plainly(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    bot, _bus, manager, adapter, client = await _make_bot(cfg, monkeypatch, delay_s=0.0)
    chan = client.channels[5100]
    await bot.on_message(make_message(client, "/clear", channel=chan, user=FakeUser(5101)))
    assert client.sent_to[chan.id] == ["no active session — nothing to clear"]
    assert chan.threads_created == [] and adapter.specs == []
    assert session_dir_count(manager) == 0


async def test_clear_slash_interaction_announces_thread(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    bot, _bus, manager, _adapter, client = await _make_bot(cfg, monkeypatch, chunk_ms=1.0)
    chan = client.channels[5100]
    session_s = await _guild_turn(bot, client, 5100, 5101, "first")
    sent_before = list(client.sent_to[chan.id])
    interaction = FakeInteraction(FakeUser(5101), chan)
    await bot.handle_interaction_command(interaction, "/clear")
    assert len(chan.threads_created) == 1
    thread = chan.threads_created[0]
    texts = interaction.followup.texts
    assert len(texts) == 2
    assert texts[0].startswith(f"cleared session {session_s.id} — ")
    assert texts[1] == f"🆕 conversation started in <#{thread.id}>"
    assert client.sent_to[thread.id] == ["🆕 conversation started"]
    assert client.sent_to[chan.id] == sent_before
    assert not (manager.sessions_root / session_s.id).exists()


async def test_clear_vanished_current_still_starts_fresh(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``session X no longer exists`` (cleared elsewhere) carries new_session
    with nothing cleared: the channel still gets a fresh session.

    Unit-level on purpose: in the real path ``find_by_channel`` evicts a
    session whose meta vanished before dispatch (-> "no active session"), so
    this branch is only reachable through a race (deleted between the lookup
    and the handler's meta check)."""
    bot, _bus, manager, _adapter, client = await _make_bot(
        cfg, monkeypatch, chunk_ms=1.0, allow_threads=False
    )
    chan = client.channels[5100]
    replies: list[str] = []

    async def reply(part: str) -> None:
        replies.append(part)

    result = CommandResult(
        text="session GONE2345 no longer exists — nothing to clear\nnew conversation — x",
        command="clear",
        new_session=True,
        data={"cleared": [], "status": None},
    )
    assert await bot._apply_command(chan, result, reply, current_id="GONE2345") is True
    assert replies == [
        "session GONE2345 no longer exists — nothing to clear",
        "🆕 conversation started",
    ]
    fresh = manager.find_by_channel(f"discord:{chan.id}")
    assert fresh is not None
    notes = [r for r in transcript_records(cfg, fresh.id) if r.get("kind") == "note"]
    assert notes[-1]["data"] == {"note": "new conversation started", "cleared": "GONE2345"}


async def test_clear_fresh_session_failure_still_answers(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review fix: a failing get_or_create after /clear deleted the session
    ends in an honest reply (interaction path: a followup), never a crash."""
    bot, _bus, manager, _adapter, client = await _make_bot(cfg, monkeypatch, chunk_ms=1.0)
    chan = client.channels[5100]
    session_s = await _guild_turn(bot, client, 5100, 5101, "first")
    real_delete = manager.delete

    def delete_then_break(session_id: str) -> None:
        real_delete(session_id)

        async def broken(*_args: object, **_kwargs: object) -> None:
            raise ValueError("sessions volume is read-only")

        monkeypatch.setattr(manager, "get_or_create", broken)

    monkeypatch.setattr(manager, "delete", delete_then_break)
    sent_before = len(client.sent_to[chan.id])
    await bot.on_message(make_message(client, "/clear", channel=chan, user=FakeUser(5101)))
    assert not (manager.sessions_root / session_s.id).exists()
    texts = client.sent_to[chan.id][sent_before:]
    assert texts[0].startswith(f"cleared session {session_s.id} — ")
    assert texts[-1] == "command failed: sessions volume is read-only"
    assert chan.threads_created  # the thread was opened before the failure


async def test_clear_long_lead_is_split_for_discord(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review fix: the /clear lead goes through split_for_discord."""
    bot, _bus, _manager, _adapter, client = await _make_bot(
        cfg, monkeypatch, chunk_ms=1.0, allow_threads=False
    )
    chan = client.channels[5100]
    replies: list[str] = []

    async def reply(part: str) -> None:
        replies.append(part)

    result = CommandResult(
        text="cleared 99 idle sessions: " + "ABCD2345, " * 400,
        command="clear",
        new_session=True,
        data={"cleared": [], "status": "idle"},
    )
    assert await bot._apply_command(chan, result, reply, current_id="ABCD2345") is True
    assert len(replies) >= 3
    assert all(len(part) <= 1900 for part in replies)
    assert replies[-1] == "🆕 conversation started"


# ----------------------------------------------------------------------
# fix-blocked-sessions Task 10: run registry, /stop, queued messages
# ----------------------------------------------------------------------
_QUEUED_1 = "queued (1) — runs when the current agent run finishes · /stop to interrupt"


async def _gated_bot(cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch, **kwargs: object):
    gated = GatedAdapter()
    bot, bus, manager, _scripted, client = await _make_bot(
        cfg, monkeypatch, chunk_ms=1.0, adapter=gated, **kwargs
    )
    return bot, bus, manager, gated, client


async def _send(bot: DiscordBot, client: FakeBotClient, text: str, cid: int = 5100) -> None:
    await bot.on_message(
        make_message(client, text, channel=client.channels[cid], user=FakeMember(5101, roles=[]))
    )


def _shown(client: FakeBotClient, cid: int) -> list[str]:
    """Everything the bot put in channel ``cid`` (sends + edits)."""
    edits = [text for msg, text in client.edits if msg.channel.id == cid]
    return list(client.sent_to.get(cid, [])) + edits


async def test_discord_run_registered_and_status_noted(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    bot, _bus, manager, gated, _client = await _gated_bot(cfg, monkeypatch)
    await _send(bot, _client, "long job")
    await gated.entered(0)
    session = manager.find_by_channel("discord:5100")
    snapshot = manager.runs.snapshot(session.id)
    assert snapshot is not None
    assert snapshot["agent"] == "opencode" and snapshot["surface"] == "discord"
    assert snapshot["last_status"] == GatedAdapter.STATUS
    gated.release(0)
    await bot.wait_turns()
    assert manager.runs.active(session.id) is False
    assert session.state == "idle"


async def test_discord_stop_interrupts_run(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    bot, _bus, manager, gated, client = await _gated_bot(cfg, monkeypatch)
    await _send(bot, client, "long job")
    await gated.entered(0)
    session = manager.find_by_channel("discord:5100")
    await _send(bot, client, "/stop")
    assert gated.closed == [0]  # the adapter was reaped before the reply
    assert client.sent_to[5100][-1] == f"stopped the running agent in session {session.id}"
    await bot.wait_turns()
    await settle(1.0)
    assert any("stopped by user" in text for text in _shown(client, 5100))
    finals = [r for r in transcript_records(cfg, session.id) if r["kind"] == "agent_final"]
    assert [final["data"]["text"] for final in finals] == ["[stopped] stopped by user"]
    assert session.state == "idle"
    assert manager.runs.active(session.id) is False


async def test_discord_message_while_busy_is_queued_then_runs(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    bot, _bus, manager, gated, client = await _gated_bot(cfg, monkeypatch)
    await _send(bot, client, "long job")
    await gated.entered(0)
    session = manager.find_by_channel("discord:5100")
    await _send(bot, client, "also add tests")
    assert client.sent_to[5100][-1] == _QUEUED_1
    users = [r for r in transcript_records(cfg, session.id) if r["kind"] == "user"]
    assert users[-1]["data"] == {"text": "also add tests", "source": "discord", "queued": True}
    assert len(gated.specs) == 1
    gated.release(0)
    await gated.entered(1)  # the queued message runs as the next turn
    gated.release(1)
    await bot.wait_turns()
    await settle(1.0)
    assert len(gated.specs) == 2
    assert "also add tests" in gated.specs[1].prompt
    assert session.state == "idle" and manager.runs.active(session.id) is False
    finals = [r["data"]["text"] for r in transcript_records(cfg, session.id)
              if r["kind"] == "agent_final"]
    assert finals == ["done 0", "done 1"]
    shown = _shown(client, 5100)
    assert "done 0" in shown and "done 1" in shown


async def test_discord_stop_drops_queue(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    bot, _bus, manager, gated, client = await _gated_bot(cfg, monkeypatch)
    await _send(bot, client, "long job")
    await gated.entered(0)
    session = manager.find_by_channel("discord:5100")
    await _send(bot, client, "also add tests")
    await _send(bot, client, "/stop")
    assert client.sent_to[5100][-1] == (
        f"stopped the running agent in session {session.id}\n"
        'dropped 1 queued message: "also add tests"'
    )
    await bot.wait_turns()
    assert len(gated.specs) == 1
    assert session.state == "idle" and manager.runs.active(session.id) is False


async def test_discord_busy_unowned_session_reply(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    bot, _bus, manager, gated, client = await _gated_bot(cfg, monkeypatch)
    session = await manager.get_or_create(channel_handle="discord:5100")
    await session.append_event("user", {"text": "task loop work", "source": "task"})
    await manager.move(session, "routing")
    await manager.move(session, "agent_running")  # no registry entry: task loop
    before = len(transcript_records(cfg, session.id))
    await _send(bot, client, "how is it going?")
    assert client.sent_to[5100][-1] == (
        "session busy: agent_running (run owned by the task loop/scheduler)"
        " — /new to start a fresh conversation"
    )
    assert len(transcript_records(cfg, session.id)) == before
    await _send(bot, client, "/stop")
    assert client.sent_to[5100][-1] == (
        "this run is owned by the task loop/scheduler — not stoppable from chat"
    )
    assert gated.specs == [] and bot.turn_tasks == ()


async def test_discord_shutdown_with_queue_does_not_flush(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    bot, _bus, manager, gated, client = await _gated_bot(cfg, monkeypatch)
    await _send(bot, client, "long job")
    await gated.entered(0)
    session = manager.find_by_channel("discord:5100")
    await _send(bot, client, "also add tests")
    await bot.stop()
    for _ in range(10):
        await asyncio.sleep(0)
    assert gated.closed == [0]
    assert len(gated.specs) == 1  # no flush turn at shutdown
    assert manager.runs.active(session.id) is False
    assert bot.turn_tasks == ()


async def test_discord_stale_channel_map_popped_after_run(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R7: /new (no threads) while running unbinds the running session; its
    final still reaches the channel, then the stale map entry is dropped."""
    bot, _bus, manager, gated, client = await _gated_bot(cfg, monkeypatch, allow_threads=False)
    await _send(bot, client, "long job")
    await gated.entered(0)
    running = manager.find_by_channel("discord:5100")
    await _send(bot, client, "/new")
    assert bot._session_channels[running.id] == 5100
    gated.release(0)
    await bot.wait_turns()
    await settle(1.0)
    assert "done 0" in _shown(client, 5100)  # delivered before the unmap
    assert running.id not in bot._session_channels
    fresh = manager.find_by_channel("discord:5100")
    assert fresh is not None and fresh.id != running.id
    assert bot._session_channels[fresh.id] == 5100


# ----------------------------------------------------------------------
# Chunk 4 review fixes: unmap edge cases, storage error reply, race tests
# ----------------------------------------------------------------------
async def _unbound_mapped(bot: DiscordBot, manager: SessionManager, cid: int = 5100):
    """A session no longer bound to ``cid`` but still mapped to it (switched away)."""
    session = await manager.get_or_create(title="switched away")
    bot._session_channels[session.id] = cid
    return session


async def test_unmap_ignores_a_web_run_on_the_session(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    bot, _bus, manager, _gated, _client = await _gated_bot(cfg, monkeypatch)
    session = await _unbound_mapped(bot, manager)
    manager.runs.register(session.id, None, agent="hermes", pipeline=None, surface="web")
    bot._unmap({"session_id": session.id, "channel": 5100})
    assert session.id not in bot._session_channels  # a web run never streams to Discord


async def test_unmap_keeps_mapping_for_a_discord_run(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    bot, _bus, manager, _gated, _client = await _gated_bot(cfg, monkeypatch)
    session = await _unbound_mapped(bot, manager)
    manager.runs.register(session.id, None, agent="hermes", pipeline=None, surface="discord")
    bot._unmap({"session_id": session.id, "channel": 5100})
    assert bot._session_channels[session.id] == 5100


async def test_early_exits_release_a_stale_channel_mapping(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    bot, _bus, manager, _gated, _client = await _gated_bot(cfg, monkeypatch)
    aborted = await _unbound_mapped(bot, manager)
    await bot._abort_turn(aborted, RuntimeError("boom"))
    stopped = await _unbound_mapped(bot, manager, 5200)
    await manager.move(stopped, "routing")
    await bot._stop_before_spawn(stopped, "opencode", "stopped by user")
    unstarted = await _unbound_mapped(bot, manager, 5300)
    await manager.move(unstarted, "routing")
    await manager.move(unstarted, "agent_running")
    from bob_harness.router import Route

    await bot._settle_unstarted(unstarted, Route(agent="opencode", task_title="t"), "stopped by user")
    await settle(1.0)
    for session in (aborted, stopped, unstarted):
        assert session.id not in bot._session_channels


async def test_release_channel_retries_when_pump_queue_full(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    from bob_harness.gateway import discord_bot as module

    monkeypatch.setattr(module, "_UNMAP_RETRY_S", 0.01)
    bot, _bus, manager, _gated, _client = await _gated_bot(cfg, monkeypatch)
    session = await _unbound_mapped(bot, manager)
    queue = bot._bus_queue
    real_put = queue.put_nowait
    calls: list[int] = []

    def full_once(item: object) -> None:
        calls.append(1)
        if len(calls) == 1:
            raise asyncio.QueueFull
        real_put(item)

    monkeypatch.setattr(queue, "put_nowait", full_once)
    bot._release_channel(session)
    assert bot._session_channels[session.id] == 5100  # not dropped ahead of the pump
    await asyncio.sleep(0.05)
    await settle(1.0)
    assert len(calls) == 2
    assert session.id not in bot._session_channels


async def test_chat_storage_error_is_answered(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    from bob_harness.session import Session

    bot, _bus, manager, gated, client = await _gated_bot(cfg, monkeypatch)
    real_append = Session.append_event

    async def broken(self: Session, kind: str, data: dict) -> None:
        if kind == "router":
            raise OSError("disk full")
        await real_append(self, kind, data)

    monkeypatch.setattr(Session, "append_event", broken)
    await _send(bot, client, "hello")
    assert client.sent_to[5100][-1] == "[run failed] storage error: disk full"
    session = manager.find_by_channel("discord:5100")
    assert session.state == "failed"
    assert manager.runs.active(session.id) is False and gated.specs == []


def _hold_settle(bot: DiscordBot, *, after_moves: bool) -> tuple[asyncio.Event, asyncio.Event]:
    """Gate the post-run moves: ``held`` is set when the settle reached the
    gate (before or after the relaying->idle moves); ``go`` releases it."""
    held, go = asyncio.Event(), asyncio.Event()
    real = bot._post_run_moves

    async def gated_moves(session: object) -> None:
        if after_moves:
            await real(session)
        held.set()
        await go.wait()
        if not after_moves:
            await real(session)

    bot._post_run_moves = gated_moves  # type: ignore[method-assign]
    return held, go


async def test_discord_stop_while_settling_answers_already_finishing(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    bot, _bus, manager, gated, client = await _gated_bot(cfg, monkeypatch)
    held, go = _hold_settle(bot, after_moves=False)
    await _send(bot, client, "long job")
    await gated.entered(0)
    session = manager.find_by_channel("discord:5100")
    gated.release(0)
    await asyncio.wait_for(held.wait(), 5)  # final published, settle pending
    await _send(bot, client, "/stop")
    assert client.sent_to[5100][-1] == f"the run in session {session.id} is already finishing"
    go.set()
    await bot.wait_turns()
    finals = [r for r in transcript_records(cfg, session.id) if r["kind"] == "agent_final"]
    assert [final["data"]["text"] for final in finals] == ["done 0"]
    assert session.state == "idle" and manager.runs.active(session.id) is False


async def test_discord_message_in_idle_to_flush_window_is_queued(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    bot, _bus, manager, gated, client = await _gated_bot(cfg, monkeypatch)
    held, go = _hold_settle(bot, after_moves=True)
    await _send(bot, client, "long job")
    await gated.entered(0)
    session = manager.find_by_channel("discord:5100")
    gated.release(0)
    await asyncio.wait_for(held.wait(), 5)
    assert session.state == "idle" and manager.runs.active(session.id)
    await _send(bot, client, "one more")
    assert client.sent_to[5100][-1] == _QUEUED_1
    go.set()
    await gated.entered(1)
    gated.release(1)
    await bot.wait_turns()
    assert len(gated.specs) == 2 and "one more" in gated.specs[1].prompt
    assert manager.runs.active(session.id) is False


async def test_discord_switch_from_running_then_chat_starts_target_turn(
    cfg: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    bot, _bus, manager, gated, client = await _gated_bot(cfg, monkeypatch, users="5101")
    await _send(bot, client, "long job")
    await gated.entered(0)
    running = manager.find_by_channel("discord:5100")
    target = await _web_session(manager)
    await _send(bot, client, f"/session {target.id}")
    await _send(bot, client, "work on B")
    await gated.entered(1)  # B's own turn started (not queued onto A)
    assert manager.runs.snapshot(running.id)["queued"] == 0
    users = [r for r in transcript_records(cfg, target.id) if r["kind"] == "user"]
    assert users[-1]["data"] == {"text": "work on B", "source": "discord"}
    gated.release(0)
    gated.release(1)
    await bot.wait_turns()
    await settle(1.0)
    shown = _shown(client, 5100)
    assert "done 0" in shown and "done 1" in shown  # both finals land in X
    assert running.id not in bot._session_channels  # A's stale mapping dropped
    assert bot._session_channels[target.id] == 5100
