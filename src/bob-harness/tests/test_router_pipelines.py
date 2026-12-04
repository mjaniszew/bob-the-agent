"""Router pipeline field + deterministic detection (task test-long-running-tasks, Task 9)."""

from __future__ import annotations

import pytest

from bob_harness.config import HarnessConfig
from bob_harness.router import (
    RouterBrain,
    _keyword_fallback,
    agent_ref_key,
    detect_pipeline,
    is_change_request,
    is_inquiry,
    lookup_agent_ref,
)
from tests.mocks.router_model import make_fake_model

# Verbatim from docs/tasks/test-long-running-tasks.md (scenario request texts).
SCENARIO1 = (
    "Create new Frontend + Backend project. Frontend needs to have authorization page, "
    "and home page with list of latest news. Frontend needs to be based on React with "
    "system design of your choice in order to already have some nice looking components. "
    "All data needs to come from Node.js backend. Backend does not need to have any "
    "database, and all data should be mock data with auth credentials configurable in "
    "config file as well as api endpoints serving mock data for news. Prepare "
    "implementation plan first, then do one round of code review on that plan, execute "
    "plan accoring to code review suggestions (if any), after final implementation do "
    "one more code review session and fixes if necessary. Use available agents."
)
SCENARIO2 = (
    "research latest news from global world, as well as from Poland, only news from last "
    "24 hours. Also check current stock markets (global, europe, poland), and perform "
    "analysis how found news can afect stock markets and Poland economy in next 30 days. "
    "Save final report as md file in results folder."
)
SCENARIO3 = (
    "make dark mode for entire interface with buttom on top of the header page to stich "
    "between light and dark."
)
SCENARIO3_FULL = "do additional feature for the project: " + SCENARIO3

_PROVIDER_DOWN = ["not json at all", "still not json"]


def test_detect_pipeline_keywords() -> None:
    assert detect_pipeline(SCENARIO1) == "coding"
    assert detect_pipeline(SCENARIO2) == "research"
    assert detect_pipeline(SCENARIO3) is None
    assert detect_pipeline(SCENARIO3_FULL) is None
    assert detect_pipeline("fix the login bug") is None
    assert detect_pipeline("research the topic and tell me") is None
    assert detect_pipeline("") is None


async def test_route_async_detects_pipeline_and_forces_agent(cfg: HarnessConfig) -> None:
    brain = RouterBrain(cfg, model=make_fake_model([{"agent": "hermes", "task_title": "x"}]))
    route = await brain.route_async(SCENARIO1)
    assert (route.pipeline, route.agent, route.profile) == ("coding", "opencode", None)
    route = await brain.route_async(SCENARIO2)
    assert (route.pipeline, route.agent, route.profile) == ("research", "hermes", "researcher")


def test_route_sync_detects_pipeline(cfg: HarnessConfig) -> None:
    brain = RouterBrain(cfg, model=make_fake_model([{"agent": "hermes", "task_title": "x"}]))
    route = brain.route(SCENARIO1)
    assert (route.pipeline, route.agent) == ("coding", "opencode")


async def test_provider_down_still_detects_pipelines(cfg: HarnessConfig) -> None:
    brain = RouterBrain(cfg, model=make_fake_model(_PROVIDER_DOWN))
    assert (await brain.route_async(SCENARIO1)).pipeline == "coding"
    route = await brain.route_async(SCENARIO2)
    assert (route.pipeline, route.agent) == ("research", "hermes")


_LONG = (
    "Please look into the main global and regional equity markets this week, gather "
    "several independent sources on interest rates, inflation prints and currency moves, "
    "then write up what this could mean for a small investor over the next month."
)


def test_llm_pipeline_field_accepted_for_substantial_text(cfg: HarnessConfig) -> None:
    assert len(_LONG) >= 200 and detect_pipeline(_LONG) is None
    brain = RouterBrain(
        cfg,
        model=make_fake_model(
            [
                {
                    "agent": "hermes",
                    "task_title": "t",
                    "profile": "researcher",
                    "pipeline": "research",
                }
            ]
        ),
    )
    route = brain.route(_LONG)
    assert (route.pipeline, route.agent, route.profile) == ("research", "hermes", "researcher")


def test_llm_pipeline_forces_matching_agent(cfg: HarnessConfig) -> None:
    brain = RouterBrain(
        cfg,
        model=make_fake_model([{"agent": "hermes", "task_title": "t", "pipeline": "coding"}]),
    )
    route = brain.route(_LONG)
    assert (route.pipeline, route.agent, route.profile) == ("coding", "opencode", None)


def test_llm_only_pipeline_ignored_for_short_text(cfg: HarnessConfig) -> None:
    """Accepted risk: a short turn never starts a multi-phase pipeline on the
    LLM's word alone (the deterministic detector still applies)."""
    brain = RouterBrain(
        cfg,
        model=make_fake_model(
            [{"agent": "hermes", "task_title": "t", "profile": "simple", "pipeline": "research"}]
        ),
    )
    route = brain.route("analyse markets and save a report")
    assert (route.pipeline, route.agent, route.profile) == (None, "hermes", "simple")


async def test_detector_wins_over_llm_pipeline(cfg: HarnessConfig) -> None:
    brain = RouterBrain(
        cfg,
        model=make_fake_model([{"agent": "hermes", "task_title": "t", "pipeline": "research"}]),
    )
    route = await brain.route_async(SCENARIO1)
    assert (route.pipeline, route.agent) == ("coding", "opencode")


def test_plain_turn_has_no_pipeline(cfg: HarnessConfig) -> None:
    brain = RouterBrain(cfg, model=make_fake_model([{"agent": "hermes", "task_title": "t"}]))
    assert brain.route("hello there").pipeline is None


def test_fallback_routes_feature_requests_to_opencode() -> None:
    assert _keyword_fallback(SCENARIO3)[0] == "opencode"
    assert _keyword_fallback(SCENARIO3_FULL)[0] == "opencode"


async def test_scenario3_provider_down_routes_to_opencode(cfg: HarnessConfig) -> None:
    brain = RouterBrain(cfg, model=make_fake_model(_PROVIDER_DOWN))
    route = await brain.route_async(SCENARIO3)
    assert (route.agent, route.pipeline) == ("opencode", None)


OPERATOR_SCENARIO3 = (
    "Invoke again same session as in scenarion no.1. through web ui, and ask to do "
    "additional feature for the project: make dark mode for entire interface with buttom "
    "on top of the header page to stich between light and dark."
)


@pytest.mark.parametrize(
    "text",
    [
        SCENARIO3,
        SCENARIO3_FULL,
        OPERATOR_SCENARIO3,
        "add a logout button to the header",
        "fix the login bug",
        "please also add a footer",
        "can you refactor the news endpoint",
    ],
)
def test_is_change_request_accepts(text: str) -> None:
    assert is_change_request(text)


@pytest.mark.parametrize(
    "text",
    [
        "make a summary of what was done",
        "what is the status?",
        "show me the code",
        "which page did you change?",
        "can you update me on progress",
        "thanks, looks good",
        "where are the files stored",
        "add a button?",
        "make it nicer",
        "fix the report page",
    ],
)
def test_is_change_request_rejects(text: str) -> None:
    assert not is_change_request(text)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("make a summary of what was done", True),
        ("what is the status?", True),
        ("show me the code", True),
        ("why did the build fail", True),
        ("run the tests and fix failures", False),
        (SCENARIO3, False),
    ],
)
def test_is_inquiry(text: str, expected: bool) -> None:
    assert is_inquiry(text) is expected


def test_agent_ref_key_and_legacy_lookup(cfg: HarnessConfig) -> None:
    default = cfg.agents.hermes.default_profile
    assert agent_ref_key(cfg, "opencode", None) == "opencode"
    assert agent_ref_key(cfg, "hermes", "researcher") == "hermes:researcher"
    assert agent_ref_key(cfg, "hermes", None) == f"hermes:{default}"
    refs = {"hermes": "legacy", "opencode": "oc"}
    assert lookup_agent_ref(cfg, refs, "opencode", None) == "oc"
    # legacy bare "hermes" ref only stands in for the default profile
    assert lookup_agent_ref(cfg, refs, "hermes", default) == "legacy"
    other = "researcher" if default != "researcher" else "simple"
    assert lookup_agent_ref(cfg, refs, "hermes", other) is None
    refs[f"hermes:{default}"] = "new"
    assert lookup_agent_ref(cfg, refs, "hermes", None) == "new"


async def test_finalize_pipeline_false_keeps_llm_agent_and_profile(cfg: HarnessConfig) -> None:
    """Scheduler / handoff turns never run pipelines: detection must not
    force their route onto a pipeline agent (and no pipeline is reported)."""
    brain = RouterBrain(
        cfg,
        model=make_fake_model([{"agent": "opencode", "task_title": "x", "pipeline": "research"}]),
    )
    route = await brain.route_async(SCENARIO2, finalize_pipeline=False)
    assert (route.agent, route.profile, route.pipeline) == ("opencode", None, None)
    brain = RouterBrain(
        cfg, model=make_fake_model([{"agent": "hermes", "profile": "simple", "task_title": "x"}])
    )
    route = await brain.route_async(SCENARIO1, finalize_pipeline=False)
    assert (route.agent, route.profile, route.pipeline) == ("hermes", "simple", None)
    # chat default unchanged
    route = await brain.route_async(SCENARIO1)
    assert (route.agent, route.pipeline) == ("opencode", "coding")


def test_route_sync_finalize_pipeline_false(cfg: HarnessConfig) -> None:
    brain = RouterBrain(cfg, model=make_fake_model([{"agent": "opencode", "task_title": "x"}]))
    route = brain.route(SCENARIO2, finalize_pipeline=False)
    assert (route.agent, route.profile, route.pipeline) == ("opencode", None, None)
