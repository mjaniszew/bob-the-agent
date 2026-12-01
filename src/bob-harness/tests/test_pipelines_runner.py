"""PipelineRunner (task test-long-running-tasks, Tasks 7-8)."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

from bob_harness.adapters.base import RunSpec, StreamEvent
from bob_harness.persist import read_jsonl
from bob_harness.pipelines.runner import PipelineRunner, load_pipeline_state, results_dir_for


class PhaseAdapter:
    """Replies per role (spec.agent or spec.profile); optional on_run side effect."""

    def __init__(self, replies, on_run=None, ref="ses_1", hang_first=False, delay=0.0):
        self.replies = {k: list(v) if isinstance(v, list) else [v] for k, v in replies.items()}
        self.on_run, self.ref, self.hang_first, self.delay = on_run, ref, hang_first, delay
        self.specs: list[RunSpec] = []

    async def run(self, spec):
        self.specs.append(spec)
        role = spec.agent or spec.profile
        yield StreamEvent(kind="started", session_ref=self.ref)
        if self.hang_first and len(self.specs) == 1:
            await asyncio.sleep(3600)
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.on_run:
            self.on_run(spec)
        yield StreamEvent(kind="tool", tool_name="bash", tool_brief=f"{role} tool")
        queue = self.replies[role]
        text = queue.pop(0) if len(queue) > 1 else queue[0]
        yield StreamEvent(kind="final", final_text=text, session_ref=self.ref)


def _runner(cfg, tmp_path, kind, adapter, refs, **kw):
    async def record(key, ref):
        refs[key] = ref

    return PipelineRunner(
        cfg,
        kind=kind,
        session_id="SESSAAAA",
        session_dir=tmp_path / "s",
        workdir=str(tmp_path / "w"),
        results_dir=str(tmp_path / "r"),
        resolve_adapter=lambda name: adapter,
        record_ref=record,
        **kw,
    )


def _touch(spec):
    if spec.agent == "build":
        Path(spec.workdir, "src").mkdir(parents=True, exist_ok=True)
        Path(spec.workdir, "src", "app.js").write_text("x")


PLAN = "1. step\n" * 40


async def test_coding_pipeline_phases_roles_artifacts_and_state(cfg, tmp_path):
    refs: dict = {}
    ad = PhaseAdapter(
        {"plan": PLAN, "code-reviewer": ["NO_ISSUES", "1. bug in app.js"], "build": "done"},
        on_run=_touch,
    )
    (tmp_path / "s").mkdir()
    events = [
        e async for e in _runner(cfg, tmp_path, "coding", ad, refs).run(RunSpec(prompt="REQ"))
    ]
    assert [s.agent for s in ad.specs] == [
        "plan",
        "code-reviewer",
        "build",
        "code-reviewer",
        "build",
    ]
    assert ad.specs[0].resume_ref is None and {s.resume_ref for s in ad.specs[1:]} == {"ses_1"}
    assert all(s.workdir == str(tmp_path / "w") and s.profile is None for s in ad.specs)
    assert (tmp_path / "w" / "docs" / "PLAN.md").read_text().startswith("1. step")
    assert (tmp_path / "w" / "docs" / "PLAN_REVIEW.md").read_text() == "NO_ISSUES"
    assert (tmp_path / "w" / "docs" / "CODE_REVIEW.md").exists()
    assert (tmp_path / "s" / "pipeline" / "run1-implement.md").read_text() == "done"
    assert events[-1].kind == "final" and "docs/PLAN.md" in events[-1].final_text
    assert events[-1].session_ref is None  # refs go through record_ref only
    assert sum(e.kind in ("final", "failed") for e in events) == 1
    assert any(e.kind == "tool" and e.tool_brief == "plan tool" for e in events)
    statuses = [e.text for e in events if e.kind == "system"]
    assert all(t.startswith("[status] ") for t in statuses)
    assert any("[status] phase plan started" in t for t in statuses)
    assert any("[status] phase fix finished" in t for t in statuses)
    run = load_pipeline_state(tmp_path / "s")["runs"][-1]
    assert run["status"] == "done"
    assert [p["name"] for p in run["phases"]] == [
        "plan",
        "review_plan",
        "implement",
        "review_code",
        "fix",
    ]
    assert refs == {"opencode": "ses_1"}
    rows = read_jsonl(Path(cfg.storage.data_dir) / "state" / "pipelines.jsonl")
    assert [r["phase"] for r in rows] == ["plan", "review_plan", "implement", "review_code", "fix"]
    assert {r["session_id"] for r in rows} == {"SESSAAAA"}
    assert {r["pipeline"] for r in rows} == {"coding"}


async def test_fix_skipped_when_code_review_clean(cfg, tmp_path):
    ad = PhaseAdapter({"plan": PLAN, "code-reviewer": "NO_ISSUES", "build": "done"}, on_run=_touch)
    (tmp_path / "s").mkdir()
    _ = [e async for e in _runner(cfg, tmp_path, "coding", ad, {}).run(RunSpec(prompt="REQ"))]
    assert [s.agent for s in ad.specs] == ["plan", "code-reviewer", "build", "code-reviewer"]
    phases = load_pipeline_state(tmp_path / "s")["runs"][-1]["phases"]
    assert phases[-1] == {**phases[-1], "name": "fix", "status": "skipped"}


async def test_research_pipeline_profiles_and_report_path(cfg, tmp_path):
    def write(spec):
        r = tmp_path / "r"
        r.mkdir(exist_ok=True)
        if spec.profile == "researcher":
            name = "report.md"
        else:
            name = (
                "materials-news.md"
                if "materials-news.md" in spec.prompt
                else "materials-markets.md"
            )
        (r / name).write_text("# x\n" + "y" * 2000)

    ad = PhaseAdapter({"simple": "saved", "researcher": "saved report"}, on_run=write)
    (tmp_path / "s").mkdir()
    refs: dict = {}
    events = [
        e async for e in _runner(cfg, tmp_path, "research", ad, refs).run(RunSpec(prompt="REQ"))
    ]
    assert [s.profile for s in ad.specs] == ["simple", "simple", "researcher"]
    assert all(s.agent is None for s in ad.specs)
    assert all(s.resume_ref is None for s in ad.specs)  # fresh hermes session per phase
    assert str(tmp_path / "r" / "report.md") in events[-1].final_text
    assert refs == {"hermes:simple": "ses_1", "hermes:researcher": "ses_1"}


async def test_failed_phase_fails_pipeline_with_one_terminal(cfg, tmp_path):
    cfg.pipelines.phase_retries = 0

    class Failing:
        async def run(self, spec):
            yield StreamEvent(kind="failed", error="opencode exited with code 1: boom")

    (tmp_path / "s").mkdir()
    events = [
        e async for e in _runner(cfg, tmp_path, "coding", Failing(), {}).run(RunSpec(prompt="REQ"))
    ]
    assert [e.kind for e in events if e.kind in ("final", "failed")] == ["failed"]
    assert (
        "failed at phase plan after 1 attempt(s): opencode exited with code 1" in events[-1].error
    )
    run = load_pipeline_state(tmp_path / "s")["runs"][-1]
    assert run["status"] == "failed" and run["phases"][0]["status"] == "failed"


async def test_cancel_marks_run_cancelled(cfg, tmp_path):
    ad = PhaseAdapter({"plan": PLAN}, hang_first=True)
    (tmp_path / "s").mkdir()

    async def consume():
        async for _ in _runner(cfg, tmp_path, "coding", ad, {}).run(RunSpec(prompt="REQ")):
            pass

    task = asyncio.create_task(consume())
    await asyncio.sleep(0.2)
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    run = load_pipeline_state(tmp_path / "s")["runs"][-1]
    assert run["status"] == "cancelled"


async def test_hermes_phase_kept_alive_by_profile_file_activity(cfg, tmp_path):
    """Hermes prints nothing until the end of a run: profile log / state.db
    activity must keep a silent hermes phase from being stall-killed."""
    cfg.pipelines.stall_timeout_s = 0.3
    home = tmp_path / "hermes"
    logs = home / "profiles" / "simple" / "logs"
    logs.mkdir(parents=True)
    (home / "profiles" / "simple" / "state.db").write_text("x")

    class SilentHermes:
        def __init__(self):
            self.specs = []

        async def run(self, spec):
            self.specs.append(spec)
            if len(self.specs) == 1:  # silent 1s, but the profile log keeps growing
                for i in range(10):
                    await asyncio.sleep(0.1)
                    (logs / "agent.log").write_text(str(i) + str(time.time()))
            r = tmp_path / "r"
            r.mkdir(exist_ok=True)
            for name in ("materials-news.md", "materials-markets.md", "report.md"):
                (r / name).write_text("y" * 2000)
            yield StreamEvent(kind="chunk", text="saved")
            yield StreamEvent(kind="final", final_text="saved", session_ref="h_1")

    ad = SilentHermes()
    (tmp_path / "s").mkdir()
    events = [
        e
        async for e in _runner(cfg, tmp_path, "research", ad, {}, hermes_home=str(home)).run(
            RunSpec(prompt="REQ")
        )
    ]
    texts = [e.text for e in events if e.kind == "system"]
    assert not any("stepping in" in t for t in texts), texts
    assert len(ad.specs) == 3
    assert events[-1].kind == "final"


def test_results_dir_for(cfg):
    from datetime import date

    assert results_dir_for(cfg, "SESSAAAA", date(2026, 12, 1)) == (
        f"{cfg.pipelines.results_root}/2026-12-01/SESSAAAA"
    )


# --------------------------------------------------------------------------
# Task 8: step-in (retries, stall resume), periodic status, follow-up runs
# --------------------------------------------------------------------------


async def test_stall_steps_in_and_resumes_same_opencode_session(cfg, tmp_path):
    cfg.pipelines.stall_timeout_s = 0.4
    ad = PhaseAdapter(
        {"plan": PLAN, "code-reviewer": "NO_ISSUES", "build": "done"},
        on_run=_touch,
        hang_first=True,
    )
    (tmp_path / "s").mkdir()
    events = [e async for e in _runner(cfg, tmp_path, "coding", ad, {}).run(RunSpec(prompt="REQ"))]
    texts = [e.text for e in events if e.kind == "system"]
    assert any(
        t.startswith("[status] stepping in: phase plan attempt 1 failed (stalled") for t in texts
    )
    assert any("retrying with --session ses_1" in t for t in texts)
    assert ad.specs[1].agent == "plan" and ad.specs[1].resume_ref == "ses_1"
    assert "Previous attempt problem: stalled" in ad.specs[1].prompt
    assert events[-1].kind == "final"
    plan = load_pipeline_state(tmp_path / "s")["runs"][-1]["phases"][0]
    assert plan["status"] == "done" and plan["attempts"] == 2
    rows = read_jsonl(Path(cfg.storage.data_dir) / "state" / "pipelines.jsonl")
    assert [(r["phase"], r["status"]) for r in rows[:2]] == [("plan", "retrying"), ("plan", "done")]


async def test_validator_failure_retries_with_reason_then_fails_pipeline(cfg, tmp_path):
    ad = PhaseAdapter(
        {"plan": PLAN, "code-reviewer": "NO_ISSUES", "build": "done"}
    )  # build writes nothing
    (tmp_path / "s").mkdir()
    (tmp_path / "w").mkdir()
    events = [e async for e in _runner(cfg, tmp_path, "coding", ad, {}).run(RunSpec(prompt="REQ"))]
    impl = [s for s in ad.specs if s.agent == "build"]
    assert len(impl) == 2 and "Previous attempt problem:" in impl[1].prompt
    assert events[-1].kind == "failed"
    assert "failed at phase implement after 2 attempt(s)" in events[-1].error
    assert load_pipeline_state(tmp_path / "s")["runs"][-1]["status"] == "failed"


async def test_periodic_status_while_phase_runs(cfg, tmp_path):
    cfg.pipelines.status_interval_s = 0.1
    ad = PhaseAdapter(
        {"plan": PLAN, "code-reviewer": "NO_ISSUES", "build": "done"}, on_run=_touch, delay=0.45
    )
    (tmp_path / "s").mkdir()
    events = [e async for e in _runner(cfg, tmp_path, "coding", ad, {}).run(RunSpec(prompt="REQ"))]
    running = [e.text for e in events if "[status] plan: running" in (e.text or "")]
    assert len(running) >= 2
    assert all(e.kind == "system" for e in events if "running" in (e.text or ""))
    assert "last activity: model thinking" in running[0]


async def test_follow_up_run_uses_suffix_and_prior_ref(cfg, tmp_path):
    ad = PhaseAdapter({"plan": PLAN, "code-reviewer": "NO_ISSUES", "build": "done"}, on_run=_touch)
    (tmp_path / "s").mkdir()
    _ = [e async for e in _runner(cfg, tmp_path, "coding", ad, {}).run(RunSpec(prompt="REQ"))]
    ad.specs.clear()
    events = [
        e
        async for e in _runner(cfg, tmp_path, "coding", ad, {}, follow_up=True).run(
            RunSpec(prompt="dark mode", resume_ref="ses_1")
        )
    ]
    assert ad.specs[0].resume_ref == "ses_1" and "FOLLOW-UP" in ad.specs[0].prompt
    # review_plan skipped (follow-up); fix skipped (NO_ISSUES)
    assert [s.agent for s in ad.specs] == ["plan", "build", "code-reviewer"]
    run2 = load_pipeline_state(tmp_path / "s")["runs"][1]
    phases = {p["name"]: p for p in run2["phases"]}
    assert phases["review_plan"]["status"] == "skipped"
    assert phases["review_plan"]["reason"] == "follow-up"
    assert any("[status] phase review_plan skipped (follow-up)" in (e.text or "") for e in events)
    assert (tmp_path / "w" / "docs" / "PLAN-2.md").exists()
    assert not (tmp_path / "w" / "docs" / "PLAN_REVIEW-2.md").exists()
    assert "docs/PLAN_REVIEW-2.md" in ad.specs[1].prompt  # implement tolerates it missing
    assert len(load_pipeline_state(tmp_path / "s")["runs"]) == 2
    assert events[-1].kind == "final"


async def test_hermes_retry_resumes_only_its_own_phase_session(cfg, tmp_path):
    """A hermes retry resumes the session its own failed attempt reported,
    never the session of an earlier phase on the same profile."""
    calls: list[RunSpec] = []

    class Hermes:
        async def run(self, spec):
            calls.append(spec)
            r = tmp_path / "r"
            r.mkdir(exist_ok=True)
            n = len(calls)
            if n == 1:  # gather_news ok
                (r / "materials-news.md").write_text("y" * 600)
                yield StreamEvent(kind="final", final_text="ok", session_ref="news_1")
            elif n == 2:  # gather_markets: no file, but reports its session
                yield StreamEvent(kind="final", final_text="oops", session_ref="mk_1")
            elif n == 3:
                (r / "materials-markets.md").write_text("y" * 600)
                yield StreamEvent(kind="final", final_text="ok", session_ref="mk_1")
            else:
                (r / "report.md").write_text("y" * 2000)
                yield StreamEvent(kind="final", final_text="ok", session_ref="an_1")

    (tmp_path / "s").mkdir()
    events = [
        e async for e in _runner(cfg, tmp_path, "research", Hermes(), {}).run(RunSpec(prompt="REQ"))
    ]
    assert events[-1].kind == "final"
    assert [c.resume_ref for c in calls] == [None, None, "mk_1", None]
    assert (
        "materials-markets.md" in calls[2].prompt and "Previous attempt problem" in calls[2].prompt
    )
