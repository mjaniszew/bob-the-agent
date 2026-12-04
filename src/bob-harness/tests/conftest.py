"""Shared pytest fixtures for the bob-harness test suite."""

from __future__ import annotations

import importlib
import os
import types
from collections.abc import Iterator
from pathlib import Path

import pytest

from bob_harness.config import HarnessConfig, load_config

# P0: silence the pydantic-ai v2 import banner before any pydantic-ai import - plan risk row 10
os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")

_CONFIG_ENV_VARS = (
    "BOB_HARNESS_CONFIG",
    "BOB_HARNESS_API_KEY",
    "BOB_HARNESS_HOST",
    "BOB_HARNESS_PORT",
    "BOB_HARNESS_DATA_DIR",
    "BOB_HARNESS_ROUTER_BASE_URL",
    "BOB_HARNESS_ROUTER_MODEL",
    "BOB_HARNESS_WORKDIR",
    "BOB_HARNESS_ROUTER_API_KEY",
    "BOB_HARNESS_DISCORD_HOME_CHANNEL",
    "DISCORD_HOME_CHANNEL",
    "DISCORD_BOT_TOKEN",
    "DISCORD_ALLOWED_USERS",
    "DISCORD_ALLOWED_ROLES",
    "BOB_HARNESS_PIPELINES_ENABLED",
    "BOB_HARNESS_PIPELINES_STATUS_INTERVAL_S",
    "BOB_HARNESS_PIPELINES_STALL_TIMEOUT_S",
    "BOB_HARNESS_PIPELINES_PHASE_RETRIES",
    "BOB_HARNESS_PIPELINES_RESULTS_ROOT",
    "BOB_HARNESS_UI_USERNAME",
    "BOB_HARNESS_UI_PASSWORD",
)

# Web UI login credentials set by ``tmp_volume`` (task 25).
UI_USER = "admin"
UI_PASSWORD = "test-pass-456"


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    for name in _CONFIG_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    yield


@pytest.fixture
def tmp_volume(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    volume = tmp_path / "bob-harness"
    monkeypatch.setenv("BOB_HARNESS_DATA_DIR", str(volume))
    monkeypatch.setenv("BOB_HARNESS_API_KEY", "test-key-123")
    monkeypatch.setenv("BOB_HARNESS_UI_USERNAME", UI_USER)
    monkeypatch.setenv("BOB_HARNESS_UI_PASSWORD", UI_PASSWORD)
    return volume


@pytest.fixture
def cfg(tmp_volume: Path) -> HarnessConfig:
    return load_config()


@pytest.fixture
def supervisor_module() -> types.ModuleType:
    return importlib.import_module("bob_harness.supervisor")
