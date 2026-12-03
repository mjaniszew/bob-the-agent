"""Single-file gateway UI (DECISIONS.md D8, plan phase R6).

:func:`render_page` serves :data:`PAGE` — one static HTML string assembled at
import time (a constant, not a template) — for the ``GET /`` route registered
in :mod:`bob_harness.gateway.app`.

Design notes (bounded polish per D8):

- htmx is VENDORED only: the single script tag loads ``/static/htmx.min.js``
  served by the gateway; there are ZERO external/CDN URLs in the document.
- SSE: htmx's ``hx-ext="sse"`` alternative was REJECTED — the sse extension
  needs ``hx-swap="sse:..."`` / ``sse-swap`` attributes and a per-event server
  shape, while the plain ``EventSource`` JavaScript below is about 40 lines
  and dependency-free beyond htmx itself.
- Login (task 25): the page is served only to authenticated callers; the
  username/password form lives on ``GET /login``
  (:mod:`bob_harness.gateway.login_page`). The page never asks for the API key
  and stores nothing client-side: any ``401`` (chat form, htmx polls, the
  history ``fetch``) sends the browser to ``/login``. The header's "log out"
  button calls ``POST /api/logout`` (server-side revoke) and then goes to
  ``/login``.
- Fallback banner (m4b web half, section 7.3): sourced from the ``POST
  /api/chat`` answer like the route line (the htmx fragment's
  ``data-fallback="true"`` / the JSON ``fallback``): the banner shows
  permanently and ONE ``[harness] routed by fallback rules`` block goes right
  after the route line. A ``reply.chunk`` with ``source == "system"`` only
  (re)shows the banner. The reset button merely hides it CLIENT-SIDE and
  documents that the NEXT message routes normally again (design 7.3: "when
  quota returns, nothing to migrate") — no API call is invented. The
  ledger-backed half is the R5 transcript ``system`` banner data.
- The chat form keeps the server round-trip minimal: ``POST /api/chat`` is
  called by htmx (it auto-sends ``HX-Request``) with ``hx-swap="none"``; the
  gateway answers an htmx request with a tiny route-line fragment, and the
  after-request handler renders it as the ONE ``[routed to X]`` block (the
  SSE ``router`` chunk is ignored, so the route line is single-sourced) and
  uses its ``data-session-id`` to pin the hidden ``session_id`` input and
  open the ``EventSource`` stream. Regular (non-hx) clients still get the
  plain JSON.
- Typed blocks (UI improvement 3): every chat message is one
  ``renderMsg`` block ``<div class="msg msg-<type>">`` with a ``.ts``
  (HH:MM:SS; browser arrival time live, transcript ``ts`` on replay), a
  ``.tag`` and a ``.body`` filled via ``textContent`` only (agent text is
  untrusted). Types: ``[you]``, ``[routed to X]``, ``[response]``
  (``meta.response``), ``[info]`` (``meta.info``, the hermes footer),
  ``[tool]`` (``meta.activity`` / ``[tool]`` chunks), a transient
  ``[…]`` streaming block the final replaces (``retireStreaming`` turns a
  leftover one into a ``[harness]`` "stream interrupted" notice when the
  stream is closed/replaced or a new turn starts), ``[error]`` and
  ``[harness]``; an empty reply shows ``[response] (empty reply)``.
  ``session.status`` transitions update the header label, not the log.
- Pipeline progress (test-long-running-tasks): a ``reply.chunk`` with
  ``source == "status"`` renders as a ``[status]`` block (handled before
  the ``system`` banner branch); the history replay renders the transcript's
  ``system`` notes with ``source == "status"`` the same way.
- Harness commands (``/sessions``, ``/session "<id>"``, ``/new`` ...) are
  executed by the gateway; the page renders their ``.command-result``
  fragment as a ``[harness]`` (``data-ok="true"``) or ``[error]`` block and
  applies its intents: ``data-new-session="true"`` unpins the session
  (stream closed, input + label cleared), otherwise a different
  ``data-session-id`` is pinned through the same path as above. A successful
  ``/session`` switch clears the log (it shows only the target session),
  renders the command's first line and replays the history from
  ``GET /api/session/{id}?tail=500`` as typed blocks (``replayEvent``) right
  after that header; sending is locked until the replay settles.
  No command logic lives in the page.
- Theme (task 27): every colour is a CSS variable from
  :mod:`bob_harness.gateway.theme` (``THEME_CSS``; light = the pre-task-27
  colours unchanged). ``THEME_HEAD_JS`` runs in ``<head>`` before the
  ``<style>`` (no flash) and applies the ``bob_harness_theme`` cookie
  (``system`` default follows ``prefers-color-scheme`` live); the header
  ``#theme-select`` calls ``bobTheme.set``. Pure client-side; the server
  never reads the cookie. Constants are spliced with ``+`` (no f-strings:
  CSS/JS braces).
- Session/materials panes poll through htmx and insert the raw JSON/text
  response bodies (plain, bounded polish).

``render_page`` returns a ``Response`` so the app can serve the same string
byte-for-byte without a template engine.
"""

from __future__ import annotations

from starlette.responses import Response

from bob_harness.gateway.theme import THEME_CSS, THEME_HEAD_JS, THEME_SWITCH_HTML

__all__ = ["PAGE", "render_page"]

PAGE: str = (
    """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>bob-harness</title>
""" + THEME_HEAD_JS + """<script src="/static/htmx.min.js"></script>
<style>
""" + THEME_CSS + """  body { font-family: sans-serif; margin: 0 8px 24px;
         background: var(--bg); color: var(--fg); }
  header { display: flex; justify-content: space-between; align-items: baseline;
           border-bottom: 2px solid var(--header-rule); margin-bottom: 10px; }
  .grid { display: grid; grid-template-columns: 2fr 1fr; gap: 12px; }
  .pane { border: 1px solid var(--border); border-radius: 6px; padding: 8px; min-height: 40px; }
  .pane h2 { margin: 2px 0 8px; font-size: 14px; letter-spacing: 1px; }
  .panecols { font-size: 12px; white-space: pre-wrap; word-break: break-word;
              max-height: 420px; overflow: auto; background: var(--pane-bg); padding: 6px; }
  #chatlog { height: 420px; white-space: normal; font-size: 13px; }
  .banner { display: none; background: var(--banner-bg); border: 1px solid var(--banner-edge);
            color: var(--banner-fg); padding: 8px; margin: 8px 0; border-radius: 4px; }
  .banner button { margin-left: 8px; }
  form#chat-form { display: flex; gap: 6px; margin-top: 8px; }
  form#chat-form input[type=text] { flex: 1; }
  .muted { color: var(--muted); font-size: 12px; }
  .msg { margin: 0 0 6px; padding: 4px 6px 6px; border-bottom: 1px solid var(--rule); }
  .msg .ts { color: var(--ts); font-family: monospace; font-size: 11px; margin-right: 6px; }
  .msg .tag { font-weight: 600; margin-right: 6px; }
  .msg .body { white-space: pre-wrap; word-break: break-word; }
  .msg pre.body { display: block; margin: 4px 0 0; font-size: 12px; }
  .msg-user .tag { color: var(--fg); }
  .msg-router .tag, .msg-router .body { color: var(--router); }
  .msg-response .tag { color: var(--response); }
  .msg-info { background: var(--info-bg); border-left: 3px solid var(--info-edge); }
  .msg-info .tag { color: var(--info-fg); }
  .msg-info pre.body { color: var(--info-fg); }
  .msg-tool .tag, .msg-tool .body { color: var(--tool); font-size: 12px; }
  .msg-streaming { color: var(--streaming); font-style: italic; }
  .msg-error .tag, .msg-error .body { color: var(--error); }
  .msg-harness .tag, .msg-harness .body { color: var(--harness); }
</style>
</head>
<body>
<header>
  <h1>bob-harness</h1>
  <div>
    <span class="muted" id="session-label">no session yet</span>
    <span class="muted" id="stream-status">stream: off</span>
    """ + THEME_SWITCH_HTML + """
    <button id="logout" type="button">log out</button>
  </div>
</header>

<div id="fallback-banner" class="banner">
  <span>routed by fallback rules</span>
  <button id="reset-banner" type="button">route this session normally again</button>
</div>

<div class="grid">
  <div>
    <div class="pane">
      <h2>chat</h2>
      <div class="panecols" id="chatlog"></div>
      <form id="chat-form" hx-post="/api/chat" hx-target="#chatlog" hx-swap="none">
        <input type="text" name="text" id="chat-text" autocomplete="off"
               placeholder="message the harness..." required>
        <input type="hidden" name="session_id" id="session-id-input" value="">
        <button type="submit">send</button>
      </form>
    </div>
    <div class="pane">
      <h2>tasks</h2>
      <div id="tasks" hx-get="/api/tasks" hx-trigger="load, every 5s" hx-swap="innerHTML" data-answer-swap="/api/tasks/answer/"></div>
    </div>
  </div>
  <div>
    <div class="pane">
      <h2>sessions</h2>
      <div class="panecols" id="sessions" hx-get="/api/sessions" hx-trigger="load, every 5s"></div>
    </div>
    <div class="pane">
      <h2>materials</h2>
      <div class="panecols" id="materials" hx-get="/materials" hx-trigger="load, every 30s"></div>
    </div>
  </div>
</div>

<script>
(function () {
  "use strict";
  var sessionId = null;
  var evtSource = null;

  function el(id) { return document.getElementById(id); }

  function hhmmss(iso) {
    var d = iso ? new Date(iso) : new Date();
    if (isNaN(d.getTime())) { d = new Date(); }
    return d.toTimeString().slice(0, 8);
  }

  // While a /session history replay renders, blocks without an explicit
  // position go right after this cursor (the switch header, then each
  // replayed block), so live blocks can never interleave with the history.
  var replayCursor = null;

  // One message block; textContent only (agent text is untrusted).
  function renderMsg(type, tag, body, ts, before) {
    var log = el("chatlog");
    var div = document.createElement("div");
    div.className = "msg msg-" + type;
    var t = document.createElement("span"); t.className = "ts"; t.textContent = hhmmss(ts);
    var g = document.createElement("span"); g.className = "tag"; g.textContent = tag;
    // info + harness bodies are monospace <pre> (footer / /sessions columns).
    var b = document.createElement(type === "info" || type === "harness" ? "pre" : "span");
    b.className = "body"; b.textContent = body || "";
    // Spaces between spans so innerText/copy reads "15:25:49 [routed to hermes] Casual greeting".
    div.appendChild(t); div.appendChild(document.createTextNode(" "));
    div.appendChild(g); div.appendChild(document.createTextNode(" "));
    div.appendChild(b);
    var ref = before || null;
    if (replayCursor && !before) {
      if (replayCursor.parentNode === log) { ref = replayCursor.nextSibling; }
      replayCursor = div;
    }
    log.insertBefore(div, ref);
    log.scrollTop = log.scrollHeight;
    return div;
  }

  var TAGS = { user: "[you]", error: "[error]", tool: "[tool]", harness: "[harness]", muted: "[harness]" };
  // Plan 1/2 call sites pass "[you] text" etc.; strip a duplicated leading tag.
  function appendLine(kind, text) {
    var type = TAGS[kind] ? (kind === "muted" ? "harness" : kind) : "harness";
    var tag = TAGS[kind] || "[harness]";
    var body = String(text || "");
    if (body.indexOf(tag + " ") === 0) { body = body.slice(tag.length + 1); }
    return renderMsg(type, tag, body);
  }

  // An agent final: [tool] activity, then [response] (meta.response, the
  // full text for finals without the split) and [info] (meta.info).
  function renderFinal(payload, ts) {
    var meta = payload.meta || {};
    if (meta.failed) { renderMsg("error", "[error]", payload.text, ts); return; }
    (meta.activity || []).forEach(function (a) { renderMsg("tool", "[tool]", a, ts); });
    var response = (meta.response !== undefined && meta.response !== null) ? meta.response : payload.text;
    if (response) { renderMsg("response", "[response]", response, ts); }
    else if (!meta.info) { renderMsg("response", "[response]", "(empty reply)", ts); }
    if (meta.info) { renderMsg("info", "[info]", meta.info, ts); }
  }

  // The route line is single-sourced from the POST /api/chat answer. A live
  // one goes right after its turn's [you] block (``after``): with a fast run
  // the SSE blocks may already be showing when the POST answer arrives.
  function renderRoute(agent, title, ts, after) {
    var before = (after && after.parentNode === el("chatlog")) ? after.nextSibling : null;
    return renderMsg("router", "[routed to " + (agent || "?") + "]", title || "", ts, before);
  }

  // A transcript event (GET /api/session/{id}) in the live format, stamped
  // with its recorded time.
  function replayEvent(ev) {
    var d = ev.data || {};
    if (ev.kind === "user") { renderMsg("user", "[you]", d.text, ev.ts); }
    else if (ev.kind === "router") {
      renderRoute(d.agent, (d.task_title || "") + pipelineTag(d.pipeline), ev.ts);
    }
    else if (ev.kind === "agent_final") { renderFinal({ text: d.text, meta: d.meta }, ev.ts); }
    else if (ev.kind === "system" && d.source === "status") {
      renderMsg("harness", "[status]", statusBody(d.note), ev.ts);
    }
  }

  // The route line's " [pipeline X]" suffix (same as the live htmx line).
  function pipelineTag(pipeline) {
    return pipeline ? " [pipeline " + pipeline + "]" : "";
  }

  // A pipeline status text without its "[status] " prefix (the tag shows it).
  function statusBody(text) {
    text = String(text || "");
    return text.indexOf("[status] ") === 0 ? text.slice(9) : text;
  }

  // No new message while a history replay is in flight.
  function setSendLocked(locked) {
    el("chat-text").readOnly = locked;
    el("chat-form").querySelector("button[type=submit]").disabled = locked;
  }

  // Replay a session's history right after its switch header (``anchor``).
  function replaySession(sid, anchor) {
    setSendLocked(true);
    fetch("/api/session/" + encodeURIComponent(sid) + "?tail=500").then(function (resp) {
      if (resp.status === 401) { window.location.assign("/login"); return null; }
      if (!resp.ok) { throw new Error(String(resp.status)); }
      return resp.json();
    }).then(function (data) {
      if (data === null) { return; }
      replayCursor = anchor;
      try { (data.events || []).forEach(replayEvent); } finally { replayCursor = null; }
    }).catch(function (err) {
      appendLine("error", "history unavailable: " + err.message);
    }).finally(function () {
      setSendLocked(false);
    });
  }

  // A streaming block whose final can no longer arrive (stream closed or
  // replaced, or a new turn starts) is retired: an empty one is removed,
  // otherwise it becomes a [harness] notice, so a later turn's chunks never
  // feed an old block.
  function retireStreaming() {
    var streaming = el("chatlog").querySelector(".msg-streaming");
    if (!streaming) { return; }
    if (streaming.querySelector(".body").textContent) {
      renderMsg("harness", "[harness]",
        "(stream interrupted \\u2014 reply not received; see /session history)", null, streaming);
    }
    streaming.parentNode.removeChild(streaming);
  }

  function showBanner() {
    el("fallback-banner").style.display = "block";
  }

  // Reset affordance (section 7.3): the next message routes normally again;
  // there is nothing to migrate, so this only dismisses the banner client-side.
  el("reset-banner").addEventListener("click", function () {
    el("fallback-banner").style.display = "none";
  });

  function setStatus(text) { el("stream-status").textContent = "stream: " + text; }

  // Improvement 1: clear the field on every send. htmx 2 has already
  // collected the form values when htmx:beforeRequest fires, so the request
  // still carries the text. The sent text is kept for restoreUnsent().
  var lastSent = "";
  var pendingUser = null;  // the live turn's [you] block: its route line goes right after it
  el("chat-form").addEventListener("htmx:beforeRequest", function (evt) {
    if (evt.detail.elt !== el("chat-form")) { return; }
    var input = el("chat-text");
    lastSent = input.value;
    // A new chat turn retires a leftover streaming block; a harness command
    // ("/sessions" mid-run) leaves the live one alone (/new and /session
    // retire it through resetSession/openStream).
    if (lastSent.charAt(0) !== "/") { retireStreaming(); }
    pendingUser = appendLine("user", "[you] " + lastSent);
    input.value = "";
    input.focus();
  });

  // A failed send must never lose the message: put it back unless the user
  // already started typing a new one.
  function restoreUnsent() {
    var input = el("chat-text");
    if (!input.value && lastSent) { input.value = lastSent; }
  }

  function openStream(sid) {
    if (evtSource) { evtSource.close(); evtSource = null; }
    retireStreaming();
    if (!sid) { setStatus("off"); return; }
    evtSource = new EventSource("/api/chat/stream?session_id=" + sid);
    el("session-label").textContent = "session " + sid;
    setStatus("connecting");
    evtSource.addEventListener("reply.chunk", function (ev) {
      var payload = JSON.parse(ev.data);
      setStatus("live");
      // Pipeline progress lines ("[status] ..."): one [status] block each.
      if (payload.source === "status") {
        renderMsg("harness", "[status]", statusBody(payload.text));
        el("chatlog").scrollTop = el("chatlog").scrollHeight;
        return;
      }
      // The fallback notice block comes from the POST answer; the SSE
      // system chunk only (re)shows the banner.
      if (payload.source === "system") { showBanner(); return; }
      // The route line comes from the POST answer: the SSE copy is ignored.
      if (payload.source === "router") { return; }
      var text = String(payload.text || "");
      if (text.indexOf("[tool] ") === 0) { renderMsg("tool", "[tool]", text.slice(7)); return; }
      // Agent lines only feed ONE transient block; the final replaces it.
      var streaming = el("chatlog").querySelector(".msg-streaming");
      if (!streaming) { streaming = renderMsg("streaming", "[\\u2026]", ""); }
      streaming.querySelector(".body").textContent += text + "\\n";
      el("chatlog").scrollTop = el("chatlog").scrollHeight;
    });
    evtSource.addEventListener("reply.final", function (ev) {
      var payload = JSON.parse(ev.data);
      var streaming = el("chatlog").querySelector(".msg-streaming");
      if (streaming) { streaming.parentNode.removeChild(streaming); }
      renderFinal(payload);
    });
    // State transitions are shown in the header, not as log lines.
    evtSource.addEventListener("session.status", function (ev) {
      var payload = JSON.parse(ev.data);
      el("session-label").textContent = "session " + sid + " (" + payload.new + ")";
    });
    // Heartbeat marker: the stream is alive; shown in the status bar only.
    evtSource.addEventListener("heartbeat", function () { setStatus("alive"); });
    evtSource.onerror = function () {
      // CONNECTING = the browser retries by itself; CLOSED = it gave up.
      setStatus(this.readyState === EventSource.CLOSED
        ? "closed" : "interrupted (reconnects auto)");
    };
  }

  // Harness command "/new": forget the pinned session; the next message
  // starts a fresh one.
  function resetSession() {
    if (evtSource) { evtSource.close(); evtSource = null; }
    retireStreaming();
    setStatus("off");
    sessionId = null;
    el("session-id-input").value = "";
    el("session-label").textContent = "no session yet";
  }

  // Any 401 (htmx polls, chat form) means the session is gone: go to /login.
  // The chat-form 401 branch below redirects too (harmless duplicate).
  document.body.addEventListener("htmx:responseError", function (evt) {
    if (evt.detail.xhr && evt.detail.xhr.status === 401) { window.location.assign("/login"); }
  });

  // Theme switch (task 27): THEME_HEAD_JS is a synchronous inline <head>
  // script, so window.bobTheme exists (and the stored mode is applied)
  // before this end-of-body IIFE runs.
  // Guarded so a missing head script can never break the wiring below
  // (logout). The head script's pageshow listener re-reads the cookie first;
  // this one then syncs the select.
  var themeSelect = el("theme-select");
  if (window.bobTheme && themeSelect) {
    themeSelect.value = window.bobTheme.mode();
    themeSelect.addEventListener("change", function () {
      window.bobTheme.set(themeSelect.value);
    });
    window.addEventListener("pageshow", function () {
      themeSelect.value = window.bobTheme.mode();
    });
  }

  el("logout").addEventListener("click", function () {
    fetch("/api/logout", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: "{}",
      credentials: "same-origin"
    }).finally(function () {
      window.location.assign("/login");
    });
  });

  el("chat-form").addEventListener("htmx:afterRequest", function (evt) {
    if (evt.detail.elt !== el("chat-form")) { return; }
    var detail = evt.detail;
    var xhr = detail.xhr;
    if (!xhr) { return; }
    if (xhr.status === 401) {
      // The global htmx:responseError listener redirects too (harmless duplicate).
      restoreUnsent();
      window.location.assign("/login");
      return;
    }
    if (detail.successful !== true) {
      appendLine("error", "request failed: " + (xhr.status || "network"));
      restoreUnsent();
      return;
    }
    var sid = null;
    var routeBlock = null;
    var fellBack = false;
    var replay = null;
    var replayAnchor = null;
    var body = xhr.responseText || "";
    // htmx requests receive the route-line fragment (or, for a harness
    // command, a .command-result fragment whose data attributes carry the
    // intents to apply); API callers receive JSON. hx-swap="none": the page
    // renders both as typed blocks itself.
    if (body.charAt(0) === "<") {
      var doc = new DOMParser().parseFromString(body, "text/html");
      var cmd = doc.querySelector(".command-result");
      if (cmd) {
        var ok = cmd.getAttribute("data-ok") === "true";
        var pre = cmd.querySelector("pre");
        var text = (pre || cmd).textContent;
        var target = cmd.getAttribute("data-session-id") || null;
        if (ok && cmd.getAttribute("data-command") === "session" && target) {
          // A /session switch: the log shows only the target session — it is
          // cleared, then the header line, then the history replayed as
          // typed blocks right after it (the command already ran server-side).
          el("chatlog").textContent = "";
          pendingUser = null;
          replayAnchor = renderMsg("harness", "[harness]", text.split("\\n")[0]);
          replay = target;
        } else {
          renderMsg(ok ? "harness" : "error", ok ? "[harness]" : "[error]", text);
        }
        if (cmd.getAttribute("data-new-session") === "true") { resetSession(); return; }
        sid = target;
      } else {
        var node = doc.querySelector("[data-session-id]");
        if (node) {
          sid = node.getAttribute("data-session-id");
          var m = /^\\[routed to ([^\\]]+)\\]\\s*([\\s\\S]*)$/.exec(node.textContent);
          if (m) { routeBlock = renderRoute(m[1], m[2], null, pendingUser); }
          fellBack = node.getAttribute("data-fallback") === "true";
        }
      }
    } else {
      try {
        var data = JSON.parse(body);
        sid = data.session_id;
        var route = data.route || {};
        routeBlock = renderRoute(route.agent, (route.task_title || "") + pipelineTag(route.pipeline),
          null, pendingUser);
        fellBack = data.fallback === true;
      } catch (err) { /* non-JSON body: nothing to pin */ }
    }
    if (fellBack) {
      showBanner();
      renderMsg("harness", "[harness]", "routed by fallback rules", null,
        routeBlock ? routeBlock.nextSibling : null);
    }
    if (replay) { replaySession(replay, replayAnchor); }
    if (sid && sid !== sessionId) {
      sessionId = sid;
      el("session-id-input").value = sid;
      openStream(sid);
    }
  });
}());
</script>
</body>
</html>
"""
)


def render_page() -> Response:
    """The ``GET /`` response: :data:`PAGE` as ``text/html``. Served ONLY to
    authenticated callers; the gateway redirects everyone else to ``/login``."""
    return Response(PAGE, media_type="text/html")
