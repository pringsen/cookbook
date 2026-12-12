"""The FastAPI app: startup, middleware, error pages and the routers. The pages live in app/routes/, the
helpers they share (templates, render, sign-in, forms, images) in app/web.py."""
import logging
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.sessions import SessionMiddleware

from . import backup, config, google, mcp_server, oauth
from .db import OwnershipError, init_db
from .routes import ROUTERS
from .web import BASE, Redirect, log, render

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

config.ensure_dirs()
for _attempt in range(30):  # the database container may still be starting
    try:
        init_db()
        break
    except Exception as e:  # noqa: BLE001
        log.warning("Database not ready (%s), retrying…", e.__class__.__name__)
        time.sleep(2)
else:
    raise SystemExit("Could not connect to the database. Check DATABASE_URL / POSTGRES_PASSWORD.")



@asynccontextmanager
async def lifespan(_app):
    backup.scheduler.start()   # nightly backups (app/backup.py)
    yield
    backup.scheduler.stop()


app = FastAPI(title="Cookbook", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
app.add_middleware(
    SessionMiddleware, secret_key=config.secret_key(), session_cookie="cookbook_session",
    max_age=60 * 60 * 24 * 60, same_site="lax", https_only=config.SECURE_COOKIES,
)
app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")
app.mount("/media", StaticFiles(directory=config.UPLOAD_DIR), name="media")

for router in ROUTERS:
    app.include_router(router)
app.include_router(oauth.router)
app.include_router(google.router)
app.include_router(mcp_server.router)


# ---------------------------------------------------------------- error pages

@app.exception_handler(Redirect)
async def _redirect_handler(request: Request, exc: Redirect):
    return RedirectResponse(exc.url, status_code=303)


@app.exception_handler(OwnershipError)
async def _ownership_error(request: Request, exc: OwnershipError):
    log.warning("Refused a change across cookbooks on %s: %s", request.url.path, exc)
    return render(request, "error.html", {"code": 404, "message": "That page doesn't exist."}, status=404)


@app.exception_handler(StarletteHTTPException)
async def _http_error(request: Request, exc: StarletteHTTPException):
    msgs = {404: "That page doesn't exist.", 403: "You don't have permission to do that."}
    msg = exc.detail if isinstance(exc.detail, str) and exc.detail not in ("Not Found", "Forbidden") \
        else msgs.get(exc.status_code, "Something went wrong.")
    return render(request, "error.html", {"code": exc.status_code, "message": msg}, status=exc.status_code)


# ---------------------------------------------------------------- CORS for the Claude connector

# Machine endpoints for MCP clients may be called from other origins (e.g. a browser-based MCP client).
# They use bearer tokens, never the session cookie, so allowing any origin does not expose the web app.
CORS_PATHS = ("/mcp", "/oauth/token", "/oauth/register", "/oauth/revoke", "/token", "/register")
CORS_HEADERS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "GET, POST, DELETE, OPTIONS",
    "Access-Control-Allow-Headers": "Authorization, Content-Type, Accept, Mcp-Session-Id, Mcp-Protocol-Version, "
                                    "Last-Event-ID",
    "Access-Control-Expose-Headers": "WWW-Authenticate, Mcp-Session-Id",
    "Access-Control-Max-Age": "86400",
}


@app.middleware("http")
async def _mcp_cors(request: Request, call_next):
    path = request.url.path
    if path not in CORS_PATHS and not path.startswith("/.well-known/"):
        return await call_next(request)
    if request.method == "OPTIONS":
        return Response(status_code=204, headers=CORS_HEADERS)
    response = await call_next(request)
    response.headers.update(CORS_HEADERS)
    return response
