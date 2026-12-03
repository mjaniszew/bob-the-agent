/**
 * Theme head script (task 27 contract, ported for task 28).
 *
 * One source for both the inline `<script>` in `index.html` (spliced in by
 * the `themeHeadScript` Vite plugin in `vite.config.ts`) and the Vitest
 * tests. It runs synchronously before first paint (no light flash):
 *
 * - reads the `bob_harness_theme` cookie (`system|light|dark`; anything else
 *   means `system`), resolves `system` through
 *   `matchMedia("(prefers-color-scheme: dark)")`;
 * - sets `<html data-theme="light|dark" data-theme-mode="...">` and toggles
 *   the `dark` class (shadcn/Tailwind dark variant);
 * - in `system` mode re-applies live on the media query's `change` event;
 * - `window.bobTheme.set(mode)` writes the cookie (1 year, Path=/,
 *   SameSite=Lax, `; Secure` on https, NOT HttpOnly: this script reads it)
 *   and re-applies; `window.bobTheme.mode()` returns the current mode;
 * - re-reads the cookie on `pageshow` (bfcache restore / another tab).
 *
 * The cookie is a non-secret display preference, never read by the server.
 */

export const THEME_COOKIE = 'bob_harness_theme'
export const THEME_MODES = ['system', 'light', 'dark'] as const
export type ThemeMode = (typeof THEME_MODES)[number]

export const THEME_HEAD_SCRIPT = `(function () {
  "use strict";
  var NAME = ${JSON.stringify(THEME_COOKIE)};
  var MODES = ${JSON.stringify(THEME_MODES)};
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
    root.classList.toggle("dark", dark);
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
  window.addEventListener("pageshow", function () { mode = readMode(); apply(); });
  apply();
}());`
