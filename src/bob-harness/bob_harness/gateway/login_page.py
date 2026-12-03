"""Web UI login page (task 25): username + password form for ``GET /login``.

:data:`LOGIN_PAGE` is one static HTML string in :mod:`bob_harness.gateway.ui`'s
style (inline CSS, inline JS, ZERO external URLs). The inline JS posts
``{username, password}`` as JSON to ``POST /api/login`` and, on success,
replaces the location with ``/``; the HttpOnly session cookie is set by the
server. Every message is written with ``textContent``; the password is never
stored client-side (no ``localStorage`` / ``sessionStorage``) and the page
never embeds any configured credential value. Theme (task 27): colours come
from :mod:`bob_harness.gateway.theme` (stored cookie mode applied; no switch).

:func:`render_login_page` swaps the ``<!--NOT_CONFIGURED-->`` placeholder for
a notice (and disables the form) when ``BOB_HARNESS_UI_PASSWORD`` is unset.
"""

from __future__ import annotations

from starlette.responses import Response

from bob_harness.gateway.theme import THEME_CSS, THEME_HEAD_JS

__all__ = ["LOGIN_PAGE", "render_login_page"]

_NOT_CONFIGURED_MARKER = "<!--NOT_CONFIGURED-->"
_NOT_CONFIGURED_NOTICE = (
    '<p id="login-not-configured" class="notice">Web UI login is not configured '
    "&mdash; set BOB_HARNESS_UI_PASSWORD (and optionally BOB_HARNESS_UI_USERNAME) "
    "and restart.</p>"
)

LOGIN_PAGE: str = (
    """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>bob-harness - sign in</title>
""" + THEME_HEAD_JS + """<style>
""" + THEME_CSS + """  body { font-family: sans-serif; margin: 0 8px 24px;
         background: var(--bg); color: var(--fg); }
  header { display: flex; justify-content: space-between; align-items: baseline;
           border-bottom: 2px solid var(--header-rule); margin-bottom: 10px; }
  .card { max-width: 340px; margin: 48px auto 0; border: 1px solid var(--border);
          border-radius: 6px; padding: 16px; }
  .card h2 { margin: 2px 0 12px; font-size: 14px; letter-spacing: 1px; }
  label { display: block; font-size: 13px; margin: 8px 0 4px; }
  input { width: 100%; box-sizing: border-box; padding: 6px; font-size: 14px; }
  button { margin-top: 14px; padding: 6px 14px; }
  #login-error { color: var(--error); font-size: 13px; margin: 10px 0 0; }
  .notice { background: var(--notice-bg); border: 1px solid var(--notice-edge);
            color: var(--notice-fg); padding: 8px;
            border-radius: 4px; font-size: 13px; }
</style>
</head>
<body>
<header>
  <h1>bob-harness</h1>
</header>
<div class="card">
  <h2>SIGN IN</h2>
  <!--NOT_CONFIGURED-->
  <form id="login-form" method="post" action="/api/login">
    <label for="login-username">Username</label>
    <input id="login-username" name="username" autocomplete="username" required autofocus>
    <label for="login-password">Password</label>
    <input id="login-password" type="password" name="password" autocomplete="current-password" required>
    <button id="login-submit" type="submit">Sign in</button>
    <p id="login-error" role="alert" hidden></p>
  </form>
</div>
<script>
(function () {
  "use strict";
  var form = document.getElementById("login-form");
  var errorBox = document.getElementById("login-error");
  var submit = document.getElementById("login-submit");

  function showError(text) {
    errorBox.textContent = text;
    errorBox.hidden = false;
  }

  form.addEventListener("submit", function (evt) {
    evt.preventDefault();
    errorBox.hidden = true;
    submit.disabled = true;
    fetch("/api/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username: form.username.value, password: form.password.value }),
      credentials: "same-origin"
    }).then(function (resp) {
      if (resp.ok) { window.location.replace("/"); return; }
      if (resp.status === 401) {
        showError("Invalid username or password.");
        form.password.value = "";
        form.password.focus();
      } else if (resp.status === 429) {
        showError("Too many attempts \\u2014 wait a minute.");
      } else if (resp.status === 503) {
        showError("Login not configured.");
      } else {
        showError("Login failed (" + resp.status + ").");
      }
    }).catch(function () {
      showError("Login failed (network).");
    }).finally(function () {
      submit.disabled = false;
    });
  });
}());
</script>
</body>
</html>
"""
)

_DISABLED_PAGE: str = (
    LOGIN_PAGE.replace(_NOT_CONFIGURED_MARKER, _NOT_CONFIGURED_NOTICE)
    .replace("autocomplete=\"username\" required autofocus>",
             "autocomplete=\"username\" required autofocus disabled>")
    .replace("autocomplete=\"current-password\" required>",
             "autocomplete=\"current-password\" required disabled>")
    .replace('<button id="login-submit" type="submit">', '<button id="login-submit" type="submit" disabled>')
)


def render_login_page(configured: bool) -> Response:
    """The ``GET /login`` response (``text/html``, ``Cache-Control: no-store``).
    ``configured=False`` (no ``BOB_HARNESS_UI_PASSWORD``) shows the
    not-configured notice and disables the form."""
    body = LOGIN_PAGE if configured else _DISABLED_PAGE
    return Response(body, media_type="text/html", headers={"Cache-Control": "no-store"})
