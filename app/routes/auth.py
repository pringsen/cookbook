from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import func, select

from .. import google
from ..auth import hash_password, verify_password
from ..db import User
from ..web import db_session, flash, go, read_form, render

router = APIRouter()


@router.get("/healthz")
def healthz():
    return {"ok": True}


@router.get("/setup", response_class=HTMLResponse)
def setup_form(request: Request):
    with db_session() as db:
        if db.scalar(select(func.count(User.id))):
            return go("/login")
    return render(request, "setup.html")


@router.post("/setup")
async def setup_submit(request: Request):
    form = await read_form(request)
    with db_session() as db:
        if db.scalar(select(func.count(User.id))):
            return go("/login")
        username = str(form.get("username", "")).strip().lower()
        pw = str(form.get("password", ""))
        if not username or len(pw) < 8:
            flash(request, "Choose a username and a password with at least 8 characters.", "error")
            return go("/setup")
        u = User(username=username, display_name=str(form.get("display_name", "")).strip(),
                 password_hash=hash_password(pw), is_admin=True)
        db.add(u)
        db.commit()
        request.session["uid"] = u.id
    flash(request, "Welcome! Your cookbook is ready.")
    return go("/")


@router.get("/login", response_class=HTMLResponse)
def login_form(request: Request, next: str = "/"):
    with db_session() as db:
        if not db.scalar(select(func.count(User.id))):
            return go("/setup")
        signup = google.signup_settings(db)["mode"] if google.enabled() else "closed"
        admin = google.admin_name(db)
    return render(request, "login.html", {"next": next, "signup_mode": signup, "admin_name": admin,
                                          "show_password": request.query_params.get("password") == "1"})


@router.post("/login")
async def login_submit(request: Request):
    form = await read_form(request)
    nxt = str(form.get("next") or "/")
    if not nxt.startswith("/") or nxt.startswith("//"):
        nxt = "/"
    username = str(form.get("username", "")).strip().lower()
    ip = request.client.host if request.client else "?"
    if login_blocked(ip, username):
        flash(request, "Too many wrong passwords. Wait 15 minutes and try again.", "error")
        return go("/login?password=1&next=" + quote(nxt, safe=""))
    with db_session() as db:
        u = db.scalar(select(User).where(User.username == username))
        if not u or u.status != "active" or not verify_password(str(form.get("password", "")), u.password_hash):
            login_failed(ip, username)
            flash(request, "Wrong username or password.", "error")
            return go("/login?password=1&next=" + quote(nxt, safe=""))
        request.session["uid"] = u.id
    return go(nxt)


# Wrong passwords per address and per username in the last 15 minutes. Matters once the app is reachable
# from the internet (Claude connector). In memory: a restart resets it.


_FAILS: dict[str, list[float]] = {}


FAIL_WINDOW, FAIL_LIMIT_IP, FAIL_LIMIT_USER = 15 * 60, 10, 30


def _recent(key: str) -> list[float]:
    import time
    cutoff = time.time() - FAIL_WINDOW
    hits = [t for t in _FAILS.get(key, []) if t > cutoff]
    if hits:
        _FAILS[key] = hits
    else:
        _FAILS.pop(key, None)
    return hits


def login_blocked(ip: str, username: str) -> bool:
    return len(_recent("ip:" + ip)) >= FAIL_LIMIT_IP or len(_recent("user:" + username)) >= FAIL_LIMIT_USER


def login_failed(ip: str, username: str) -> None:
    import time
    for key in ("ip:" + ip, "user:" + username):
        _FAILS.setdefault(key, []).append(time.time())


@router.post("/logout")
async def logout(request: Request):
    await read_form(request)
    request.session.clear()
    return go("/login")
