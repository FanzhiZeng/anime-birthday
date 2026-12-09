"""FastAPI application factory for the SQLite-backed gallery."""
import logging
import re
import sqlite3
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers, MutableHeaders
from starlette.exceptions import HTTPException
from starlette.staticfiles import StaticFiles

from anime_bday.config import AppConfig, load_config
from anime_bday.db import Database
from anime_bday.scheduler import SchedulerService
from anime_bday.web import routes_admin, routes_member, routes_public
from anime_bday.web.deps import ApiError

STATIC = Path(__file__).with_name("static")


class GalleryStaticFiles(StaticFiles):
    """Send small UI text assets in one response; retain Starlette's path and cache checks."""
    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        if isinstance(response, FileResponse) and Path(response.path).suffix in {".css", ".js", ".html"}:
            headers = dict(response.headers)
            headers.pop("accept-ranges", None)
            content = b"" if scope["method"] == "HEAD" else await run_in_threadpool(Path(response.path).read_bytes)
            return Response(content, status_code=response.status_code, headers=headers)
        return response


HEADERS = {
    "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Cross-Origin-Opener-Policy": "same-origin-allow-popups",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Permissions-Policy": "camera=(), geolocation=(), microphone=()",
    "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self'; "
        "img-src 'self' data: blob:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'",
}


def error(status, code, message, detail=None):
    return JSONResponse({"error": {"code": code, "message": message, "detail": detail}}, status_code=status)


def http_error_response(exc):
    return error(exc.status_code, "TOO_LARGE" if exc.status_code == 413 else "HTTP_ERROR", str(exc.detail))


def same_origin(value, scheme, host):
    try:
        origin = urlsplit(value)
        expected = urlsplit(f"{scheme}://{host}")
        default_port = 443 if scheme == "https" else 80
        return (origin.scheme == scheme and origin.username is None and bool(origin.hostname)
                and origin.hostname == expected.hostname and expected.username is None
                and (origin.port if origin.port is not None else default_port)
                == (expected.port if expected.port is not None else default_port))
    except ValueError:
        return False


class RequestPolicy:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = Headers(scope=scope)
        started = False

        async def send_headers(message):
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                result = MutableHeaders(scope=message)
                result.update(HEADERS)
                result.add_vary_header("Sec-Fetch-Dest, Sec-Fetch-Mode, Sec-Fetch-Site")
                if scope["path"].startswith("/api/"):
                    result["Cache-Control"] = "private, no-store"
            if scope["method"] == "HEAD" and message["type"] == "http.response.body":
                message = {**message, "body": b""}
            await send(message)

        if scope["method"] not in ("GET", "HEAD", "OPTIONS"):
            site = headers.get("sec-fetch-site")
            origin = headers.get("origin") or headers.get("referer", "")
            scheme = "https" if scope["app"].state.db.cfg.web.cookie_secure else scope["scheme"]
            if ((site is not None and site not in ("same-origin", "none")) or
                    (site is None and "cookie" in headers and not same_origin(origin, scheme, headers.get("host", "")))):
                return await error(403, "FORBIDDEN_ORIGIN", "请求来源未获授权。")(scope, receive, send_headers)

        media_type = headers.get("content-type", "").partition(";")[0].strip().lower()
        upload = (scope["method"] == "POST" and media_type == "multipart/form-data" and
                  re.fullmatch(r"/api/admin/runs/[^/]+/redraw", scope["path"]))
        maximum = 128 * 1024 + (10 * 1024**2 if upload else 0)
        size = 0

        async def bounded_receive():
            nonlocal size
            event = await receive()
            size += len(event.get("body", b""))
            if size > maximum:
                raise HTTPException(413, "请求体过大。")
            return event

        try:
            length = headers.get("content-length", "0")
            if not length.isascii() or not length.isdecimal() or len(length) > 20:
                return await error(400, "INVALID_LENGTH", "请求长度无效。")(scope, receive, send_headers)
            if int(length) > maximum:
                return await error(413, "TOO_LARGE", "请求体过大。")(scope, receive, send_headers)
            await self.app(scope, bounded_receive, send_headers)
        except HTTPException as exc:
            if started:
                raise
            await http_error_response(exc)(scope, receive, send_headers)
        except Exception:
            if started:
                raise
            logging.getLogger(__name__).exception("Request failed: %s", scope["path"])
            await error(500, "INTERNAL_ERROR", "服务暂时无法完成请求。")(scope, receive, send_headers)


def create_app(cfg: AppConfig | None = None, *, start_background: bool = False, clock_fn=None,
               notifier_fn=None, mock: bool = False) -> FastAPI:
    @asynccontextmanager
    async def lifespan(application):
        db = Database(cfg or load_config())
        scheduler = SchedulerService(db, notifier_fn=notifier_fn, clock_fn=clock_fn, mock=mock)
        application.state.db = db
        application.state.scheduler = scheduler
        application.state.rebuilder = scheduler.rebuilder
        application.state.login_limit = routes_public.LoginLimit()
        try:
            db.initialize()
            routes_admin.recover_deletions(db)
            if start_background:
                scheduler.start()
            else:
                scheduler.startup_reconcile()
            yield
        finally:
            try:
                scheduler.stop()
            finally:
                db.close()

    api = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None)
    api.add_middleware(RequestPolicy)

    @api.exception_handler(ApiError)
    async def api_error(request: Request, exc):
        return error(exc.status, exc.code, str(exc), exc.detail)

    @api.exception_handler(RequestValidationError)
    async def invalid(request: Request, exc):
        return error(400, "INVALID_ARGUMENT", "参数格式无效。")

    @api.exception_handler(HTTPException)
    async def http_error(request: Request, exc):
        return http_error_response(exc)

    @api.exception_handler(sqlite3.IntegrityError)
    async def constraint(request: Request, exc):
        return error(409, "CONFLICT", "记录重复或状态已变化。")

    api.include_router(routes_public.router)
    api.include_router(routes_member.router)
    api.include_router(routes_admin.router)
    api.mount("/static", GalleryStaticFiles(directory=STATIC), name="static")

    @api.get("/", include_in_schema=False)
    @api.head("/", include_in_schema=False)
    def index(request: Request):
        path = STATIC / "index.html"
        headers = {"Cache-Control": "no-cache"}
        if request.method == "HEAD":
            headers["Content-Length"] = str(path.stat().st_size)
            return HTMLResponse(headers=headers)
        return HTMLResponse(path.read_bytes(), headers=headers)

    return api


app = create_app(start_background=True)
