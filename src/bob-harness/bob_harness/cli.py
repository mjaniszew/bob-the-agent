"""``bob-harness <command> [args]`` — terminal surface of the harness command layer.

``docker exec bob-the-agent bob-harness sessions`` (image wrapper
``/usr/local/bin/bob-harness``). The leading ``/`` is optional; no arguments
prints ``/help``. Every command except ``/clear`` is read-only over the data
volume: they only read ``meta.json`` / ``transcript.jsonl`` and
``SessionManager(cfg)`` creates nothing until a session is created (which no
command does). ``/clear <id>`` / ``/clear <status>`` permanently deletes
``sessions/<ID>/`` directories (busy sessions are refused; a running gateway
drops its cached copy on next lookup). ``/clear`` with no argument is a usage
error here: the terminal has no current session.

Exit codes: 0 ok, 1 command error (or not a command), 2 configuration error.
"""

from __future__ import annotations

import asyncio
import sys

from bob_harness.commands import CommandContext, default_registry
from bob_harness.config import load_config
from bob_harness.errors import ConfigError
from bob_harness.session_manager import SessionManager

__all__ = ["main"]


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv) or ["help"]
    text = " ".join(args)
    if not text.startswith("/"):
        text = "/" + text
    try:
        cfg = load_config()
    except (ConfigError, ValueError) as exc:
        print(
            f"bob-harness: configuration error: {exc}\n"
            "(the CLI loads the same config as the gateway; run it inside the "
            "bob-the-agent container, e.g. docker exec bob-the-agent bob-harness help)",
            file=sys.stderr,
        )
        return 2
    ctx = CommandContext(cfg=cfg, manager=SessionManager(cfg), surface="terminal")
    result = asyncio.run(default_registry().dispatch(text, ctx))
    if result is None:  # e.g. "bob-harness /etc/x" — not a command
        print(f"not a harness command: {text} — try: bob-harness help", file=sys.stderr)
        return 1
    print(result.text)
    if result.switch_session:
        print(
            f"\n(continue it in the web UI with /session {result.switch_session} "
            "or in Discord)"
        )
    return 0 if result.ok else 1


if __name__ == "__main__":
    sys.exit(main())
