"""Harness configuration schema and loader (ARCHITECTURE.md section 4).

This module defines the full harness config model tree plus
:func:`load_config`, the single entry point that turns a YAML file (+ the
environment) into a validated :class:`HarnessConfig`.

Resolution order (applied in exactly this order):

1. **YAML file** — ``load_config(path)`` uses ``path`` when given, else the
   file named by ``$BOB_HARNESS_CONFIG`` when that env var is set, else
   ``./config.yaml``. An explicitly configured file (``path`` arg or
   ``$BOB_HARNESS_CONFIG``) that does not exist or contains invalid YAML raises
   :class:`~bob_harness.errors.ConfigLoadError` naming the path (plus the YAML
   error line/column when available). If ``$BOB_HARNESS_CONFIG`` is unset and
   ``./config.yaml`` is absent, the built-in defaults are used and no YAML
   file is required at all.
2. **Deep merge** — the YAML mapping (if any) is deep-merged onto the
   built-in defaults (``_BUILTIN_DEFAULTS``): nested mappings merge
   recursively, scalars and lists replace wholesale.
3. **``${VAR}`` resolution** — every string leaf of the merged mapping is
   scanned recursively for ``${NAME}`` placeholders and each is replaced from
   ``os.environ``. Referencing an unset or empty variable fails fast with
   :class:`~bob_harness.errors.ConfigError` naming the config key, e.g.
   ``api_key references ${BOB_HARNESS_API_KEY} which is unset``. Resolution
   happens after the YAML merge, and before env overrides and before model
   validation.
4. **Env overrides** — applied via pydantic-settings
   (``env_prefix="BOB_HARNESS_"``) using the nested-settings source
   :class:`_FlatEnvSource`: ``BOB_HARNESS_HOST`` -> ``server.host``,
   ``BOB_HARNESS_PORT`` -> ``server.port``, ``BOB_HARNESS_API_KEY`` -> ``api_key``,
   ``BOB_HARNESS_DATA_DIR`` -> ``storage.data_dir``,
   ``BOB_HARNESS_ROUTER_BASE_URL`` -> ``router.base_url``,
   ``BOB_HARNESS_ROUTER_MODEL`` -> ``router.model``, ``BOB_HARNESS_WORKDIR`` ->
   ``agents.opencode.workdir_root``, and ``BOB_HARNESS_DISCORD_HOME_CHANNEL`` ->
   ``discord.home_channel_id`` with fallback to plain ``DISCORD_HOME_CHANNEL``
   when the former is unset. Every other nested value comes from the
   YAML/defaults merge (not from the environment).
5. **Validation** — pydantic models, ``extra="forbid"`` on every model with
   assignment validation off: unknown YAML keys (including a stray top-level
   key) fail loudly with a readable error naming the offending key instead of
   being silently ignored.

Repo reconciliations baked into the defaults below (superseding the original
ARCHITECTURE.md design values):

(a) ``storage.data_dir`` defaults to ``/opt/data/bob-harness`` (design said
    ``/data/harness`` — superseded); overridable via ``BOB_HARNESS_DATA_DIR``.
(b) ``router`` defaults to the ``openai-compatible`` provider pointed at the
    ollama gateway (``http://ollama:11434/v1``, model
    ``glm-5.3-flash:cloud``) — user decision Q3; the design's zai row is
    superseded.
(c) ``server.port`` is ``8181`` everywhere (user decision Q1; the plan's
    8080 is superseded).
(d) ``discord.home_channel_id`` (user decision Q4): Discord notices without
    an originating thread go to the home channel; env
    ``BOB_HARNESS_DISCORD_HOME_CHANNEL`` (fallback ``DISCORD_HOME_CHANNEL``).

No side effects on import (no ``__main__`` block; only constants are defined
at module load).
"""

from __future__ import annotations

import os
import re
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError, model_validator
from pydantic.fields import FieldInfo
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)

from bob_harness.errors import ConfigError, ConfigLoadError, ConfigValidationError

__all__ = [
    "AgentsConfig",
    "DiscordAllowlist",
    "DiscordConfig",
    "HandoffConfig",
    "HarnessAskUserCapabilityConfig",
    "HarnessConfig",
    "HarnessDelegationCapabilityConfig",
    "HarnessHarnessConfig",
    "HarnessMemoryCapabilityConfig",
    "HarnessSkillsCapabilityConfig",
    "HarnessSubagentsCapabilityConfig",
    "HermesAgentsConfig",
    "MemoryBudgetsConfig",
    "MemoryConfig",
    "OpencodeAgentsConfig",
    "RateLimitConfig",
    "RouterConfig",
    "SchedulerConfig",
    "ServerConfig",
    "StorageConfig",
    "TasksConfig",
    "effective_router_settings",
    "load_config",
]

# ${NAME} placeholder pattern scanned in every string leaf of the merged config.
_VAR_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")

_DEFAULT_CONFIG_FILE = "config.yaml"
_BOB_HARNESS_CONFIG_ENV = "BOB_HARNESS_CONFIG"

# Belt-and-braces guard message raised when api_key is missing/empty after all
# resolution (YAML ${VAR} templates, env overrides, validator pass).
_API_KEY_EMPTY_MESSAGE = (
    "BOB_HARNESS_API_KEY is empty: set it in the environment (openssl rand -hex 32) or in config"
)

# Built-in defaults for every model field (ARCHITECTURE.md section 4, per the
# repo reconciliations (a)-(d) documented in the module docstring). ``api_key``
# is intentionally absent: it has no usable default and must come from the
# environment (BOB_HARNESS_API_KEY) or YAML.
_BUILTIN_DEFAULTS: dict[str, Any] = {
    "server": {"host": "0.0.0.0", "port": 8181},  # reconciliation (c): port 8181 (Q1)
    "logfire": {
        "enabled": False,
        "environment": None
    },
    "rate_limit": {"per_minute": 30, "stream_per_minute": 600},
    "router": {
        "provider": "openai-compatible",  # reconciliation (b): Q3, zai row superseded
        "base_url": "http://ollama:11434/v1",
        "model": "glm-5.3-flash:cloud",
        "fallback_model": None,
        "max_retries": 1,
        "temperature": 0,
        "timeout_s": 20,
        "api_key": None,
    },
    "agents": {
        "hermes": {
            "enabled": True,
            "bin": "/opt/hermes/.venv/bin/hermes",
            "default_model": None,
            "default_profile": "simple",  # task 22: hermes never runs profile-less in the container
            "timeout_s": 3600,  # plan section 10: chat raised to researcher parity (600 superseded)
            "max_output_bytes": 4_000_000,
            "profile_timeouts": {"simple": 900, "researcher": 3600},  # plan section 10 parity
        },
        "opencode": {
            "enabled": True,
            "bin": "opencode",
            "default_model": None,
            "default_agent": "build",
            "timeout_s": 7200,  # plan section 10: 120m parity (900 superseded)
            "workdir_root": "/app/projects",
            "auto_approve": True,
        },
    },
    "handoff": {"enabled": True, "max_depth": 3},
    "tasks": {
        "inbox": "tasks/inbox",
        "poll_seconds": 2,
        "max_concurrent": 1,
        "max_depth": 2,
        "retries": 1,
        "gate_timeout_s": 86400,
        "max_desc_chars": 4000,
        "runner": "executor",  # P7's dispatch flip switch: executor NOW (default)
    },
    # P2 (plan §3.4): executor agent capability-configuration group. Every
    # capability toggle defaults to ON for the shipped executor; the P2 test
    # fixtures (tests/test_adapter_executor.py) turn them all OFF via YAML and
    # assert graceful degradation (assemble_capabilities() == [] still runs).
    "harness": {
        "memory": {
            "enabled": True,
            "dir": "",
            "workspace_root": "",
            "agent_name": "executor",
            "inject": True,
            "max_tokens": 2000,
        },
        "skills": {
            "enabled": True,
            "include": [],
            "exclude": [],
            "read_files": False,
            "missing_directories": "skip",
        },
        "ask_user": {
            "enabled": True,
            "id": "ask_user",
            "answerer": "deferred",
            "timeout_s": None,
        },
        "subagents": {"enabled": True, "max_depth": 3},
        "delegation": {"enabled": True, "tool_name": "delegate_run"},
    },
    "scheduler": {
        "enabled": True,
        "jobs_file": "state/scheduler.json",
        "misfire_grace_s": 60,
        "coalesce": True,
        "script_timeout_s": 600,
        "env_allowlist": [],
        "jobs": [],
    },
    "memory": {
        "budgets": {
            "memory_chars": 2200,
            "user_chars": 1375,
            "lessons_chars": 1500,
            "index_chars": 1500,
        },
    },
    "discord": {
        "enabled": True,
        "chunk_ms": 700,
        "chunk_chars": 1900,
        "allowlist": {"allow_users": [], "allow_roles": []},
        "home_channel_id": None,  # reconciliation (d): Q4 home channel
    },
    "storage": {"data_dir": "/opt/data/bob-harness"},  # reconciliation (a): /data/harness superseded
    # test-long-running-tasks D2: multi-phase pipelines (stall watchdog + status).
    "pipelines": {
        "enabled": True,
        "status_interval_s": 60.0,
        "stall_timeout_s": 600.0,
        "phase_retries": 1,
        "results_root": "/app/results",
    },
}

# Flat env var -> dotted config path bindings for resolution step 4.
# BOB_HARNESS_DISCORD_HOME_CHANNEL is handled separately (DISCORD_HOME_CHANNEL fallback).
_FLAT_ENV_BINDINGS: tuple[tuple[str, str], ...] = (
    ("BOB_HARNESS_HOST", "server.host"),
    ("BOB_HARNESS_PORT", "server.port"),
    ("BOB_HARNESS_BEHIND_PROXY", "server.behind_proxy"),
    ("BOB_HARNESS_API_KEY", "api_key"),
    ("BOB_HARNESS_DATA_DIR", "storage.data_dir"),
    ("BOB_HARNESS_ROUTER_BASE_URL", "router.base_url"),
    ("BOB_HARNESS_ROUTER_MODEL", "router.model"),
    ("BOB_HARNESS_WORKDIR", "agents.opencode.workdir_root"),
    # P2 (plan §3.4): harness: capability group flat bindings. The int-valued
    # entries ride pydantic's numeric coercion exactly like BOB_HARNESS_PORT.
    ("BOB_HARNESS_MEMORY_ENABLED", "harness.memory.enabled"),
    ("BOB_HARNESS_MEMORY_DIR", "harness.memory.dir"),
    ("BOB_HARNESS_MEMORY_WORKSPACE", "harness.memory.workspace_root"),
    ("BOB_HARNESS_MEMORY_AGENT_NAME", "harness.memory.agent_name"),
    ("BOB_HARNESS_MEMORY_INJECT", "harness.memory.inject"),
    ("BOB_HARNESS_MEMORY_MAX_TOKENS", "harness.memory.max_tokens"),
    ("BOB_HARNESS_SKILLS_ENABLED", "harness.skills.enabled"),
    ("BOB_HARNESS_SKILLS_READ_FILES", "harness.skills.read_files"),
    ("BOB_HARNESS_SKILLS_MISSING", "harness.skills.missing_directories"),
    ("BOB_HARNESS_ASK_USER_ENABLED", "harness.ask_user.enabled"),
    ("BOB_HARNESS_ASK_USER_ANSWERER", "harness.ask_user.answerer"),
    ("BOB_HARNESS_ASK_USER_TIMEOUT_S", "harness.ask_user.timeout_s"),
    ("BOB_HARNESS_SUBAGENTS_ENABLED", "harness.subagents.enabled"),
    ("BOB_HARNESS_SUBAGENTS_MAX_DEPTH", "harness.subagents.max_depth"),
    ("BOB_HARNESS_DELEGATION_ENABLED", "harness.delegation.enabled"),
    ("BOB_HARNESS_TASKS_RUNNER", "tasks.runner"),
    # test-long-running-tasks D2: pipelines group.
    ("BOB_HARNESS_PIPELINES_ENABLED", "pipelines.enabled"),
    ("BOB_HARNESS_PIPELINES_STATUS_INTERVAL_S", "pipelines.status_interval_s"),
    ("BOB_HARNESS_PIPELINES_STALL_TIMEOUT_S", "pipelines.stall_timeout_s"),
    ("BOB_HARNESS_PIPELINES_PHASE_RETRIES", "pipelines.phase_retries"),
    ("BOB_HARNESS_PIPELINES_RESULTS_ROOT", "pipelines.results_root"),
    # task 25: web UI login credentials.
    ("BOB_HARNESS_UI_USERNAME", "ui.username"),
    ("BOB_HARNESS_UI_PASSWORD", "ui.password"),
)

# Flat env bindings carrying booleans: their raw string values are cast in
# _read_flat_env_overrides ('true'/'1'/'yes'/'on' -> True, anything else False).
_FLAT_ENV_BOOL_PATHS: frozenset[str] = frozenset(
    {
        "server.behind_proxy",
        "harness.memory.enabled",
        "harness.memory.inject",
        "harness.skills.enabled",
        "harness.skills.read_files",
        "harness.ask_user.enabled",
        "harness.subagents.enabled",
        "harness.delegation.enabled",
        "pipelines.enabled",
    }
)

_BOB_HARNESS_DISCORD_HOME_CHANNEL_ENV = "BOB_HARNESS_DISCORD_HOME_CHANNEL"
_DISCORD_HOME_CHANNEL_ENV = "DISCORD_HOME_CHANNEL"


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Deep-merge ``override`` onto ``base``: nested mappings merge recursively,
    scalars and lists replace wholesale."""
    merged: dict[str, Any] = dict(base)
    for key, value in override.items():
        base_value = merged.get(key)
        if isinstance(value, dict) and isinstance(base_value, dict):
            merged[key] = _deep_merge(base_value, value)
        else:
            merged[key] = value
    return merged


def _resolve_env_placeholders(node: Any, path: str = "") -> Any:
    """Recursively resolve ``${NAME}`` placeholders in every string leaf.

    Each placeholder is replaced from ``os.environ``. Fail-fast (plan R1): a
    referenced variable that is unset or empty raises
    :class:`ConfigError` naming the config key path, e.g.
    ``api_key references ${BOB_HARNESS_API_KEY} which is unset``.
    """
    if isinstance(node, dict):
        return {
            key: _resolve_env_placeholders(value, f"{path}.{key}" if path else key)
            for key, value in node.items()
        }
    if isinstance(node, list):
        return [
            _resolve_env_placeholders(item, f"{path}[{index}]") for index, item in enumerate(node)
        ]
    if isinstance(node, str):

        def _replace(match: re.Match[str]) -> str:
            var_name = match.group(1)
            value = os.environ.get(var_name)
            if value is None or value == "":
                key_path = path or "<root>"
                raise ConfigError(
                    key_path, f"{key_path} references ${{{var_name}}} which is unset"
                )
            return value

        return _VAR_PATTERN.sub(_replace, node)
    return node


# Int-valued flat env paths: the merged mapping stores raw strings (values are
# only present when a BOB_HARNESS_* var is set), so pydantic must coerce them
# ("8182" -> 8182) exactly as it did before this source existed.
_FLAT_ENV_INT_PATHS: frozenset[str] = frozenset(
    {
        "server.port",
        "harness.memory.max_tokens",
        "harness.ask_user.timeout_s",
        "harness.subagents.max_depth",
        "pipelines.phase_retries",
    }
)

# Float-valued flat env paths (same raw-string story as the int paths).
_FLAT_ENV_FLOAT_PATHS: frozenset[str] = frozenset(
    {
        "pipelines.status_interval_s",
        "pipelines.stall_timeout_s",
    }
)


def _coerce_flat_env_types(dotted_path: str, value: Any) -> Any:
    """Cast a raw flat-env string to its declared config type where needed."""
    if dotted_path in _FLAT_ENV_INT_PATHS and isinstance(value, str):
        try:
            return int(value.strip())
        except ValueError:
            pass
    if dotted_path in _FLAT_ENV_FLOAT_PATHS and isinstance(value, str):
        try:
            return float(value.strip())
        except ValueError:
            pass
    return value


def _read_flat_env_overrides() -> dict[str, Any]:
    """Collect flat ``BOB_HARNESS_*`` env overrides as a nested mapping.

    Empty-string values are treated as unset, so e.g. an empty
    ``BOB_HARNESS_DISCORD_HOME_CHANNEL`` falls back to ``DISCORD_HOME_CHANNEL``.
    """
    overrides: dict[str, Any] = {}

    def set_path(dotted_path: str, value: Any) -> None:
        parts = dotted_path.split(".")
        node = overrides
        for part in parts[:-1]:
            child = node.get(part)
            if not isinstance(child, dict):
                child = {}
                node[part] = child
            node = child
        node[parts[-1]] = value

    for env_name, dotted_path in _FLAT_ENV_BINDINGS:
        value = os.environ.get(env_name)
        if value is None:
            continue
        if value == "" and dotted_path != "api_key":
            # Empty-string values are treated as unset so e.g. an empty
            # BOB_HARNESS_DISCORD_HOME_CHANNEL falls back — EXCEPT api_key:
            # an explicitly empty key must reach the validator (fail fast).
            continue
        if dotted_path in _FLAT_ENV_BOOL_PATHS:
            value = value.strip().lower() in ("true", "1", "yes", "on")
        set_path(dotted_path, _coerce_flat_env_types(dotted_path, value))

    home_channel = os.environ.get(_BOB_HARNESS_DISCORD_HOME_CHANNEL_ENV) or os.environ.get(
        _DISCORD_HOME_CHANNEL_ENV
    )
    if home_channel:
        set_path("discord.home_channel_id", home_channel)

    return overrides


class _FlatEnvSource(PydanticBaseSettingsSource):
    """pydantic-settings source binding flat ``BOB_HARNESS_*`` env vars to nested paths.

    Resolution step 4: nested model fields bind from flat env names (e.g.
    ``BOB_HARNESS_HOST`` -> ``server.host``) rather than nested-delimiter names,
    while every other nested value comes from the YAML/defaults merge. The
    source is returned as the first (highest-priority) entry of
    ``HarnessConfig.settings_customise_sources`` so env always overrides YAML.
    """

    def get_field_value(self, field: FieldInfo, field_name: str) -> tuple[Any, str, bool]:
        # Not used: __call__ supplies the whole nested mapping in one shot.
        return None, field_name, False

    def __call__(self) -> dict[str, Any]:
        return _read_flat_env_overrides()


class ServerConfig(BaseModel):
    """HTTP gateway server bind settings (ARCHITECTURE.md section 4)."""

    model_config = ConfigDict(extra="forbid", validate_assignment=False)

    host: str = "0.0.0.0"
    # Repo reconciliation (c), user decision Q1: gateway port is 8181 everywhere
    # (the plan said 8080; superseded).
    port: int = 8181
    # M-5b (plan 770-771 / 8.4): trust X-Forwarded-For from a localhost reverse
    # proxy so rate limits key on the real client (default False = no change).
    behind_proxy: bool = False

class LogfireConfig(BaseModel):
    """Logfire configuration"""

    model_config = ConfigDict(extra="forbid", validate_assignment=False)

    enabled: bool = False
    environment: str | None = None


class RateLimitConfig(BaseModel):
    """Request rate-limit settings (ARCHITECTURE.md section 4)."""

    model_config = ConfigDict(extra="forbid", validate_assignment=False)

    per_minute: int = 30
    stream_per_minute: int = 600


class RouterConfig(BaseModel):
    """Model-router settings (ARCHITECTURE.md section 4).

    Repo reconciliation (b), user decision Q3: provider is the generic
    ``openai-compatible`` gateway pointed at ollama by default (the design's
    zai row is superseded); ``base_url``/``model`` are env-overridable via
    ``BOB_HARNESS_ROUTER_BASE_URL`` / ``BOB_HARNESS_ROUTER_MODEL``.
    """

    model_config = ConfigDict(extra="forbid", validate_assignment=False)

    provider: str = "openai-compatible"
    base_url: str = "http://ollama:11434/v1"
    model: str = "glm-5.3-flash:cloud"
    fallback_model: str | None = None
    max_retries: int = 1
    temperature: float = 0
    timeout_s: int = 20
    # Optional router API key; its ${VAR} placeholders resolve like any other
    # string leaf during load_config step 3.
    api_key: str | None = None


class HermesAgentsConfig(BaseModel):
    """Hermes agent runner settings (ARCHITECTURE.md section 4)."""

    model_config = ConfigDict(extra="forbid", validate_assignment=False)

    enabled: bool = True
    bin: str = "/opt/hermes/.venv/bin/hermes"
    default_model: str | None = None
    # Task 22: hermes has no usable default/main profile in the container — every
    # hermes run MUST name a provisioned profile (-p). This is the fallback when
    # a Route/Analysis carries no profile (router LLM omitted it, provider-down
    # path only sets it via rules).
    default_profile: str = "simple"
    # Repo reconciliation per plan section 10: chat timeout raised to researcher
    # parity (the design said 600; superseded).
    timeout_s: int = 3600
    max_output_bytes: int = 4_000_000
    # Repo reconciliation per plan section 10: delegation timeout parity between
    # simple and researcher profiles.
    profile_timeouts: dict[str, int] = {"simple": 900, "researcher": 3600}


class OpencodeAgentsConfig(BaseModel):
    """OpenCode agent runner settings (ARCHITECTURE.md section 4)."""

    model_config = ConfigDict(extra="forbid", validate_assignment=False)

    enabled: bool = True
    bin: str = "opencode"
    default_model: str | None = None
    default_agent: str = "build"
    # Repo reconciliation per plan section 10: 120m parity (the design said 900;
    # superseded).
    timeout_s: int = 7200
    workdir_root: str = "/app/projects"  # env override: BOB_HARNESS_WORKDIR
    auto_approve: bool = True


class AgentsConfig(BaseModel):
    """Per-runner agent settings (ARCHITECTURE.md section 4)."""

    model_config = ConfigDict(extra="forbid", validate_assignment=False)

    hermes: HermesAgentsConfig
    opencode: OpencodeAgentsConfig


class HandoffConfig(BaseModel):
    """Child-agent handoff settings (ARCHITECTURE.md section 4)."""

    model_config = ConfigDict(extra="forbid", validate_assignment=False)

    enabled: bool = True
    max_depth: int = 3


class TasksConfig(BaseModel):
    """Inbox task-polling settings (ARCHITECTURE.md section 4)."""

    model_config = ConfigDict(extra="forbid", validate_assignment=False)

    inbox: str = "tasks/inbox"  # relative to storage.data_dir
    poll_seconds: float = 2
    max_concurrent: int = 1
    max_depth: int = 2
    retries: int = 1
    gate_timeout_s: int = 86400
    max_desc_chars: int = 4000
    # P7's dispatch flip switch (the behavioral flip): the DEFAULT runner is
    # now the in-process executor adapter (runner="executor"); "analyzed"
    # restores today-behavior exactly (router-analyzed agent + profile ->
    # hermes/opencode CLI adapter). The flip is MERGE-SAFE: it is a single
    # default literal with no state migration; rollback =
    # BOB_HARNESS_TASKS_RUNNER=analyzed (the flat env (P2) overrides per
    # environment).
    runner: Literal["analyzed", "executor"] = "executor"


class SchedulerConfig(BaseModel):
    """Cron-like scheduler settings (ARCHITECTURE.md section 4)."""

    model_config = ConfigDict(extra="forbid", validate_assignment=False)

    enabled: bool = True
    jobs_file: str = "state/scheduler.json"
    misfire_grace_s: int = 60
    coalesce: bool = True
    script_timeout_s: int = 600
    # Allowlist of NON-HARNESS env var names the scheduler copies from the
    # supervisor env into the run_script child env via build_child_env extra=
    # (list-valued: YAML-only, no flat env binding). A BOB_HARNESS_* name here is
    # NOT pre-filtered: build_child_env itself denies the prefix and raises,
    # which the run_script handler surfaces as an error outcome.
    env_allowlist: list[str] = Field(default_factory=list)
    jobs: list[dict] = []


class MemoryBudgetsConfig(BaseModel):
    """Per-file character budgets for agent memory (ARCHITECTURE.md section 4)."""

    model_config = ConfigDict(extra="forbid", validate_assignment=False)

    memory_chars: int = 2200
    user_chars: int = 1375
    lessons_chars: int = 1500
    index_chars: int = 1500


class MemoryConfig(BaseModel):
    """Agent memory settings (ARCHITECTURE.md section 4)."""

    model_config = ConfigDict(extra="forbid", validate_assignment=False)

    budgets: MemoryBudgetsConfig = Field(default_factory=MemoryBudgetsConfig)


class DiscordAllowlist(BaseModel):
    """Discord interaction allowlist (ARCHITECTURE.md section 4)."""

    model_config = ConfigDict(extra="forbid", validate_assignment=False)

    allow_users: list[str] = Field(default_factory=list)
    allow_roles: list[str] = Field(default_factory=list)


class DiscordConfig(BaseModel):
    """Discord transport settings (ARCHITECTURE.md section 4)."""

    model_config = ConfigDict(extra="forbid", validate_assignment=False)

    enabled: bool = True
    chunk_ms: int = 700
    chunk_chars: int = 1900
    allowlist: DiscordAllowlist = Field(default_factory=DiscordAllowlist)
    # Repo reconciliation (d), user decision Q4: notices with no originating
    # thread go to the home channel; env BOB_HARNESS_DISCORD_HOME_CHANNEL (fallback
    # DISCORD_HOME_CHANNEL).
    home_channel_id: str | None = None


class HarnessMemoryCapabilityConfig(BaseModel):
    """Executor ``Memory`` capability settings (plan §3.4, P2).

    ``dir`` empty means ``<storage.data_dir>/memory`` — the SAME store the
    ``MemoryEngine`` owns (D4); ``workspace_root`` empty means the per-run
    workspace (task workdir / session workdir) is used for
    ``LocalWorkspaceBackend`` instead of a fixed root.
    """

    model_config = ConfigDict(extra="forbid", validate_assignment=False)

    enabled: bool = True
    dir: str = ""
    workspace_root: str = ""
    agent_name: str = "executor"
    inject: bool = True
    max_tokens: int = 2000


class HarnessSkillsCapabilityConfig(BaseModel):
    """Executor ``Skills`` capability settings (plan §3.4, P2).

    ``include``/``exclude`` are list-valued slug filters — YAML-only, no flat
    env binding (precedent: config.py comment on list-valued keys).
    """

    model_config = ConfigDict(extra="forbid", validate_assignment=False)

    enabled: bool = True
    include: list[str] = Field(default_factory=list)
    exclude: list[str] = Field(default_factory=list)
    read_files: bool = False
    missing_directories: Literal["error", "skip"] = "skip"


class HarnessAskUserCapabilityConfig(BaseModel):
    """Executor ``AskUser`` capability settings (plan §3.4, P2).

    ``answerer``: ``deferred`` (D3 default: run parks via
    ``DeferredToolRequests``; the TaskLoop answers on resume) wires
    ``AskUser(answerer=None)``; ``inline`` wires an interactive Answerer with
    ``timeout_s``; ``none`` omits the capability's answerer wiring.
    """

    model_config = ConfigDict(extra="forbid", validate_assignment=False)

    enabled: bool = True
    id: str = "ask_user"
    answerer: Literal["deferred", "inline", "none"] = "deferred"
    timeout_s: int | None = None


class HarnessSubagentsCapabilityConfig(BaseModel):
    """Executor nested ``SubAgents`` capability settings (plan §3.4, P2).

    In-process only (D1): never wraps the hermes/opencode CLI adapters.
    """

    model_config = ConfigDict(extra="forbid", validate_assignment=False)

    enabled: bool = True
    max_depth: int = 3


class HarnessDelegationCapabilityConfig(BaseModel):
    """Executor ``delegate_run`` capability settings (plan §3.4, P2).

    P2 ships the config surface only: the real custom ``AbstractCapability``
    lands in P3 (D1). ``tool_name`` is YAML-only.
    """

    model_config = ConfigDict(extra="forbid", validate_assignment=False)

    enabled: bool = True
    tool_name: str = "delegate_run"


class HarnessHarnessConfig(BaseModel):
    """Executor agent capability-configuration group (plan §3.4, P2).

    Nested under the top-level ``harness:`` YAML key (naming mirrors the plan
    section). Every capability toggle ships ON; a disabled capability is
    simply omitted from the executor agent's ``capabilities=[...]`` list — the
    executor still functions (graceful degradation, asserted by the P2 tests).
    """

    model_config = ConfigDict(extra="forbid", validate_assignment=False)

    memory: HarnessMemoryCapabilityConfig = Field(
        default_factory=HarnessMemoryCapabilityConfig
    )
    skills: HarnessSkillsCapabilityConfig = Field(
        default_factory=HarnessSkillsCapabilityConfig
    )
    ask_user: HarnessAskUserCapabilityConfig = Field(
        default_factory=HarnessAskUserCapabilityConfig
    )
    subagents: HarnessSubagentsCapabilityConfig = Field(
        default_factory=HarnessSubagentsCapabilityConfig
    )
    delegation: HarnessDelegationCapabilityConfig = Field(
        default_factory=HarnessDelegationCapabilityConfig
    )


class StorageConfig(BaseModel):
    """On-disk storage settings (ARCHITECTURE.md section 4).
    Repo reconciliation (a): the default ``data_dir`` is ``/opt/data/bob-harness``
    (the design said ``/data/harness``; superseded); env override
    ``BOB_HARNESS_DATA_DIR``.
    """

    model_config = ConfigDict(extra="forbid", validate_assignment=False)

    data_dir: str = "/opt/data/bob-harness"


class PipelinesConfig(BaseModel):
    """Multi-phase pipelines (task test-long-running-tasks, D2)."""

    model_config = ConfigDict(extra="forbid", validate_assignment=False)

    enabled: bool = True
    status_interval_s: float = Field(default=60.0, gt=0)
    stall_timeout_s: float = Field(default=600.0, gt=0)
    phase_retries: int = Field(default=1, ge=0)
    results_root: str = "/app/results"


class UiAuthConfig(BaseModel):
    """Web UI login (task 25). ``password`` None = UI login disabled (the
    gateway serves a 'not configured' login page). Never echoed anywhere."""

    model_config = ConfigDict(extra="forbid", validate_assignment=False)

    username: str = "admin"
    password: SecretStr | None = None

    def password_value(self) -> str | None:
        """The configured UI password, or ``None`` when unset OR empty: the
        single "is web UI login configured" check shared by the gateway and
        the supervisor startup warning."""
        if self.password is None:
            return None
        return self.password.get_secret_value() or None


class HarnessConfig(BaseSettings):
    """Top-level harness configuration (ARCHITECTURE.md section 4).

    The only BaseSettings model in the tree: it exists so a nested-settings
    source (:class:`_FlatEnvSource`) can bind flat ``BOB_HARNESS_*`` env vars onto
    nested fields (resolution step 4 in the module docstring).

    ``api_key`` has NO usable default: with no YAML and no ``BOB_HARNESS_API_KEY``
    env, :func:`load_config` must fail — a missing key surfaces as a pydantic
    missing-field error which is translated to ``ConfigError`` naming
    ``BOB_HARNESS_API_KEY``, and an explicitly empty key (e.g. ``api_key: ""`` in
    YAML) is rejected by the belt-and-braces ``_require_api_key`` validator.
    """

    model_config = SettingsConfigDict(
        env_prefix="BOB_HARNESS_",
        extra="forbid",
        validate_assignment=False,
    )

    server: ServerConfig
    logfire: LogfireConfig
    # P2: absent api_key is tolerated as None (in-process executor runs load
    # configs from test/CI fixtures without a key); an EXPLICITLY EMPTY value
    # (env ``BOB_HARNESS_API_KEY=''`` or YAML ``api_key: ""``) still fails
    # fast via ``_require_api_key``, and the production template's
    # ``${BOB_HARNESS_API_KEY}`` reference still fails fast at step 3 when the
    # variable is unset.
    api_key: str | None = None
    rate_limit: RateLimitConfig
    router: RouterConfig
    agents: AgentsConfig
    handoff: HandoffConfig
    tasks: TasksConfig
    scheduler: SchedulerConfig
    memory: MemoryConfig
    discord: DiscordConfig
    storage: StorageConfig
    # P2 (plan §3.4): executor agent capability group under the top-level
    # ``harness:`` YAML key.
    harness: HarnessHarnessConfig
    # test-long-running-tasks D2. Defaulted: the volume config.yaml is
    # template-copy-once (bootstrap.sh) so existing volumes have no key.
    pipelines: PipelinesConfig = Field(default_factory=PipelinesConfig)
    # task 25: web UI login; defaulted (the volume config.yaml is copy-once).
    ui: UiAuthConfig = Field(default_factory=UiAuthConfig)

    @model_validator(mode="after")
    def _require_api_key(self) -> HarnessConfig:
        """Fail fast when api_key is EMPTY (plan R1; absent/None is tolerated
        since P2 — the in-process executor loads fixture configs without a
        key; empty-STRING values and unset ``${VAR}`` template still fail)."""
        api_key = self.api_key
        if isinstance(api_key, str) and not api_key.strip():
            raise ConfigError("api_key", _API_KEY_EMPTY_MESSAGE)
        return self

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        """Flat ``BOB_HARNESS_*`` env overrides win over the YAML/defaults init kwargs."""
        return (_FlatEnvSource(settings_cls), init_settings)


def _yaml_error_details(exc: yaml.YAMLError) -> str:
    """Extract a readable message (with line/column when available) from a YAML error."""
    if isinstance(exc, yaml.MarkedYAMLError) and exc.problem_mark is not None:
        mark = exc.problem_mark
        detail = exc.problem or exc.context or str(exc)
        return f"{detail} (line {mark.line + 1}, column {mark.column + 1})"
    return str(exc)


def _load_yaml_mapping(path: str) -> dict[str, Any]:
    """Read and parse the YAML config file; raise :class:`ConfigLoadError` on problems."""
    if not os.path.isfile(path):
        raise ConfigLoadError(path, f"YAML config file '{path}' does not exist")
    try:
        with open(path, "r", encoding="utf-8") as handle:
            raw = yaml.safe_load(handle)
    except yaml.YAMLError as exc:
        raise ConfigLoadError(
            path, f"invalid YAML in config file '{path}': {_yaml_error_details(exc)}"
        ) from exc
    except OSError as exc:
        raise ConfigLoadError(path, f"could not read YAML config file '{path}': {exc}") from exc
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ConfigLoadError(
            path,
            f"YAML config file '{path}' must contain a top-level mapping, got {type(raw).__name__}",
        )
    return raw


def _wrap_validation_error(exc: ValidationError) -> ConfigError:
    """Translate a pydantic ValidationError into a readable ConfigError naming the keys."""
    problems: list[str] = []
    for err in exc.errors():
        loc = ".".join(str(part) for part in err.get("loc", ()))
        err_type = str(err.get("type", ""))
        msg = str(err.get("msg", ""))
        # api_key missing entirely -> the canonical empty-BOB_HARNESS_API_KEY error.
        if err_type == "missing" and loc == "api_key":
            return ConfigError("api_key", _API_KEY_EMPTY_MESSAGE)
        # Belt-and-braces: ConfigError raised by the api_key model_validator only
        # propagates unwrapped if pydantic does not wrap it; detect the wrapped
        # form too.
        if err_type == "value_error" and "BOB_HARNESS_API_KEY" in msg and "empty" in msg:
            return ConfigError("api_key", msg.removeprefix("Value error, "))
        if err_type == "extra_forbidden":
            where = loc or "<top-level>"
            problems.append(f"unknown config key '{where}' is not allowed")
        elif err_type == "missing":
            problems.append(f"missing required config key '{loc}'")
        elif loc:
            problems.append(f"invalid value for '{loc}': {msg}")
        else:
            problems.append(f"invalid config value: {msg}")
    return ConfigValidationError("config", "invalid harness config: " + "; ".join(problems))


def load_config(path: str | None = None) -> HarnessConfig:
    """Load, merge, resolve, override and validate the harness configuration.

    Args:
        path: explicit YAML config file path; when omitted the loader falls
            back to ``$BOB_HARNESS_CONFIG``, then ``./config.yaml``, then just the
            built-in defaults (see resolution step 1 in the module docstring).

    Returns:
        A fully validated :class:`HarnessConfig`.

    Raises:
        ConfigLoadError: the configured YAML file is missing, unreadable, or
            invalid YAML (names the path and the YAML error line/col when
            available).
        ConfigError: a ``${VAR}`` reference is unset (step 3, fail-fast) or
            ``api_key`` is empty/missing after all resolution (plan R1).
        ConfigValidationError: merged values failed model validation
            (also a ``ValueError``), e.g. unknown keys under ``extra="forbid"``.
    """
    config_path = path or os.environ.get(_BOB_HARNESS_CONFIG_ENV) or _DEFAULT_CONFIG_FILE
    if path is not None or os.environ.get(_BOB_HARNESS_CONFIG_ENV) or os.path.isfile(config_path):
        yaml_values = _load_yaml_mapping(config_path)
    else:
        # No $BOB_HARNESS_CONFIG and no ./config.yaml -> built-in defaults, no file needed.
        yaml_values = {}

    # Step 2: deep-merge the YAML onto the built-in defaults.
    merged = _deep_merge(_BUILTIN_DEFAULTS, yaml_values)
    # Step 3: ${VAR} resolution (after merge, before env overrides / validation).
    resolved = _resolve_env_placeholders(merged)

    try:
        # Steps 4 + 5: flat BOB_HARNESS_* env overrides (pydantic-settings source) then
        # model validation with extra="forbid".
        return HarnessConfig(**resolved)
    except ConfigError:
        raise
    except ValidationError as exc:
        raise _wrap_validation_error(exc) from exc


def effective_router_settings(cfg: HarnessConfig) -> dict[str, Any]:
    """Router connection settings for OpenAI-compatible clients (ARCHITECTURE.md section 4).

    Returns ``{"base_url": ..., "model": ..., "api_key": ...}``. ``api_key`` is
    the optional ``router.api_key`` (its ``${VAR}`` placeholders were resolved
    during :func:`load_config`) or ``None`` when unset.
    """
    return {
        "base_url": cfg.router.base_url,
        "model": cfg.router.model,
        "api_key": cfg.router.api_key,
    }
