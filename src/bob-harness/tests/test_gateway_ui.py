"""Gateway UI single-file tests (DECISIONS.md D8; TEST_PLAN row 13)."""

from __future__ import annotations

from pathlib import Path

from fastapi.responses import Response
from fastapi.testclient import TestClient

from bob_harness.config import HarnessConfig
from bob_harness.gateway.ui import PAGE, render_page
from bob_harness.tasks import TaskDir, TaskStore
from tests.test_gateway_app import HEADERS, make_app  # reuse the app harness


def test_page_markers() -> None:
    for marker in (
        'hx-post="/api/chat"',
        'hx-target="#chatlog"',
        'hx-swap="none"',
        'hx-get="/api/sessions"',
        'hx-get="/materials"',
        'hx-trigger="load, every 5s"',
        'hx-trigger="load, every 30s"',
        "/api/chat/stream",
        'id="sessions"',
        'id="tasks"',
        'id="materials"',
        'id="fallback-banner"',
        'id="chatlog"',
        'id="reset-banner"',
        'name="text"',
        'name="session_id"',
        '/static/htmx.min.js',
    ):
        assert marker in PAGE, f"missing UI marker: {marker}"


def test_page_zero_external_urls() -> None:
    for needle in ("src=\"http", "href=\"http", "unpkg", "jsdelivr", "cdn", "http://", "https://"):
        assert needle not in PAGE, f"external reference found: {needle}"


def test_login_page_zero_external_urls() -> None:
    from bob_harness.gateway.login_page import LOGIN_PAGE

    for needle in ("src=\"http", "href=\"http", "unpkg", "jsdelivr", "cdn", "http://", "https://"):
        assert needle not in LOGIN_PAGE, f"external reference found: {needle}"
    for banned in ("localStorage", "sessionStorage", "innerHTML", "window.prompt"):
        assert banned not in LOGIN_PAGE, f"login page must not use {banned}"


def test_stream_error_status_and_logout_csrf_header() -> None:
    # the stream status never promises reconnects once the browser gave up
    assert "EventSource.CLOSED" in PAGE
    assert '"closed"' in PAGE
    # logout is a JSON POST (the gateway 415s anything else: CSRF)
    assert 'fetch("/api/logout"' in PAGE
    logout_js = PAGE[PAGE.index('fetch("/api/logout"'):][:200]
    assert '"Content-Type": "application/json"' in logout_js and "body: \"{}\"" in logout_js


def test_banner_semantics() -> None:
    # banner div + the JS branch that raises it (>= 2 occurrences, row 13)
    assert PAGE.count("fallback") >= 2
    assert 'id="fallback-banner"' in PAGE
    assert "routed by fallback rules" in PAGE
    assert 'payload.source === "system"' in PAGE  # reply.chunk fallback marker
    # the notice is sourced from the POST /api/chat answer (htmx fragment /
    # JSON), not from the long-dead reply.final meta.fallback branch
    assert 'getAttribute("data-fallback")' in PAGE
    assert "data.fallback" in PAGE
    assert "meta.fallback" not in PAGE
    assert "meta.failed" in PAGE  # honest failed-final relay


def test_reset_is_client_side_only() -> None:
    index = PAGE.index('id="reset-banner"')
    snippet = PAGE[index : PAGE.index("</div>", index)]  # the banner block only
    assert "route this session normally again" in snippet
    assert "/api/handoff" not in snippet
    assert "/api/chat" not in snippet


def test_htmx_vendored_only() -> None:
    assert PAGE.count("<script src=") == 1
    assert '<script src="/static/htmx.min.js"></script>' in PAGE


def test_render_page_response() -> None:
    result = render_page()
    assert isinstance(result, Response)
    assert result.media_type == "text/html"
    assert result.body == PAGE.encode("utf-8")


def test_get_route_serves_page(tmp_volume: Path, cfg: HarnessConfig) -> None:
    app, *_ = make_app(cfg)
    with TestClient(app) as client:
        response = client.get("/", headers=HEADERS)
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/html")
        assert response.text == PAGE


def test_tasks_pane_polls_api() -> None:
    # R11/U1: the tasks pane is a live htmx poller like the sessions pane.
    assert 'id="tasks" hx-get="/api/tasks"' in PAGE
    assert 'hx-trigger="load, every 5s" hx-swap="innerHTML"' in PAGE
    assert "coming in R10" not in PAGE


def test_tasks_fragment_roundtrip(tmp_volume: Path, cfg: HarnessConfig) -> None:
    # Del tmp_volume: cfg already points the TaskStore at the tmp volume.
    del tmp_volume
    store = TaskStore(cfg)
    task_id = store.create_inbox_task("plain created chore", origin="user")
    destination = store.move_from_inbox(task_id)
    TaskDir.birth(destination, cfg, origin="user")
    app, *_ = make_app(cfg)
    with TestClient(app) as client:
        hx = client.get("/api/tasks", headers={**HEADERS, "HX-Request": "true"})
        assert hx.status_code == 200
        assert hx.headers["content-type"].startswith("text/html")
        fragment = hx.text
        assert 'class="taskrow"' in fragment
        assert f"#{task_id}" in fragment
        assert ">new<" in fragment  # born state: the plain-text badge text
        assert "d0" in fragment  # depth from state.json
        assert "<form" not in fragment  # plain created task: NO answer form
        # The JSON path stays exactly as-is for non-hx callers.
        plain = client.get("/api/tasks", headers=HEADERS)
        assert plain.status_code == 200
        assert plain.headers["content-type"].startswith("application/json")
        assert plain.json()[0]["id"] == task_id


def test_input_clear_hooks_present() -> None:
    assert 'addEventListener("htmx:beforeRequest"' in PAGE
    assert "evt.detail.elt" in PAGE
    assert "restoreUnsent" in PAGE


def test_command_result_hooks_present() -> None:
    assert "data-new-session" in PAGE
    assert ".command-result" in PAGE


def test_renderer_markers() -> None:
    for needle in ("function renderMsg(", "msg-response", "msg-info", "meta.response", "meta.info", "[response]", "[info]"):
        assert needle in PAGE


def test_status_chunks_render_as_status_lines() -> None:
    """test-long-running-tasks: pipeline [status] chunks are shown (not swallowed
    by the system->banner branch) and replayed from the transcript."""
    assert 'payload.source === "status"' in PAGE
    assert 'renderMsg("harness", "[status]"' in PAGE
    # status lines must be handled BEFORE the system->banner branch
    assert PAGE.index('payload.source === "status"') < PAGE.index('payload.source === "system"')
    # history replay renders transcript status notes too
    assert 'd.source === "status"' in PAGE


def test_route_line_shows_pipeline_tag_on_replay_and_json_answer() -> None:
    """The replayed / JSON-answer route line carries the same ``[pipeline X]``
    suffix as the live htmx route line."""
    assert PAGE.count("pipelineTag(") >= 3  # definition + replay + JSON answer
    assert "pipelineTag(d.pipeline)" in PAGE
    assert "pipelineTag(route.pipeline)" in PAGE
