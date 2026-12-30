"""FastAPI application factory."""

from __future__ import annotations

import gzip
import os
import traceback
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import Headers, MutableHeaders

from ..logger import get_logger
from .routes.settings import router as settings_router
from .routes.sessions import router as sessions_router
from .routes.users import router as users_router
from .routes.segments import router as segments_router
from .routes.scanner_routes import router as scanner_router
from .routes.thumbnails import router as thumbnails_router
from .routes.hayaa_routes import router as hayaa_router
from .routes.mcp_routes import router as mcp_router
from .routes.analytics_routes import router as analytics_router
from .routes.marker_routes import router as marker_router
from .routes.import_routes import router as import_router
from .routes.events_routes import router as events_router
from .routes.enforcement_routes import router as enforcement_router
from .routes.setup_routes import router as setup_router

STATIC_DIR = Path(__file__).parent / "static"

# index.html names the current bundle, so the browser must revalidate it on every
# load (a cheap 304 via ETag); without this Safari kept serving the pre-deploy
# shell and its old JavaScript (#94).
_SHELL_CACHE = "no-cache"
# Vite puts a content hash in every asset file name, so a cached copy is never stale.
_ASSET_CACHE = "public, max-age=31536000, immutable"


class _HashedAssets(StaticFiles):
    """Static files whose names change whenever their content does."""

    async def get_response(self, path: str, scope):
        response = await super().get_response(path, scope)
        if response.status_code in (200, 304):
            response.headers["Cache-Control"] = _ASSET_CACHE
        return response
_GZIP_MIN_BYTES = 1024
_GZIP_MEDIA_PREFIXES = (
    b"application/json",
    b"application/javascript",
    b"text/javascript",
    b"text/css",
    b"text/html",
)


class _SelectiveGZipMiddleware:
    """Compress JSON/JS/CSS/HTML responses without buffering SSE, video, images, or byte ranges."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        accept_encoding = headers.get("accept-encoding", "")
        path = scope.get("path", "")
        if (
            "gzip" not in accept_encoding.lower()
            or path.startswith("/api/events")
            or "range" in headers
        ):
            await self.app(scope, receive, send)
            return

        start_msg = None
        should_gzip = False
        chunks: list[bytes] = []

        async def send_wrapper(message):
            nonlocal start_msg, should_gzip
            if message["type"] == "http.response.start":
                status = message.get("status", 200)
                raw_headers = message.get("headers", [])
                ctype = b""
                has_encoding = False
                for k, v in raw_headers:
                    lk = k.lower()
                    if lk == b"content-type":
                        ctype = v.lower()
                    elif lk == b"content-encoding":
                        has_encoding = True
                if (
                    status == 200
                    and not has_encoding
                    and any(ctype.startswith(p) for p in _GZIP_MEDIA_PREFIXES)
                ):
                    should_gzip = True
                    start_msg = message
                    return
                await send(message)
                return

            if message["type"] == "http.response.body":
                if not should_gzip:
                    await send(message)
                    return
                body = message.get("body", b"")
                if body:
                    chunks.append(body)
                if message.get("more_body", False):
                    return
                full = b"".join(chunks)
                chunks.clear()
                resp_headers = MutableHeaders(scope=start_msg)
                if len(full) >= _GZIP_MIN_BYTES:
                    full = gzip.compress(full, compresslevel=5)
                    resp_headers["Content-Encoding"] = "gzip"
                    resp_headers["Content-Length"] = str(len(full))
                    vary = resp_headers.get("Vary", "")
                    if "accept-encoding" not in vary.lower():
                        resp_headers["Vary"] = f"{vary}, Accept-Encoding" if vary else "Accept-Encoding"
                await send(start_msg)
                await send({"type": "http.response.body", "body": full, "more_body": False})
                return

            await send(message)

        await self.app(scope, receive, send_wrapper)


logger = get_logger(__name__)


def create_app() -> FastAPI:
    app = FastAPI(
        title="Cleanplex",
        description="Plex content filter service",
        version="0.2.9",
    )

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception) -> JSONResponse:
        logger.error(
            "Unhandled error %s %s — %s\n%s",
            request.method,
            request.url.path,
            exc,
            traceback.format_exc(),
        )
        return JSONResponse(status_code=500, content={"detail": str(exc)})

    # The SPA is served from this origin and the Vite dev server proxies /api, so no
    # cross-origin caller is needed; extra origins are opt-in (#155).
    cors_origins = [o.strip() for o in os.environ.get("CLEANPLEX_CORS_ORIGINS", "").split(",") if o.strip()]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.add_middleware(_SelectiveGZipMiddleware)

    app.include_router(settings_router)
    app.include_router(sessions_router)
    app.include_router(users_router)
    app.include_router(segments_router)
    app.include_router(scanner_router)
    app.include_router(thumbnails_router)
    app.include_router(hayaa_router)
    app.include_router(mcp_router)
    app.include_router(analytics_router)
    app.include_router(marker_router)
    app.include_router(import_router)
    app.include_router(events_router)
    app.include_router(enforcement_router)
    app.include_router(setup_router)

    # Serve built React frontend (if present)
    if STATIC_DIR.exists():
        app.mount("/assets", _HashedAssets(directory=str(STATIC_DIR / "assets")), name="assets")

        @app.get("/", include_in_schema=False)
        @app.get("/{full_path:path}", include_in_schema=False)
        async def serve_spa(full_path: str = ""):
            index = STATIC_DIR / "index.html"
            if index.exists():
                return FileResponse(str(index), headers={"Cache-Control": _SHELL_CACHE})
            return {"message": "Cleanplex API running. Frontend not built yet."}

    return app
