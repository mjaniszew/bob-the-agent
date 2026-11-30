"""bob-harness command layer: harness-level commands shared by every surface."""

from __future__ import annotations

from bob_harness.commands.builtin import default_registry
from bob_harness.commands.registry import (
    Command,
    CommandContext,
    CommandRegistry,
    CommandResult,
    Param,
)
from bob_harness.commands.status import build_status

__all__ = [
    "Command",
    "CommandContext",
    "CommandRegistry",
    "CommandResult",
    "Param",
    "build_status",
    "default_registry",
]
