"""Phase specs, prompt templates and validators (task test-long-running-tasks, Task 6)."""

from __future__ import annotations

import os
import time

from bob_harness.pipelines.phases import CODING_PHASES, RESEARCH_PHASES, PhaseContext, no_issues


def _ctx(tmp_path, **kw):
    base = {
        "request": "R",
        "workdir": str(tmp_path),
        "results_dir": str(tmp_path / "r"),
        "date": "d",
        "outputs": {},
        "retry_reason": None,
        "follow_up": False,
        "suffix": "",
        "started_at": 0.0,
    }
    base.update(kw)
    return PhaseContext(**base)


def test_coding_phase_roles_match_opencode_primary_agents():
    assert [(p.name, p.agent, p.role) for p in CODING_PHASES] == [
        ("plan", "opencode", "plan"),
        ("review_plan", "opencode", "code-reviewer"),
        ("implement", "opencode", "build"),
        ("review_code", "opencode", "code-reviewer"),
        ("fix", "opencode", "build"),
    ]


def test_research_phase_profiles():
    assert [(p.name, p.agent, p.role) for p in RESEARCH_PHASES] == [
        ("gather_news", "hermes", "simple"),
        ("gather_markets", "hermes", "simple"),
        ("analyze", "hermes", "researcher"),
    ]


def test_no_issues_detection():
    assert no_issues("NO_ISSUES") and no_issues("Looks fine.\n\nNO_ISSUES\n")
    assert no_issues("**NO_ISSUES**") and no_issues("`NO_ISSUES`")
    assert not no_issues("1. NO_ISSUES is not what I'd say: bug in auth.js")
    assert not no_issues("")


def test_fix_skipped_only_when_review_is_clean():
    fix = CODING_PHASES[-1]
    assert fix.skip_if({"review_code": "NO_ISSUES"}) is True
    assert fix.skip_if({"review_code": "1. missing error handling"}) is False
    assert all(not p.skip_if({"review_code": "NO_ISSUES"}) for p in CODING_PHASES[:-1])


def test_review_plan_is_skipped_on_follow_up_only():
    flags = {p.name: p.skip_on_follow_up for p in CODING_PHASES}
    assert flags == {
        "plan": False,
        "review_plan": True,
        "implement": False,
        "review_code": False,
        "fix": False,
    }


def test_templates_carry_request_paths_and_retry_reason(tmp_path):
    ctx = PhaseContext(
        request="REQ",
        workdir=str(tmp_path),
        results_dir=str(tmp_path / "r"),
        date="2026-12-01",
        outputs={},
        retry_reason="file missing",
        follow_up=False,
        suffix="",
    )
    impl = CODING_PHASES[2].render(ctx)
    assert "REQ" in impl and "docs/PLAN.md" in impl and "docs/PLAN_REVIEW.md" in impl
    assert "Previous attempt problem: file missing" in impl
    analyze = RESEARCH_PHASES[2].render(ctx)
    assert f"{tmp_path}/r/materials-news.md" in analyze and f"{tmp_path}/r/report.md" in analyze
    assert all("Today is 2026-12-01" in p.render(ctx) for p in RESEARCH_PHASES)


def test_follow_up_templates_use_suffix_and_tolerate_missing_plan_review(tmp_path):
    ctx = _ctx(tmp_path, request="dark mode", follow_up=True, suffix="-2")
    plan = CODING_PHASES[0].render(ctx)
    assert "FOLLOW-UP" in plan and "dark mode" in plan
    assert "FOLLOW-UP" not in CODING_PHASES[0].render(_ctx(tmp_path))
    impl = CODING_PHASES[2].render(ctx)
    assert "docs/PLAN-2.md" in impl and "docs/PLAN_REVIEW-2.md" in impl
    assert "if that file exists" in impl and "missing" in impl
    assert "Previous attempt problem" not in impl
    assert [p.artifact for p in CODING_PHASES] == [
        "docs/PLAN{suffix}.md",
        "docs/PLAN_REVIEW{suffix}.md",
        None,
        "docs/CODE_REVIEW{suffix}.md",
        None,
    ]
    assert "docs/CODE_REVIEW-2.md" in CODING_PHASES[4].render(ctx)


def test_request_with_braces_is_not_reformatted(tmp_path):
    out = CODING_PHASES[0].render(_ctx(tmp_path, request="use {curly} {0} braces"))
    assert "use {curly} {0} braces" in out


def test_validators(tmp_path):
    ctx = _ctx(tmp_path)
    assert CODING_PHASES[0].validate(ctx, "")[0] is False  # empty plan
    assert CODING_PHASES[0].validate(ctx, "x" * 300)[0] is True
    assert CODING_PHASES[1].validate(ctx, "NO_ISSUES")[0] is True
    assert CODING_PHASES[1].validate(ctx, "  ")[0] is False
    (tmp_path / "app.js").write_text("x")
    assert CODING_PHASES[2].validate(ctx, "done")[0] is True  # files newer than started_at=0
    (tmp_path / "r").mkdir()
    ok, reason = RESEARCH_PHASES[2].validate(ctx, "done")
    assert not ok and "report.md" in reason
    (tmp_path / "r" / "report.md").write_text("# Report\n" + "x" * 600)
    assert RESEARCH_PHASES[2].validate(ctx, "done")[0] is False  # analyze needs 1500 bytes
    (tmp_path / "r" / "report.md").write_text("# Report\n" + "x" * 1600)
    assert RESEARCH_PHASES[2].validate(ctx, "done")[0] is True
    (tmp_path / "r" / "materials-news.md").write_text("x" * 600)
    assert RESEARCH_PHASES[0].validate(ctx, "saved")[0] is True


def test_workdir_changed_ignores_harness_docs_and_deps(tmp_path):
    for rel in (
        "docs/PLAN.md",
        "docs/PLAN_REVIEW-2.md",
        "docs/CODE_REVIEW.md",
        "opencode.json",
        "node_modules/x/index.js",
        ".git/HEAD",
    ):
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x")
    old = tmp_path / "old.js"
    old.write_text("x")
    os.utime(old, (1000, 1000))
    ctx = _ctx(tmp_path, started_at=5000.0)
    for p in tmp_path.rglob("*"):
        if p.is_file() and p != old:
            os.utime(p, (9000, 9000))
    ok, reason = CODING_PHASES[2].validate(ctx, "done")
    assert not ok and "no project files" in reason
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.js").write_text("x")
    assert CODING_PHASES[4].validate(ctx, "fixed")[0] is True
    ok, reason = CODING_PHASES[2].validate(_ctx(tmp_path / "nope"), "done")
    assert not ok


# --------------------------------------------------------------------------
# Chunk 2 review fixes
# --------------------------------------------------------------------------


def test_no_issues_variants():
    for ok in (
        "NO_ISSUES.",
        "**No issues found.**",
        "Review done.\n\nno issues",
        "> NO_ISSUES!",
        "### No issues found",
        "`no_issues`",
    ):
        assert no_issues(ok), ok
    for bad in ("1. NO_ISSUES is not what I'd say: bug in auth.js", "Issues found: 2", "no"):
        assert not no_issues(bad), bad


def test_fix_validator_is_soft(tmp_path):
    """The build agent may legitimately change nothing: a summary suffices."""
    fix = CODING_PHASES[4]
    ctx = _ctx(tmp_path / "nope", started_at=time.time() + 100)
    assert fix.validate(ctx, "Nothing needed changing; all defects were false positives.")[0]
    assert fix.validate(ctx, "   ")[0] is False


def test_workdir_changed_prunes_build_and_dot_dirs(tmp_path):
    for d in (
        ".venv",
        "venv",
        "target",
        ".next",
        "dist",
        "build",
        "__pycache__",
        ".cache",
        ".opencode",
    ):
        (tmp_path / d).mkdir()
        (tmp_path / d / "f.txt").write_text("x")
    ok, _ = CODING_PHASES[2].validate(_ctx(tmp_path, started_at=0.0), "done")
    assert not ok
    (tmp_path / "main.py").write_text("x")
    assert CODING_PHASES[2].validate(_ctx(tmp_path, started_at=0.0), "done")[0]


def test_file_written_requires_fresh_file_and_results_dir(tmp_path):
    (tmp_path / "r").mkdir()
    news = tmp_path / "r" / "materials-news.md"
    news.write_text("x" * 600)
    os.utime(news, (1000, 1000))
    ok, reason = RESEARCH_PHASES[0].validate(_ctx(tmp_path, started_at=5000.0), "saved")
    assert not ok and "not updated" in reason and str(news) in reason
    ok, reason = RESEARCH_PHASES[0].validate(_ctx(tmp_path, results_dir=None), "saved")
    assert not ok and "results directory" in reason


def test_follow_up_note_references_previous_plan(tmp_path):
    out = CODING_PHASES[0].render(_ctx(tmp_path, follow_up=True, suffix="-3", prev_suffix="-2"))
    assert "previous plan: docs/PLAN-2.md" in out
    out = CODING_PHASES[0].render(_ctx(tmp_path, follow_up=True, suffix="-2"))
    assert "previous plan: docs/PLAN.md" in out


def test_research_prompts_confine_scratch_files_and_scope(tmp_path):
    """F3: gather phases write ONLY their materials file (scratch under work/,
    no analysis/report); analyze's only deliverable is report.md."""
    ctx = _ctx(tmp_path)
    rd = ctx.results_dir
    for phase, materials in zip(
        RESEARCH_PHASES[:2], ("materials-news.md", "materials-markets.md"), strict=True
    ):
        out = phase.render(ctx)
        assert f"write ONLY {rd}/{materials}" in out
        assert f"helper scripts, raw data or downloads under {rd}/work/" in out
        assert "Do NOT analyse" in out and "do NOT write a report" in out
    out = RESEARCH_PHASES[2].render(ctx)
    assert f"The ONLY final deliverable is {rd}/report.md" in out
    assert f"scratch files (scripts, raw data) under {rd}/work/" in out


LEAKY_REVIEW = (
    "The user wants me to review the code. I should read files...</think>"
    "Now I have read all code. Let me run the tests.</think>"
    "Tests and lint confirmed passing.\n\nAll requirements are met.\n\nNO_ISSUES"
)


def test_clean_agent_text_strips_inline_reasoning():
    """F4: reasoning leaked inline (``<think>`` blocks / dangling ``</think>``)."""
    from bob_harness.pipelines.phases import clean_agent_text

    cleaned = clean_agent_text(LEAKY_REVIEW)
    assert cleaned == "Tests and lint confirmed passing.\n\nAll requirements are met.\n\nNO_ISSUES"
    assert no_issues(cleaned) and not no_issues(LEAKY_REVIEW.replace("\n\nNO_ISSUES", ""))
    assert clean_agent_text("<think>hmm\nplan</think>\n1. bug <b>x</b>\n") == "1. bug <b>x</b>"
    assert clean_agent_text("a <THINK>x</THINK> b") == "a  b"
    assert clean_agent_text("  plain text  ") == "plain text"
    assert clean_agent_text("") == ""
    assert clean_agent_text(None) == ""
