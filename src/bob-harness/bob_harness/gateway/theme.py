"""Web UI colour theme (task 27): system / light / dark, cookie-persisted.

Shared by the gateway page (:mod:`bob_harness.gateway.ui`) and the login page
(:mod:`bob_harness.gateway.login_page`); both splice these constants in with
``+`` concatenation at import time (the pages stay static strings).

- :data:`THEME_CSS` — every page colour is a CSS custom property. ``:root``
  holds today's light values unchanged; ``:root[data-theme="dark"]`` holds the
  toned dark palette. ``color-scheme`` is set per theme so native inputs,
  buttons, selects and scrollbars follow. Dark-only rules restyle links and
  form controls (light keeps the browser defaults = the pre-task-27 look);
  disabled controls are dimmed in dark since the author background hides
  the native disabled look.
- :data:`THEME_HEAD_JS` — a tiny synchronous inline script for ``<head>``
  (before the ``<style>`` and the body, so the theme is applied before the
  first paint: no light flash). It reads the :data:`THEME_COOKIE` cookie
  (``system|light|dark``; anything else means ``system``), resolves
  ``system`` through ``matchMedia("(prefers-color-scheme: dark)")`` and sets
  ``<html data-theme="light|dark" data-theme-mode="system|light|dark">``.
  While in ``system`` it re-resolves on the media query's ``change`` event,
  so an OS flip applies live without a reload. ``window.bobTheme.set(mode)``
  writes the cookie and re-applies; ``window.bobTheme.mode()`` reads it.
- The choice lives in a cookie, not ``localStorage``, by user requirement.
  The cookie is a non-secret display preference: not HttpOnly (the script
  must read it), never read by the server, kept on logout, separate from the
  ``bob_harness_session`` auth cookie.
- :data:`THEME_SWITCH_HTML` — the header ``<select>`` (gateway page only).
"""

from __future__ import annotations

import json

__all__ = [
    "THEME_COOKIE",
    "THEME_CSS",
    "THEME_HEAD_JS",
    "THEME_MODES",
    "THEME_SWITCH_HTML",
]

THEME_COOKIE: str = "bob_harness_theme"
THEME_MODES: tuple[str, ...] = ("system", "light", "dark")

# Light = the pre-task-27 literals, unchanged. --link / --input-* are only
# consumed by the dark-scoped rules below (light keeps browser defaults);
# --banner-fg / --notice-fg resolve to the inherited body colour as before.
THEME_CSS: str = """  :root {
    color-scheme: light;
    --bg: #ffffff;
    --fg: #1b1b1f;
    --header-rule: #333;
    --border: #bbb;
    --pane-bg: #fafafa;
    --muted: #666;
    --ts: #888;
    --rule: #e5e7eb;
    --router: #0b57a4;
    --response: #11693e;
    --info-bg: #f3f4f6;
    --info-edge: #9ca3af;
    --info-fg: #555;
    --tool: #6b21a8;
    --streaming: #888;
    --link: LinkText;
    --link-visited: VisitedText;
    --error: #b91c1c;
    --harness: #b45309;
    --banner-bg: #fde68a;
    --banner-edge: #b45309;
    --banner-fg: var(--fg);
    --notice-bg: #fde68a;
    --notice-edge: #b45309;
    --notice-fg: var(--fg);
    --input-bg: Field;
    --input-fg: FieldText;
  }
  :root[data-theme="dark"] {
    color-scheme: dark;
    --bg: #1f2125;
    --fg: #d6d7db;
    --header-rule: #4a4d55;
    --border: #3d4047;
    --pane-bg: #272a2f;
    --muted: #9a9ea6;
    --ts: #8d9199;
    --rule: #33363c;
    --router: #7aa7d6;
    --response: #7cbf95;
    --info-bg: #2a2d32;
    --info-edge: #5d626b;
    --info-fg: #a3a7ae;
    --tool: #b49ad6;
    --streaming: #8d9199;
    --link: #8fb4e3;
    --link-visited: #b49ad6;
    --error: #e08585;
    --harness: #d9a464;
    --banner-bg: #3d3420;
    --banner-edge: #8a6a2c;
    --banner-fg: #e6d3a3;
    --notice-bg: #3d3420;
    --notice-edge: #8a6a2c;
    --notice-fg: #e6d3a3;
    --input-bg: #2a2d32;
    --input-fg: #d6d7db;
  }
  :root[data-theme="dark"] a { color: var(--link); }
  :root[data-theme="dark"] a:visited { color: var(--link-visited); }
  :root[data-theme="dark"] input,
  :root[data-theme="dark"] button,
  :root[data-theme="dark"] select { background: var(--input-bg); color: var(--input-fg);
                                    border: 1px solid var(--border); }
  :root[data-theme="dark"] :is(input, button, select):disabled { color: var(--muted);
                                                                 opacity: .6; }
"""

# NAME / MODES are spliced from the Python constants (``+``, never f-strings:
# JS braces) so the cookie name and mode list cannot drift.
THEME_HEAD_JS: str = """<script>
(function () {
  "use strict";
  var NAME = """ + json.dumps(THEME_COOKIE) + """;
  var MODES = """ + json.dumps(list(THEME_MODES)) + """;
  var mq = window.matchMedia ? window.matchMedia("(prefers-color-scheme: dark)") : null;
  function readMode() {
    var m = document.cookie.match(new RegExp("(?:^|;\\\\s*)" + NAME + "=([^;]*)"));
    var v = "system";
    if (m) { try { v = decodeURIComponent(m[1]); } catch (e) { v = "system"; } }
    return MODES.indexOf(v) >= 0 ? v : "system";
  }
  var mode = readMode();
  function apply() {
    var dark = mode === "dark" || (mode === "system" && !!(mq && mq.matches));
    var root = document.documentElement;
    root.dataset.theme = dark ? "dark" : "light";
    root.dataset.themeMode = mode;
  }
  function onSystemChange() { if (mode === "system") { apply(); } }
  if (mq) {
    if (mq.addEventListener) { mq.addEventListener("change", onSystemChange); }
    else if (mq.addListener) { mq.addListener(onSystemChange); }
  }
  window.bobTheme = {
    mode: function () { return mode; },
    set: function (next) {
      mode = MODES.indexOf(next) >= 0 ? next : "system";
      document.cookie = NAME + "=" + mode + "; Path=/; Max-Age=31536000; SameSite=Lax" +
        (location.protocol === "https:" ? "; Secure" : "");
      apply();
    }
  };
  // bfcache restore / back-forward: another tab may have changed the cookie.
  window.addEventListener("pageshow", function () { mode = readMode(); apply(); });
  apply();
}());
</script>
"""

THEME_SWITCH_HTML: str = (
    '<select id="theme-select" aria-label="colour theme" autocomplete="off">'
    '<option value="system">system</option>'
    '<option value="light">light</option>'
    '<option value="dark">dark</option>'
    "</select>"
)
