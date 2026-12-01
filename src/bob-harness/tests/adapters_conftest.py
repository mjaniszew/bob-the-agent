"""Adapter test doubles and helpers (explicitly imported; NOT an auto-conftest).

Provides fake subprocess-like objects for adapter run-stream tests (no real
spawns) plus a :func:`install_fake_spawn` monkeypatch helper that intercepts
``bob_harness.adapters.base.start_process`` so the adapters' REAL ``_spawn`` paths
(build env allowlist, cwd) run while the child creation is captured.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

FIXTURES_DIR = Path(__file__).parent / "fixtures"


class FakeStream:
    """Minimal async-iterable byte stream mimicking a subprocess pipe."""

    def __init__(self, chunks: list[bytes]) -> None:
        self._chunks = list(chunks)

    def __aiter__(self) -> FakeStream:
        return self

    async def __anext__(self) -> bytes:
        if not self._chunks:
            raise StopAsyncIteration
        return self._chunks.pop(0)

    async def read(self) -> bytes:
        """Drain to EOF (matches asyncio StreamReader semantics for tasks)."""
        data = b"".join(self._chunks)
        self._chunks = []
        return data


class FakeProc:
    """Stand-in for asyncio.subprocess.Process fed from scripted lines."""

    def __init__(
        self,
        stdout_chunks: list[bytes],
        stderr_chunks: bytes | list[bytes] = b"",
        exit_code: int = 0,
    ) -> None:
        self.stdout = FakeStream(stdout_chunks)
        stderr_list = []
        if isinstance(stderr_chunks, list):
            stderr_list = list(stderr_chunks)
        elif stderr_chunks:
            stderr_list = [stderr_chunks]
        self.stderr = FakeStream(stderr_list)
        self.returncode: int | None = None
        self._exit_code = exit_code
        self.pid = 424242

    async def wait(self) -> int:
        self.returncode = self._exit_code
        return self.returncode


def fixture_bytes(name: str) -> bytes:
    return (FIXTURES_DIR / name).read_bytes()


def fixture_lines(name: str) -> list[bytes]:
    """Fixture bytes split into keepends lines (CRLF artifacts preserved)."""
    return fixture_bytes(name).splitlines(keepends=True)


async def collect(stream: Any) -> list[Any]:
    """Collect an adapter's async-generator stream into a plain list."""
    return [item async for item in stream]


def install_fake_start_process(
    monkeypatch: pytest.MonkeyPatch,
    proc: FakeProc,
) -> list[dict[str, Any]]:
    """Patch ``base.start_process`` to return ``proc`` and record every call.

    Returns the list of ``{"argv", "cwd", "env"}`` capture dicts. The adapters
    resolve ``base.start_process`` on the module attribute at call time, so the
    patch intercepts the real ``_spawn`` path (env/cwd assembly still runs).
    """
    from bob_harness.adapters import base as base_module

    calls: list[dict[str, Any]] = []

    async def fake_start_process(argv: list[str], cwd: Any, env: Any) -> tuple[Any, bool]:
        calls.append({"argv": list(argv), "cwd": cwd, "env": dict(env or {})})
        return proc, True

    monkeypatch.setattr(base_module, "start_process", fake_start_process)
    return calls


def qf_masked(argv: list[str]) -> list[str]:
    """Replace the ``--query-file`` value (temp path varies) with ``<QF>``."""
    masked = list(argv)
    for index, part in enumerate(masked):
        if part == "--query-file" and index + 1 < len(masked):
            masked[index + 1] = "<QF>"
    return masked


def opencode_ndjson(
    messages: list[list[tuple[str, str]]],
    session: str = "ses_e2f00000000ffeMultiStepRun01",
) -> list[bytes]:
    """Synthesize opencode 1.18 ``--format json`` NDJSON lines (F5).

    ``messages`` is one list per assistant message (= one step); each item is
    ``("text", <text>)`` or ``("tool", <bash command>)``. Every step is wrapped
    in ``step_start`` .. ``step_finish`` (reason ``tool-calls`` when the step
    used a tool, else ``stop``) and every part carries its own part id plus
    the step's ``messageID``, mirroring ``opencode-events.jsonl``.
    """
    lines: list[dict[str, Any]] = []
    ts = 1794600000000
    counter = 0

    def pid() -> str:
        nonlocal counter
        counter += 1
        return f"prt_1d2f{counter:04d}001PartIdAbcdefgh"

    for index, items in enumerate(messages):
        msg = f"msg_1d2f{index:04d}001MessageIdAbcdef"
        base = {"sessionID": session}
        lines.append(
            {
                "type": "step_start",
                "timestamp": ts,
                **base,
                "part": {"id": pid(), "messageID": msg, **base, "type": "step-start"},
            }
        )
        used_tool = False
        for kind, value in items:
            ts += 100
            if kind == "text":
                lines.append(
                    {
                        "type": "text",
                        "timestamp": ts,
                        **base,
                        "part": {
                            "id": pid(),
                            "messageID": msg,
                            **base,
                            "type": "text",
                            "text": value,
                            "time": {"start": ts - 90, "end": ts - 10},
                        },
                    }
                )
            else:
                used_tool = True
                lines.append(
                    {
                        "type": "tool_use",
                        "timestamp": ts,
                        **base,
                        "part": {
                            "type": "tool",
                            "tool": "bash",
                            "callID": f"call_{counter}",
                            "state": {
                                "status": "completed",
                                "input": {"command": value},
                                "output": "ok\n",
                                "title": value,
                                "time": {"start": ts - 90, "end": ts - 10},
                            },
                            "id": pid(),
                            **base,
                            "messageID": msg,
                        },
                    }
                )
        ts += 100
        lines.append(
            {
                "type": "step_finish",
                "timestamp": ts,
                **base,
                "part": {
                    "id": pid(),
                    "reason": "tool-calls" if used_tool else "stop",
                    "messageID": msg,
                    **base,
                    "type": "step-finish",
                    "tokens": {
                        "total": 100,
                        "input": 80,
                        "output": 20,
                        "reasoning": 0,
                        "cache": {"write": 0, "read": 0},
                    },
                    "cost": 0,
                },
            }
        )
    return [(json.dumps(line) + "\n").encode() for line in lines]
