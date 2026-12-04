"""Task 28 e2e: the screenshot pass — every page in BOTH dark and light.

Each screen is driven into a representative state (seeded data, a real chat
turn, an open sheet/dialog) and captured by :func:`shot` as
``$BOB_UI_SHOTS/28-<name>-<theme>.png``. Besides the capture, every dark
screen is checked for light surfaces leaking through (a white panel, input
or badge in dark mode is a defect).
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from tests.ui_browser.conftest import (
    SEEDED_TASKS,
    open_chat,
    seed_sessions,
    seed_skills,
    seed_tasks,
    send,
    settle_animations,
    shot,
)

pytestmark = pytest.mark.browser

SCHEMES = ["dark", "light"]

# Dark-mode defects: (a) a (near-)white surface (white flash / unthemed
# widget; the inverted light-gray primary buttons and progress bars stay
# below the threshold), (b) text whose WCAG contrast against its effective
# background is below 3:1 (unreadable labels or badges).
_DARK_DEFECTS_JS = """
() => {
  // any CSS colour (rgb, oklch, color-mix...) -> [r, g, b, a] via a 1x1 canvas
  const ctx = document.createElement('canvas').getContext('2d', { willReadFrequently: true });
  const cache = new Map();
  const parse = (c) => {
    if (!c || c === 'transparent') return null;
    if (!cache.has(c)) {
      ctx.clearRect(0, 0, 1, 1);
      ctx.fillStyle = c;
      ctx.fillRect(0, 0, 1, 1);
      const d = ctx.getImageData(0, 0, 1, 1).data;
      cache.set(c, [d[0], d[1], d[2], d[3] / 255]);
    }
    const v = cache.get(c);
    return v[3] === 0 ? null : v;
  };
  const lin = (v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; };
  const lum = ([r, g, b]) => 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b);
  const PAGE = [31, 33, 37];
  const blend = (top, alpha, under) => top.map((v, i) => v * alpha + under[i] * (1 - alpha));
  // effective background: composite the ancestor background layers bottom-up
  // (stop at the first opaque one; the page colour beneath them all)
  const bgOf = (el) => {
    const layers = [];
    for (let e = el; e; e = e.parentElement) {
      const c = parse(getComputedStyle(e).backgroundColor);
      if (!c) continue;
      layers.push(c);
      if (c[3] >= 1) break;
    }
    let rgb = PAGE;
    for (const c of layers.reverse()) rgb = blend(c.slice(0, 3), c[3], rgb);
    return rgb;
  };
  // inherited opacity of the element and its ancestors
  const opacityOf = (el) => {
    let o = 1;
    for (let e = el; e; e = e.parentElement) o *= +getComputedStyle(e).opacity;
    return o;
  };
  const out = [];
  for (const el of document.querySelectorAll('body *')) {
    const r = el.getBoundingClientRect();
    if (r.width < 2 || r.height < 2) continue;
    const cs = getComputedStyle(el);
    if (cs.visibility === 'hidden' || cs.display === 'none' || +cs.opacity < 0.1) continue;
    if (el.closest('.sr-only')) continue;
    const label = `${el.tagName.toLowerCase()}[${el.dataset.testid || String(el.className).slice(0, 50)}]`;
    const own = parse(cs.backgroundColor);
    if (own && own[3] > 0.5 && lum(own) > 0.8) out.push(`white surface ${label} ${cs.backgroundColor}`);
    const text = [...el.childNodes].some((n) => n.nodeType === 3 && n.textContent.trim());
    if (!text) continue;
    // disabled controls and aria-hidden decoration (e.g. the status line's
    // dim separators) are exempt from contrast rules (WCAG 1.4.3)
    if (el.closest(':disabled, [aria-disabled=true], [data-disabled], [aria-hidden=true]')) continue;
    const fg = parse(cs.color);
    if (!fg) continue;
    const bg = bgOf(el);
    // composite the text colour (its own alpha x inherited opacity) over the background
    const ink = blend(fg.slice(0, 3), fg[3] * opacityOf(el), bg);
    const a = lum(ink), b = lum(bg);
    const ratio = (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
    if (ratio < 3) out.push(`low contrast ${ratio.toFixed(2)} ${label} ${cs.color} "${el.textContent.trim().slice(0, 30)}"`);
  }
  return out;
}
"""


def _settle(pg) -> None:
    """Wait for finite animations (sheet/dialog slide-ins) to finish;
    infinite ones (pulse skeletons, spinners) are ignored so this can't hang."""
    pg.wait_for_function(
        "document.getAnimations().every(a => a.playState !== 'running'"
        " || a.effect?.getComputedTiming().iterations === Infinity)"
    )


def _capture(pg, name: str, scheme: str) -> None:
    assert pg.evaluate("document.documentElement.dataset.theme") == scheme
    _settle(pg)  # inspect the final colours, not a mid-transition frame
    if scheme == "dark":
        defects = pg.evaluate(_DARK_DEFECTS_JS)
        assert defects == [], f"dark-mode defects on {name}: {defects}"
    else:  # detector self-check: light surfaces exist, and light text stays readable
        found = pg.evaluate(_DARK_DEFECTS_JS)
        assert any(d.startswith("white surface") for d in found), name
        assert not [d for d in found if d.startswith("low contrast")], (name, found)
    shot(pg, name)
    target = os.environ.get("BOB_UI_SHOTS")
    if target:
        assert (Path(target) / f"28-{name}-{scheme}.png").is_file()


@pytest.fixture
def seeded(cfg) -> None:
    seed_sessions(cfg)
    seed_tasks(cfg)
    seed_skills(cfg)


@pytest.fixture(params=SCHEMES)
def scheme(request) -> str:
    return request.param


@pytest.fixture
def themed(themed_page, scheme, seeded):
    """A logged-in page with the scheme forced by OS + cookie (seeds first)."""
    return themed_page(color_scheme=scheme, theme_cookie=scheme)


def test_login(themed_page, scheme, ui_server) -> None:
    pg = themed_page(color_scheme=scheme, theme_cookie=scheme, login=False)
    pg.goto(ui_server["base_url"] + "/login")
    pg.wait_for_selector("[data-testid=login-page]")
    pg.fill("#username", "admin")
    _capture(pg, "login", scheme)


def test_home(themed, scheme, ui_server) -> None:
    themed.goto(ui_server["base_url"] + "/")
    themed.wait_for_function(
        "document.querySelector('[data-testid=stat-skills] [data-testid=stat-value]')"
        "?.textContent.trim() === '3'"
    )
    themed.wait_for_selector("[data-testid=system-card] [data-testid=sys-memory]")
    themed.wait_for_function(
        "() => document.querySelector('[data-testid=gateway-status]')?.textContent.includes('Running')"
    )
    _capture(themed, "home", scheme)


def test_sidebar_collapsed(themed, scheme, ui_server) -> None:
    themed.wait_for_selector("[data-testid=nav-home]")
    themed.click("[data-testid=sidebar-toggle]")
    themed.wait_for_function(
        "document.querySelector('[data-testid=sidebar]').getBoundingClientRect().width <= 64"
    )
    _capture(themed, "sidebar-collapsed", scheme)


def test_chat_with_conversation(themed, scheme, ui_server) -> None:
    open_chat(themed, ui_server["base_url"])
    themed.wait_for_function("document.querySelectorAll('[data-testid=session-row]').length === 3")
    send(themed, "hi bob")
    themed.wait_for_function("document.querySelectorAll('#chat-log .msg-info').length >= 1")
    send(themed, "/help")
    themed.wait_for_selector("#chat-log .msg-harness")
    send(themed, "/nope")
    themed.wait_for_selector("#chat-log .msg-error")
    _capture(themed, "chat", scheme)


def test_chat_panels_collapsed(themed, scheme, ui_server) -> None:
    open_chat(themed, ui_server["base_url"])
    send(themed, "hi bob")
    themed.wait_for_function("document.querySelectorAll('#chat-log .msg-info').length >= 1")
    themed.click("[data-testid=sidebar-toggle]")
    themed.click("[data-testid=sessions-collapse]")
    themed.locator("[data-testid=sessions-expand]").wait_for()
    _capture(themed, "chat-panels-collapsed", scheme)


def test_sessions_dialog(themed, scheme, ui_server) -> None:
    open_chat(themed, ui_server["base_url"])
    themed.wait_for_function("document.querySelectorAll('[data-testid=session-row]').length === 3")
    themed.locator("[data-testid=session-row]").nth(1).click()
    themed.wait_for_selector("[role=alertdialog][data-state=open]")
    _capture(themed, "sessions-dialog", scheme)


def test_tasks_and_detail(themed, scheme, ui_server) -> None:
    themed.goto(ui_server["base_url"] + "/tasks")
    themed.wait_for_function(
        f"document.querySelectorAll('[data-testid=task-row]').length === {len(SEEDED_TASKS)}"
    )
    _capture(themed, "tasks", scheme)
    themed.locator("[data-testid=task-row]", has_text="TASKWAIT").click()
    themed.wait_for_selector("[data-testid=task-sheet] [data-testid=answer-input]")
    settle_animations(themed, "[data-testid=task-sheet]")
    _capture(themed, "tasks-detail", scheme)


def test_jobs_and_detail(themed, scheme, ui_server) -> None:
    themed.goto(ui_server["base_url"] + "/jobs")
    themed.wait_for_function("document.querySelectorAll('[data-testid=job-row]').length === 3")
    _capture(themed, "jobs", scheme)
    themed.locator("[data-testid=job-row]", has_text="daily-report").click()
    themed.wait_for_selector("[data-testid=job-sheet] [data-testid=job-runs] [data-testid=state-badge]")
    settle_animations(themed, "[data-testid=job-sheet]")
    _capture(themed, "jobs-detail", scheme)


def test_skills(themed, scheme, ui_server) -> None:
    themed.goto(ui_server["base_url"] + "/skills")
    themed.wait_for_function("document.querySelectorAll('[data-testid=skill-card]').length === 3")
    _capture(themed, "skills", scheme)
