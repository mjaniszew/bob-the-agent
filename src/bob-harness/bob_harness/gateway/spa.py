"""Serving the React web dashboard (task 28).

The SPA is built by ``scripts/web.sh build`` (or the Dockerfile web stage)
from ``src/bob-harness/web`` into :data:`SPA_DIR` (gitignored). The gateway
serves the same ``index.html`` for every SPA route (auth handled by the
caller) with ``Cache-Control: no-store``, and the hashed bundle files under
``/assets`` publicly with a one-year immutable cache. The bundle is looked up
per request, so a rebuild is picked up without a restart; a missing bundle
answers ``503`` with the build hint instead of a broken page.
"""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, PlainTextResponse, Response
from starlette.staticfiles import StaticFiles
from starlette.types import Scope

__all__ = [
    "ASSET_CACHE_CONTROL",
    "INDEX_CACHE_CONTROL",
    "NOT_BUILT_DETAIL",
    "SPA_DIR",
    "SPA_ROUTES",
    "mount_assets",
    "spa_index_response",
]

SPA_DIR = Path(__file__).resolve().parent / "static" / "app"

# Auth-gated client-side routes (``/login`` is public and handled separately).
SPA_ROUTES: tuple[str, ...] = ("/", "/chat", "/tasks", "/jobs", "/skills")

INDEX_CACHE_CONTROL = "no-store"
ASSET_CACHE_CONTROL = "public, max-age=31536000, immutable"
NOT_BUILT_DETAIL = "web UI not built — run scripts/web.sh build"


def spa_index_response(spa_dir: Path = SPA_DIR) -> Response:
    """``index.html`` (never cached) or ``503`` with the build hint."""
    index = spa_dir / "index.html"
    if not index.is_file():
        return PlainTextResponse(
            NOT_BUILT_DETAIL, status_code=503, headers={"Cache-Control": INDEX_CACHE_CONTROL}
        )
    return FileResponse(
        index, media_type="text/html", headers={"Cache-Control": INDEX_CACHE_CONTROL}
    )


class _AssetFiles(StaticFiles):
    """StaticFiles for the hashed Vite bundle: long immutable cache on hits,
    and a missing directory (bundle not built yet) is a plain 404, not a
    startup/config error. Path traversal is rejected by StaticFiles itself
    (resolved paths must stay inside the directory)."""

    async def check_config(self) -> None:
        if self.directory is not None and not Path(self.directory).is_dir():
            return  # not built (yet): lookups simply miss -> 404
        await super().check_config()

    async def get_response(self, path: str, scope: Scope) -> Response:
        response = await super().get_response(path, scope)
        if response.status_code == 200:
            response.headers["Cache-Control"] = ASSET_CACHE_CONTROL
        return response


def mount_assets(app: FastAPI, spa_dir: Path = SPA_DIR) -> None:
    """Mount the public ``/assets`` route over ``<spa_dir>/assets``."""
    app.mount(
        "/assets",
        _AssetFiles(directory=spa_dir / "assets", check_dir=False),
        name="spa-assets",
    )
