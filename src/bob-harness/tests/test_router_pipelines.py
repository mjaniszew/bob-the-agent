"""Router pipeline field + deterministic detection (task test-long-running-tasks, Task 9)."""

from __future__ import annotations

from bob_harness.config import HarnessConfig
from bob_harness.router import (
    RouterBrain,
    _keyword_fallback,
    detect_pipeline,
    is_change_request,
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


def test_llm_pipeline_field_accepted(cfg: HarnessConfig) -> None:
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
    route = brain.route("analyse markets and save a report")
    assert (route.pipeline, route.agent, route.profile) == ("research", "hermes", "researcher")


def test_llm_pipeline_forces_matching_agent(cfg: HarnessConfig) -> None:
    brain = RouterBrain(
        cfg,
        model=make_fake_model([{"agent": "hermes", "task_title": "t", "pipeline": "coding"}]),
    )
    route = brain.route("build me an app")
    assert (route.pipeline, route.agent, route.profile) == ("coding", "opencode", None)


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


def test_is_change_request() -> None:
    assert is_change_request(SCENARIO3)
    assert is_change_request(SCENARIO3_FULL)
    assert is_change_request("add a logout button to the header")
    assert is_change_request("fix the login bug")
    assert not is_change_request("what is the status?")
    assert not is_change_request("thanks, looks good")
    assert not is_change_request("where are the files stored")
