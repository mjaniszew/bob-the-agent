"""Phase specs, prompt templates and validators (task test-long-running-tasks D1).

Coding pipeline (opencode, one shared session): ``plan`` (agent ``plan``) ->
``review_plan`` (``code-reviewer``) -> ``implement`` (``build``) ->
``review_code`` (``code-reviewer``) -> ``fix`` (``build``, skipped when the
code review says ``NO_ISSUES``). Follow-up runs skip ``review_plan`` (user
decision 2026-12-01), so the implement prompt tolerates a missing review file.

Research pipeline (hermes profiles): ``gather_news`` (``simple``) ->
``gather_markets`` (``simple``) -> ``analyze`` (``researcher``), every phase
writing a Markdown file into the per-session results dir.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from fnmatch import fnmatch
from pathlib import Path
from typing import Literal

__all__ = [
    "CODING_PHASES",
    "NO_ISSUES",
    "RESEARCH_PHASES",
    "PhaseContext",
    "PhaseSpec",
    "clean_agent_text",
    "no_issues",
]

NO_ISSUES = "NO_ISSUES"


@dataclass
class PhaseContext:
    """Everything a phase template / validator may refer to."""

    request: str
    workdir: str | None
    results_dir: str | None
    date: str
    outputs: dict[str, str]
    retry_reason: str | None
    follow_up: bool
    suffix: str  # "" for run 1, "-2", "-3" ... for follow-ups
    started_at: float = 0.0  # wall-clock (time.time()) when the phase attempt began
    prev_suffix: str = ""  # suffix of the previous run (follow-ups reference its plan)


Validator = Callable[[PhaseContext, str], tuple[bool, str]]


def _min_chars(n: int) -> Validator:
    def check(ctx: PhaseContext, final_text: str) -> tuple[bool, str]:
        size = len((final_text or "").strip())
        if size >= n:
            return True, ""
        if size == 0:
            return False, "the reply was empty"
        return False, f"the reply was too short ({size} chars, need at least {n})"

    return check


_non_empty = _min_chars(1)

# Dependency / build / cache dirs that never count as "the agent changed the
# project" (also never descended into by the opencode liveness probe).
PRUNE_DIRS = frozenset(
    {
        "node_modules",
        ".git",
        ".venv",
        "venv",
        "target",
        ".next",
        "dist",
        "build",
        "__pycache__",
        ".cache",
    }
)


def is_pruned_dir(name: str) -> bool:
    """Dependency/build/cache dirs and every dot-dir (``.opencode``, ``.git`` ...)."""
    return name in PRUNE_DIRS or name.startswith(".")


_IGNORED_FILES = ("docs/PLAN*", "docs/*REVIEW*", "opencode.json")
# Kernel file timestamps come from a coarse clock that can lag time.time() by a
# few ms, so a file written right after started_at may look older than it.
_MTIME_SLACK_S = 2.0


def _workdir_changed(ctx: PhaseContext, final_text: str) -> tuple[bool, str]:
    root = ctx.workdir
    if not root or not os.path.isdir(root):
        return False, f"project directory {root} does not exist"
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if not is_pruned_dir(d)]
        for name in filenames:
            full = os.path.join(dirpath, name)
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            if any(fnmatch(rel, pat) for pat in _IGNORED_FILES):
                continue
            try:
                if os.stat(full).st_mtime >= ctx.started_at - _MTIME_SLACK_S:
                    return True, ""
            except OSError:
                continue
    return False, f"no project files were created or changed in {root}"


def _file_written(name: str, min_bytes: int = 500) -> Validator:
    def check(ctx: PhaseContext, final_text: str) -> tuple[bool, str]:
        if not ctx.results_dir:
            return False, f"no results directory configured (cannot check {name})"
        path = Path(ctx.results_dir, name)
        try:
            st = path.stat()
        except OSError:
            return False, f"{path} was not written"
        size = st.st_size
        if st.st_mtime < ctx.started_at - _MTIME_SLACK_S:
            return False, f"{path} was not updated by this attempt (stale file)"
        if size < min_bytes:
            return False, f"{path} is too small ({size} bytes, need at least {min_bytes})"
        return True, ""

    return check


_NO_ISSUES_RE = re.compile(r"no[ _]issues(?: found)?", re.IGNORECASE)
_MARKUP_CHARS = "*`_#>-.,!:;\"' \t"


_THINK_BLOCK_RE = re.compile(r"<think>.*?</think>", re.IGNORECASE | re.DOTALL)
_THINK_CLOSE_RE = re.compile(r"</think>", re.IGNORECASE)


def clean_agent_text(text: str | None) -> str:
    """Drop reasoning a model leaked inline into its final text (F4): remove
    ``<think>...</think>`` blocks; if a dangling ``</think>`` remains (the
    opening tag was never emitted), keep only what follows the LAST one."""
    cleaned = _THINK_BLOCK_RE.sub("", text or "")
    parts = _THINK_CLOSE_RE.split(cleaned)
    return parts[-1].strip()


def no_issues(text: str) -> bool:
    """True when the last non-empty line is ``NO_ISSUES`` or a "No issues
    found" variant (case-insensitive; surrounding markdown/punctuation ignored)."""
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    if not lines:
        return False
    return _NO_ISSUES_RE.fullmatch(lines[-1].strip(_MARKUP_CHARS)) is not None


def _never(outputs: dict[str, str]) -> bool:
    return False


@dataclass(frozen=True)
class PhaseSpec:
    """One pipeline phase: who runs it, with which prompt, and how it is checked."""

    name: str
    agent: Literal["opencode", "hermes"]
    role: str  # opencode --agent OR hermes -p profile
    template: str  # str.format(**ctx fields + follow_up_note)
    artifact: str | None = None  # workdir-relative file the harness writes the final text into
    validator: Validator = field(default=_non_empty)
    skip_if: Callable[[dict[str, str]], bool] = field(default=_never)
    skip_on_follow_up: bool = False  # user decision: follow-ups skip review_plan

    def render(self, ctx: PhaseContext) -> str:
        follow_up_note = (
            "This is a FOLLOW-UP to an existing project already in the directory "
            f"(previous plan: docs/PLAN{ctx.prev_suffix}.md). Plan ONLY the new change. "
            if ctx.follow_up
            else ""
        )
        text = self.template.format(
            request=ctx.request,
            workdir=ctx.workdir or "",
            results_dir=ctx.results_dir or "",
            date=ctx.date,
            suffix=ctx.suffix,
            follow_up_note=follow_up_note,
        )
        if ctx.retry_reason:
            text += f"\n\nPrevious attempt problem: {ctx.retry_reason}. Fix it."
        return text

    def validate(self, ctx: PhaseContext, final_text: str) -> tuple[bool, str]:
        return self.validator(ctx, final_text)


CODING_PHASES: tuple[PhaseSpec, ...] = (
    PhaseSpec(
        name="plan",
        agent="opencode",
        role="plan",
        artifact="docs/PLAN{suffix}.md",
        validator=_min_chars(200),
        template=(
            "You are the PLANNING phase of a multi-phase coding pipeline run by bob-harness. "
            "Project directory: {workdir}. {follow_up_note}User request:\n{request}\n\n"
            "Write a complete, numbered implementation plan in Markdown (architecture, tech "
            "choices, file tree, ordered steps, how to build/run/test). Do NOT write code or "
            "files; output ONLY the plan."
        ),
    ),
    PhaseSpec(
        name="review_plan",
        agent="opencode",
        role="code-reviewer",
        artifact="docs/PLAN_REVIEW{suffix}.md",
        skip_on_follow_up=True,
        template=(
            "Review the implementation plan in {workdir}/docs/PLAN{suffix}.md against the user "
            "request below. Give a numbered list of concrete corrections. If none are needed "
            "reply exactly NO_ISSUES. Do not modify files.\n\nUser request:\n{request}"
        ),
    ),
    PhaseSpec(
        name="implement",
        agent="opencode",
        role="build",
        validator=_workdir_changed,
        template=(
            "Implement the plan in {workdir}/docs/PLAN{suffix}.md, applying the review "
            "suggestions in {workdir}/docs/PLAN_REVIEW{suffix}.md if that file exists (ignore "
            "it if it is missing or says NO_ISSUES). Create every file, install dependencies, "
            "and make sure the project builds and starts. Finish with a short summary: files "
            "created, how to run.\n\nOriginal user request:\n{request}"
        ),
    ),
    PhaseSpec(
        name="review_code",
        agent="opencode",
        role="code-reviewer",
        artifact="docs/CODE_REVIEW{suffix}.md",
        template=(
            "Review the implementation in {workdir} against docs/PLAN{suffix}.md and the user "
            "request. Read the actual code. Numbered list of real defects (severity first); if "
            "nothing must change reply exactly NO_ISSUES. Do not modify files.\n\n"
            "User request:\n{request}"
        ),
    ),
    PhaseSpec(
        name="fix",
        agent="opencode",
        role="build",
        # Soft: the build agent may legitimately change nothing (false-positive
        # review findings); a non-empty summary is enough.
        validator=_non_empty,
        skip_if=lambda outputs: no_issues(outputs.get("review_code", "")),
        template=(
            "Fix every defect listed in {workdir}/docs/CODE_REVIEW{suffix}.md. Re-run the build "
            "afterwards. Summarize what you changed."
        ),
    ),
)

# F3: gather phases cluttered the results dir with scratch scripts / raw
# dumps and even wrote a report — confine their output and scope.
_GATHER_RULES = (
    " Output rules: write ONLY {results_dir}/{materials} in {results_dir}; put any "
    "helper scripts, raw data or downloads under {results_dir}/work/. Do NOT analyse "
    "the material and do NOT write a report — a later phase does that."
)

RESEARCH_PHASES: tuple[PhaseSpec, ...] = (
    PhaseSpec(
        name="gather_news",
        agent="hermes",
        role="simple",
        validator=_file_written("materials-news.md"),
        template=(
            "Today is {date}. Use web search to collect news published in the LAST 24 HOURS: "
            "(1) global/world, (2) Poland. For each item: headline, 1-2 sentence summary, "
            "source URL, publish time. Create the folder {results_dir} if needed and save "
            "Markdown to {results_dir}/materials-news.md."
            + _GATHER_RULES.replace("{materials}", "materials-news.md")
            + " Reply with the file path.\n\nContext (user request):\n{request}"
        ),
    ),
    PhaseSpec(
        name="gather_markets",
        agent="hermes",
        role="simple",
        validator=_file_written("materials-markets.md"),
        template=(
            "Today is {date}. Use web search to collect the latest stock market data: "
            "global (S&P 500, Nasdaq, Dow, Nikkei 225, Hang Seng), Europe (STOXX 600, DAX, "
            "CAC 40, FTSE 100), Poland (WIG20, WIG, mWIG40, sWIG80, EUR/PLN, USD/PLN). For "
            "each: level, daily % change, notable movers, source URL. Create the folder "
            "{results_dir} if needed and save Markdown to {results_dir}/materials-markets.md."
            + _GATHER_RULES.replace("{materials}", "materials-markets.md")
            + " Reply with the file path.\n\nContext (user request):\n{request}"
        ),
    ),
    PhaseSpec(
        name="analyze",
        agent="hermes",
        role="researcher",
        validator=_file_written("report.md", 1500),
        template=(
            "Today is {date}. Read {results_dir}/materials-news.md and "
            "{results_dir}/materials-markets.md (verify with extra searches when needed). "
            "Analyse how these news can affect stock markets (global, Europe, Poland) and the "
            "Polish economy over the next 30 days: drivers, scenarios with probabilities, "
            "sectors/instruments, risks, sources. Save the final report as Markdown to "
            "{results_dir}/report.md and reply with its path. The ONLY final deliverable is "
            "{results_dir}/report.md: put any scratch files (scripts, raw data) under "
            "{results_dir}/work/.\n\nOriginal user request:\n"
            "{request}"
        ),
    ),
)
