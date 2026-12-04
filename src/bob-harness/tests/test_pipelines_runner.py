"""PipelineRunner (task test-long-running-tasks, Tasks 7-8)."""

from __future__ import annotations

import asyncio
import dataclasses
import time
from pathlib import Path

from bob_harness.adapters.base import RunSpec, StreamEvent
from bob_harness.persist import read_jsonl
from bob_harness.pipelines.runner import PipelineRunner, load_pipeline_state, results_dir_for
from tests.adapters_conftest import FakeProc, fixture_lines, opencode_ndjson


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


async def test_reasoning_leak_is_sanitised_before_artifacts_and_no_issues(cfg, tmp_path):
    """F4: the reviewer's inline reasoning (ending in ``</think>``) is dropped
    before artifact writes and NO_ISSUES detection, so fix is skipped."""
    leaky = (
        "The user wants a review. I should read files...</think>"
        "Now I have read all code...</think>"
        "Tests and lint confirmed passing.\nAll good.\n\nNO_ISSUES"
    )
    ad = PhaseAdapter(
        {"plan": "<think>draft</think>" + PLAN, "code-reviewer": leaky, "build": "done"},
        on_run=_touch,
    )
    (tmp_path / "s").mkdir()
    _ = [e async for e in _runner(cfg, tmp_path, "coding", ad, {}).run(RunSpec(prompt="REQ"))]
    assert [s.agent for s in ad.specs] == ["plan", "code-reviewer", "build", "code-reviewer"]
    clean = "Tests and lint confirmed passing.\nAll good.\n\nNO_ISSUES"
    assert (tmp_path / "w" / "docs" / "CODE_REVIEW.md").read_text() == clean
    assert (tmp_path / "s" / "pipeline" / "run1-review_code.md").read_text() == clean
    assert (tmp_path / "w" / "docs" / "PLAN.md").read_text() == PLAN.strip()
    phases = load_pipeline_state(tmp_path / "s")["runs"][-1]["phases"]
    assert phases[-1] == {**phases[-1], "name": "fix", "status": "skipped"}


class NdjsonOpencode:
    """Real OpencodeAdapter replaying per-role opencode NDJSON (F5): the
    child spawn is replaced by a FakeProc fed from ``streams[spec.agent]``."""

    def __init__(self, tmp_path, streams, on_run=None):
        from bob_harness.adapters.opencode import OpencodeAdapter
        from bob_harness.config import OpencodeAgentsConfig

        self.specs: list[RunSpec] = []
        outer = self

        class _Adapter(OpencodeAdapter):
            async def _spawn(self, argv, workdir, env):
                spec = outer.specs[-1]
                if on_run:
                    on_run(spec)
                return FakeProc(list(streams[spec.agent]))

        sub = OpencodeAgentsConfig(
            bin="opencode",
            default_model=None,
            default_agent="build",
            timeout_s=60,
            workdir_root=str(tmp_path),
            auto_approve=True,
        )
        self._adapter = _Adapter(sub, persist_dir=tmp_path / "ledger")

    async def run(self, spec):
        self.specs.append(spec)
        async for event in self._adapter.run(spec):
            yield event


async def test_opencode_multistep_final_answer_drives_artifacts_and_no_issues(cfg, tmp_path):
    """F5: opencode glues every step's narration into final_text; the runner
    uses the adapter's isolated final answer, so the review artifact is just
    the verdict, NO_ISSUES is detected (fix skipped) and PLAN.md holds only
    the plan from the last message."""
    streams = {
        "plan": opencode_ndjson(
            [
                [("text", "Let me inspect the repo first."), ("tool", "ls")],
                [("text", "Checking the package manifest:"), ("tool", "cat package.json")],
                [("text", PLAN)],
            ]
        ),
        "code-reviewer": fixture_lines("opencode-multistep-review.jsonl"),
        "build": opencode_ndjson(
            [[("text", "Implementing."), ("tool", "touch x")], [("text", "done")]]
        ),
    }
    ad = NdjsonOpencode(tmp_path, streams, on_run=_touch)
    (tmp_path / "s").mkdir()
    events = [e async for e in _runner(cfg, tmp_path, "coding", ad, {}).run(RunSpec(prompt="REQ"))]
    assert [s.agent for s in ad.specs] == ["plan", "code-reviewer", "build", "code-reviewer"]
    assert (tmp_path / "w" / "docs" / "CODE_REVIEW.md").read_text() == "NO_ISSUES"
    assert (tmp_path / "s" / "pipeline" / "run1-review_code.md").read_text() == "NO_ISSUES"
    assert (tmp_path / "w" / "docs" / "PLAN.md").read_text() == PLAN.strip()
    assert (tmp_path / "s" / "pipeline" / "run1-implement.md").read_text() == "done"
    phases = load_pipeline_state(tmp_path / "s")["runs"][-1]["phases"]
    assert phases[-1] == {**phases[-1], "name": "fix", "status": "skipped"}
    summary = events[-1].final_text
    assert events[-1].kind == "final"
    assert summary.endswith("Last phase output:\nNO_ISSUES")
    assert "Let me verify" not in summary


async def test_final_answer_is_cleaned_and_falls_back_to_final_text(cfg, tmp_path):
    """F5 fallback: an empty/absent final_answer falls back to the cleaned
    final_text; a present one is passed through clean_agent_text too."""

    class Answering(PhaseAdapter):
        async def run(self, spec):
            async for event in super().run(spec):
                if event.kind == "final" and spec.agent == "code-reviewer":
                    event = dataclasses.replace(event, final_answer="scratch</think>NO_ISSUES")
                yield event

    ad = Answering(
        {"plan": PLAN, "code-reviewer": "narration\n\nNO_ISSUES?", "build": "done"},
        on_run=_touch,
    )
    (tmp_path / "s").mkdir()
    _ = [e async for e in _runner(cfg, tmp_path, "coding", ad, {}).run(RunSpec(prompt="REQ"))]
    assert (tmp_path / "w" / "docs" / "CODE_REVIEW.md").read_text() == "NO_ISSUES"
    assert (tmp_path / "w" / "docs" / "PLAN.md").read_text() == PLAN.strip()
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


# --------------------------------------------------------------------------
# Chunk 2 review fixes
# --------------------------------------------------------------------------


def _only(runner, *names):
    runner._phases = tuple(p for p in runner._phases if p.name in names)
    return runner


async def test_aclose_mid_phase_reaps_child_before_returning(cfg, tmp_path):
    cfg.pipelines.status_interval_s = 0.05
    closed: list = []

    class Hanging:
        async def run(self, spec):
            try:
                yield StreamEvent(kind="started", session_ref="s")
                await asyncio.sleep(3600)
            finally:
                await asyncio.sleep(0.1)  # simulated SIGTERM -> reap
                closed.append(True)

    (tmp_path / "s").mkdir()
    gen = _runner(cfg, tmp_path, "coding", Hanging(), {}).run(RunSpec(prompt="REQ"))
    async for e in gen:
        if "plan: running" in (e.text or ""):
            break
    await gen.aclose()
    assert closed == [True]
    assert load_pipeline_state(tmp_path / "s")["runs"][-1]["status"] == "cancelled"


async def test_validator_runs_off_the_event_loop_thread(cfg, tmp_path):
    import threading

    from bob_harness.pipelines.phases import PhaseSpec

    seen: list = []

    def rec(ctx, text):
        seen.append(threading.get_ident())
        return True, ""

    ad = PhaseAdapter({"plan": PLAN})
    (tmp_path / "s").mkdir()
    r = _runner(cfg, tmp_path, "coding", ad, {})
    r._phases = (
        PhaseSpec(name="plan", agent="opencode", role="plan", template="x", validator=rec),
    )
    _ = [e async for e in r.run(RunSpec(prompt="REQ"))]
    assert seen and seen[0] != threading.get_ident()


def _hermes_store(home, rows):
    import sqlite3

    prof = home / "profiles" / "simple"
    prof.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(prof / "state.db")
    con.execute("CREATE TABLE IF NOT EXISTS sessions (id TEXT, started_at REAL)")
    con.executemany("INSERT INTO sessions VALUES (?, ?)", rows)
    con.commit()
    con.close()


async def _silent_hermes_stall(cfg, tmp_path, row_age_s):
    cfg.pipelines.stall_timeout_s = 0.3
    home = tmp_path / "hermes"
    _hermes_store(home, [("old_1", time.time() - 5000)])
    specs: list = []

    class Hermes:
        async def run(self, spec):
            specs.append(spec)
            if len(specs) == 1:
                _hermes_store(home, [("rec_1", time.time() - row_age_s)])
                await asyncio.sleep(3600)  # hermes prints nothing, then stalls
            r = tmp_path / "r"
            r.mkdir(exist_ok=True)
            (r / "materials-news.md").write_text("y" * 600)
            yield StreamEvent(kind="final", final_text="ok", session_ref="rec_1")

    (tmp_path / "s").mkdir()
    refs: dict = {}
    r = _only(
        _runner(cfg, tmp_path, "research", Hermes(), refs, hermes_home=str(home)), "gather_news"
    )
    events = [e async for e in r.run(RunSpec(prompt="REQ"))]
    return specs, events, refs


async def test_hermes_stall_retry_resumes_session_recovered_from_store(cfg, tmp_path):
    specs, events, refs = await _silent_hermes_stall(cfg, tmp_path, row_age_s=0)
    assert [s.resume_ref for s in specs] == [None, "rec_1"]
    assert any("retrying with --session rec_1" in (e.text or "") for e in events)
    assert refs == {"hermes:simple": "rec_1"}
    assert events[-1].kind == "final"


async def test_hermes_stall_retry_fresh_when_store_has_no_newer_session(cfg, tmp_path):
    specs, events, _ = await _silent_hermes_stall(cfg, tmp_path, row_age_s=1000)
    assert [s.resume_ref for s in specs] == [None, None]
    assert events[-1].kind == "final"


async def test_adapter_exception_is_a_failed_attempt(cfg, tmp_path):
    calls: list = []

    class Raising:
        async def run(self, spec):
            calls.append(spec)
            raise ValueError("workdir '/x' is not under opencode workdir_root")
            yield  # pragma: no cover

    (tmp_path / "s").mkdir()
    events = [
        e async for e in _runner(cfg, tmp_path, "coding", Raising(), {}).run(RunSpec(prompt="REQ"))
    ]
    assert len(calls) == 2
    assert [e.kind for e in events if e.kind in ("final", "failed")] == ["failed"]
    assert "after 2 attempt(s)" in events[-1].error and "workdir_root" in events[-1].error
    run = load_pipeline_state(tmp_path / "s")["runs"][-1]
    assert run["status"] == "failed" and run["phases"][0]["status"] == "failed"


async def test_periodic_status_with_chatty_adapter(cfg, tmp_path):
    cfg.pipelines.status_interval_s = 0.1

    class Chatty:
        async def run(self, spec):
            for _ in range(14):
                await asyncio.sleep(0.04)
                yield StreamEvent(kind="chunk", text=".")
            yield StreamEvent(kind="final", final_text=PLAN)

    (tmp_path / "s").mkdir()
    r = _only(_runner(cfg, tmp_path, "coding", Chatty(), {}), "plan")
    events = [e async for e in r.run(RunSpec(prompt="REQ"))]
    assert sum("[status] plan: running" in (e.text or "") for e in events) >= 2


async def test_follow_up_note_names_previous_runs_plan(cfg, tmp_path):
    ad = PhaseAdapter({"plan": PLAN, "code-reviewer": "NO_ISSUES", "build": "done"}, on_run=_touch)
    (tmp_path / "s").mkdir()
    _ = [e async for e in _runner(cfg, tmp_path, "coding", ad, {}).run(RunSpec(prompt="REQ"))]
    for _n in (2, 3):
        ad.specs.clear()
        _ = [
            e
            async for e in _runner(
                cfg, tmp_path, "coding", ad, {}, follow_up=True, prev_plan_suffix=f"-{_n - 1}"
            ).run(RunSpec(prompt="more", resume_ref="ses_1"))
        ]
    assert "previous plan: docs/PLAN-2.md" in ad.specs[0].prompt
    assert (tmp_path / "w" / "docs" / "PLAN-3.md").exists()


async def test_follow_up_plan_reference_is_passed_in_not_run_minus_one(cfg, tmp_path):
    """The previous plan is the caller's plan-complete run, not run_no - 1
    (run 2 may be a research run or a coding run that never finished plan)."""
    ad = PhaseAdapter({"plan": PLAN, "code-reviewer": "NO_ISSUES", "build": "done"}, on_run=_touch)
    (tmp_path / "s").mkdir()
    for _n in (1, 2):
        _ = [e async for e in _runner(cfg, tmp_path, "coding", ad, {}).run(RunSpec(prompt="REQ"))]
    ad.specs.clear()
    _ = [
        e
        async for e in _runner(
            cfg, tmp_path, "coding", ad, {}, follow_up=True, prev_plan_suffix=""
        ).run(RunSpec(prompt="more", resume_ref="ses_1"))
    ]
    assert "previous plan: docs/PLAN.md" in ad.specs[0].prompt
    assert (tmp_path / "w" / "docs" / "PLAN-3.md").exists()


def test_last_plan_suffix_picks_last_coding_run_with_plan_done():
    from bob_harness.pipelines.runner import last_plan_suffix

    def run(n, kind, plan_status, status="done"):
        phases = [{"name": "plan", "status": plan_status}] if plan_status else []
        return {"run": n, "kind": kind, "status": status, "phases": phases}

    assert last_plan_suffix({}) is None
    assert last_plan_suffix({"runs": [run(1, "coding", "failed", "failed")]}) is None
    assert last_plan_suffix({"runs": [run(1, "coding", None, "cancelled")]}) is None
    assert last_plan_suffix({"runs": [run(1, "coding", "retrying", "interrupted")]}) is None
    assert last_plan_suffix({"runs": [run(1, "coding", "done"), run(2, "research", None)]}) == ""
    assert (
        last_plan_suffix(
            {
                "runs": [
                    run(1, "coding", "done"),
                    run(2, "coding", "done", "failed"),
                    run(3, "coding", "failed", "failed"),
                ]
            }
        )
        == "-2"
    )
    # legacy runs without "kind" inherit the session kind
    assert (
        last_plan_suffix(
            {"kind": "coding", "runs": [{"run": 1, "phases": [{"name": "plan", "status": "done"}]}]}
        )
        == ""
    )
    assert (
        last_plan_suffix(
            {
                "kind": "research",
                "runs": [{"run": 1, "phases": [{"name": "plan", "status": "done"}]}],
            }
        )
        is None
    )


async def test_new_run_marks_stale_running_runs_interrupted(cfg, tmp_path):
    from bob_harness.persist import AtomicCounter

    (tmp_path / "s").mkdir()
    AtomicCounter(tmp_path / "s" / "pipeline.json").set(
        {"kind": "coding", "runs": [{"run": 1, "status": "running", "phases": []}]}
    )
    ad = PhaseAdapter({"plan": PLAN, "code-reviewer": "NO_ISSUES", "build": "done"}, on_run=_touch)
    _ = [e async for e in _runner(cfg, tmp_path, "coding", ad, {}).run(RunSpec(prompt="REQ"))]
    runs = load_pipeline_state(tmp_path / "s")["runs"]
    assert [r["status"] for r in runs] == ["interrupted", "done"]


async def test_stale_inherited_opencode_ref_is_dropped_for_retry(cfg, tmp_path):
    class StaleAware(PhaseAdapter):
        async def run(self, spec):
            if spec.resume_ref == "old":
                self.specs.append(spec)
                yield StreamEvent(kind="failed", error="opencode exited with code 1: no session")
                return
            async for e in super().run(spec):
                yield e

    ad = StaleAware(
        {"plan": PLAN, "code-reviewer": "NO_ISSUES", "build": "done"}, on_run=_touch, ref="ses_new"
    )
    (tmp_path / "s").mkdir()
    refs: dict = {}
    events = [
        e
        async for e in _runner(cfg, tmp_path, "coding", ad, refs, follow_up=True).run(
            RunSpec(prompt="more", resume_ref="old")
        )
    ]
    assert [s.resume_ref for s in ad.specs[:3]] == ["old", None, "ses_new"]
    assert any("without --session" in (e.text or "") for e in events)
    assert refs == {"opencode": "ses_new"} and events[-1].kind == "final"


async def test_failing_own_ref_is_kept_for_retry(cfg, tmp_path):
    """Only an INHERITED ref is dropped; this run's own session is resumed."""
    cfg.pipelines.phase_retries = 1

    class FailOnce(PhaseAdapter):
        async def run(self, spec):
            if spec.agent == "code-reviewer" and not getattr(self, "failed_once", False):
                self.failed_once = True
                self.specs.append(spec)
                yield StreamEvent(kind="failed", error="boom")
                return
            async for e in super().run(spec):
                yield e

    ad = FailOnce({"plan": PLAN, "code-reviewer": "NO_ISSUES", "build": "done"}, on_run=_touch)
    (tmp_path / "s").mkdir()
    _ = [e async for e in _runner(cfg, tmp_path, "coding", ad, {}).run(RunSpec(prompt="REQ"))]
    assert [s.resume_ref for s in ad.specs[1:3]] == ["ses_1", "ses_1"]


async def test_silent_opencode_phase_kept_alive_by_workdir_activity(cfg, tmp_path):
    cfg.pipelines.stall_timeout_s = 0.3
    wd = tmp_path / "w"
    (wd / "node_modules").mkdir(parents=True)
    specs: list = []

    class NpmInstall:
        async def run(self, spec):
            specs.append(spec)
            yield StreamEvent(kind="started", session_ref="ses_1")
            for i in range(10):  # long silent npm install: new package dirs
                await asyncio.sleep(0.1)
                (wd / "node_modules" / f"pkg{i}").mkdir()
            yield StreamEvent(kind="final", final_text=PLAN, session_ref="ses_1")

    (tmp_path / "s").mkdir()
    r = _only(_runner(cfg, tmp_path, "coding", NpmInstall(), {}), "plan")
    events = [e async for e in r.run(RunSpec(prompt="REQ"))]
    assert not any("stepping in" in (e.text or "") for e in events)
    assert len(specs) == 1 and events[-1].kind == "final"


async def test_model_override_only_reaches_opencode_phases(cfg, tmp_path):
    def write(spec):
        r = tmp_path / "r"
        r.mkdir(exist_ok=True)
        for name in ("materials-news.md", "materials-markets.md", "report.md"):
            (r / name).write_text("y" * 2000)

    ad = PhaseAdapter({"simple": "ok", "researcher": "ok"}, on_run=write)
    (tmp_path / "s").mkdir()
    _ = [
        e
        async for e in _runner(cfg, tmp_path, "research", ad, {}).run(
            RunSpec(prompt="REQ", model="glm-x")
        )
    ]
    assert [s.model for s in ad.specs] == [None, None, None]
    ad2 = PhaseAdapter({"plan": PLAN}, on_run=_touch)
    (tmp_path / "s2").mkdir()
    r = _only(_runner(cfg, tmp_path, "coding", ad2, {}), "plan")
    r._session_dir = tmp_path / "s2"
    _ = [e async for e in r.run(RunSpec(prompt="REQ", model="glm-x"))]
    assert ad2.specs[0].model == "glm-x"


def test_results_dir_for_uses_local_date(cfg):
    from datetime import datetime

    today = datetime.now().astimezone().date().isoformat()
    assert results_dir_for(cfg, "S").endswith(f"/{today}/S")


async def test_unwritable_state_does_not_break_the_run(cfg, tmp_path):
    ad = PhaseAdapter({"plan": PLAN}, on_run=_touch)
    (tmp_path / "blocker").write_text("a file, not a dir")
    r = _only(_runner(cfg, tmp_path, "coding", ad, {}), "plan")
    r._session_dir = tmp_path / "blocker" / "s"  # every pipeline.json write raises OSError
    events = [e async for e in r.run(RunSpec(prompt="REQ"))]
    assert events[-1].kind == "final"


async def test_research_run_keeps_session_kind_and_records_run_kind(cfg, tmp_path):
    """Chunk-3 review: a research run in a coding session never flips the
    session's top-level kind; each run records its own kind."""
    (tmp_path / "s").mkdir()
    ad = PhaseAdapter({"plan": PLAN, "code-reviewer": "NO_ISSUES", "build": "done"}, on_run=_touch)
    _ = [e async for e in _runner(cfg, tmp_path, "coding", ad, {}).run(RunSpec(prompt="REQ"))]

    def write(spec):
        r = tmp_path / "r"
        r.mkdir(exist_ok=True)
        name = (
            "report.md"
            if spec.profile == "researcher"
            else (
                "materials-news.md"
                if "materials-news.md" in spec.prompt
                else "materials-markets.md"
            )
        )
        (r / name).write_text("# x\n" + "y" * 2000)

    rad = PhaseAdapter({"simple": "saved", "researcher": "saved report"}, on_run=write)
    _ = [e async for e in _runner(cfg, tmp_path, "research", rad, {}).run(RunSpec(prompt="R"))]
    state = load_pipeline_state(tmp_path / "s")
    assert state["kind"] == "coding"
    assert [r["kind"] for r in state["runs"]] == ["coding", "research"]


def test_load_pipeline_state_warns_on_corrupt_json(tmp_path, caplog):
    (tmp_path / "pipeline.json").write_text("{not json")
    with caplog.at_level("WARNING"):
        assert load_pipeline_state(tmp_path) == {}
    assert "pipeline.json" in caplog.text
    caplog.clear()
    (tmp_path / "pipeline.json").write_text("[1, 2]")
    with caplog.at_level("WARNING"):
        assert load_pipeline_state(tmp_path) == {}
    assert "pipeline.json" in caplog.text
    caplog.clear()
    with caplog.at_level("WARNING"):
        assert load_pipeline_state(tmp_path / "missing") == {}
    assert caplog.text == ""


def test_is_status_tick():
    from bob_harness.pipelines import is_status_tick

    assert is_status_tick("[status] plan: running 1m00s, last activity: bash (3s ago)")
    assert not is_status_tick("[status] phase plan started (agent=opencode, role=plan, attempt 1)")
    assert not is_status_tick("[status] phase plan finished in 2m10s")
    assert not is_status_tick("plan: running 1m")
