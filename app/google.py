"""Sign in with Google (OpenID Connect, authorization code flow with PKCE).

Turned on by setting GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET. Who may sign in:
- anyone who linked their Google account to their cookbook account (Settings › Your account),
- the addresses in GOOGLE_ALLOWED_EMAILS. "anna@gmail.com=anna" links that address to the existing user
  "anna" on first sign-in; a bare address (or "@example.com" for a whole domain) gets a new account, and
- everyone else depending on the admin's "Who can join" setting (signup_mode): "closed" turns them away,
  "approval" (default) makes a waiting account the admin approves or declines in Settings, "open" lets them
  straight in. New people get AI features only if signup_ai is on, and at most signup_max active people
  are let in without approval.

The flow is written for more than sign-in: start() takes extra scopes and an "offline" flag, uses incremental
authorization, and the callback keeps the granted scopes (and a refresh token when Google sends one) on the
user. A later feature such as syncing the shopping list with Google Tasks only has to call
start(request, "link", scopes=[TASKS_SCOPE], offline=True) and read the stored refresh token.
"""
import base64
import hashlib
import json
import logging
import re
import secrets
import time
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import func, select

from . import config
from .db import SessionLocal, User, get_setting, set_setting

log = logging.getLogger("cookbook.google")
router = APIRouter()

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
ISSUERS = ("https://accounts.google.com", "accounts.google.com")
LOGIN_SCOPES = ["openid", "email", "profile"]
TASKS_SCOPE = "https://www.googleapis.com/auth/tasks"  # not requested yet; for a future shopping-list sync
FLOW_TTL = 10 * 60
SIGNUP_MODES = ("closed", "approval", "open")
MAX_PENDING = 25  # more waiting requests than this and new ones are turned away (keeps strangers from piling up)


def signup_settings(db) -> dict:
    mode = get_setting(db, "signup_mode", "approval")
    try:
        limit = max(0, int(get_setting(db, "signup_max", "10")))
    except ValueError:
        limit = 10
    return {"mode": mode if mode in SIGNUP_MODES else "approval", "ai": get_setting(db, "signup_ai") == "1",
            "max": limit}


def pending_count() -> int:
    with SessionLocal() as db:
        return db.scalar(select(func.count(User.id)).where(User.status == "pending")) or 0


def admin_name(db) -> str:
    admin = db.scalar(select(User).where(User.is_admin, User.status == "active").order_by(User.id))
    return admin.name if admin else "the admin"


def enabled() -> bool:
    return bool(config.GOOGLE_CLIENT_ID and config.GOOGLE_CLIENT_SECRET)


def redirect_uri(request: Request) -> str:
    from .oauth import base_url
    return base_url(request) + "/auth/google/callback"


def allowed_entry(email: str) -> tuple[bool, str]:
    """(allowed, username to link to or "") for an address, from GOOGLE_ALLOWED_EMAILS."""
    email = email.lower()
    domain = "@" + email.rsplit("@", 1)[-1]
    for entry, username in config.GOOGLE_ALLOWED_EMAILS:
        if entry == email or entry == domain:
            return True, username
    return False, ""


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def start(request: Request, purpose: str, next_url: str = "/", scopes: list[str] | None = None,
          offline: bool = False) -> RedirectResponse:
    """Send the browser to Google. purpose: "login" (sign in / first setup) or "link" (signed-in user)."""
    if not enabled():
        raise HTTPException(404, "Sign in with Google is not set up.")
    state, nonce, verifier = secrets.token_urlsafe(24), secrets.token_urlsafe(24), secrets.token_urlsafe(48)
    request.session["google_flow"] = {"state": state, "nonce": nonce, "verifier": verifier, "purpose": purpose,
                                      "next": safe_next(next_url), "at": int(time.time())}
    params = {
        "client_id": config.GOOGLE_CLIENT_ID, "redirect_uri": redirect_uri(request), "response_type": "code",
        "scope": " ".join(dict.fromkeys(LOGIN_SCOPES + (scopes or []))), "state": state, "nonce": nonce,
        "code_challenge": _b64url(hashlib.sha256(verifier.encode()).digest()), "code_challenge_method": "S256",
        "include_granted_scopes": "true", "prompt": "select_account",
    }
    if offline:
        params.update(access_type="offline", prompt="consent select_account")
    return RedirectResponse(AUTH_URL + "?" + urlencode(params), status_code=303)


def safe_next(url: str) -> str:
    url = str(url or "/")
    return url if url.startswith("/") and not url.startswith("//") and "\\" not in url else "/"


def _claims(id_token: str) -> dict:
    # The ID token comes straight from Google's token endpoint over TLS in exchange for our client secret,
    # so (per OpenID Connect Core 3.1.3.7) its signature need not be checked; issuer, audience, expiry
    # and nonce still are.
    try:
        payload = id_token.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except (IndexError, ValueError):
        return {}


def exchange(request: Request, code: str, verifier: str) -> dict:
    """Swap the code for tokens. Separate so tests can replace it."""
    r = httpx.post(TOKEN_URL, timeout=15, data={
        "code": code, "client_id": config.GOOGLE_CLIENT_ID, "client_secret": config.GOOGLE_CLIENT_SECRET,
        "redirect_uri": redirect_uri(request), "grant_type": "authorization_code", "code_verifier": verifier})
    if r.status_code != 200:
        log.warning("Google token exchange failed: %s %s", r.status_code, r.text[:300])
        return {}
    return r.json()


def _username_for(db, email: str) -> str:
    base = re.sub(r"[^a-z0-9._-]", "", email.split("@")[0].lower())[:60] or "cook"
    name, n = base, 1
    while db.scalar(select(User).where(User.username == name)):
        n += 1
        name = f"{base}{n}"
    return name


@router.get("/auth/google")
def google_login(request: Request, next: str = "/"):
    return start(request, "login", next)


@router.get("/auth/google/callback")
def google_callback(request: Request):
    from .main import flash, go
    flow = request.session.pop("google_flow", None) or {}
    p = request.query_params
    fail_to = "/settings" if flow.get("purpose") == "link" else "/login?next=" + flow.get("next", "/")
    if not flow or not p.get("state") or not secrets.compare_digest(p.get("state", ""), flow.get("state", "")) \
            or time.time() - flow.get("at", 0) > FLOW_TTL:
        flash(request, "That Google sign-in expired. Please try again.", "error")
        return go("/login")
    if p.get("error") or not p.get("code"):
        if p.get("error") != "access_denied":
            log.warning("Google sign-in error: %s", p.get("error"))
        flash(request, "Google sign-in was cancelled.", "error")
        return go(fail_to)
    tokens = exchange(request, p["code"], flow["verifier"])
    c = _claims(tokens.get("id_token", ""))
    if not c or c.get("iss") not in ISSUERS or c.get("aud") != config.GOOGLE_CLIENT_ID \
            or int(c.get("exp", 0)) < time.time() - 60 or c.get("nonce") != flow["nonce"] or not c.get("sub"):
        flash(request, "Google sign-in did not work. Please try again.", "error")
        return go(fail_to)
    email = str(c.get("email", "")).lower()
    if not email or not c.get("email_verified"):
        flash(request, "Your Google account has no verified email address.", "error")
        return go(fail_to)
    sub = str(c["sub"])
    granted = " ".join(sorted(set(tokens.get("scope", "").split()))) or " ".join(LOGIN_SCOPES)

    with SessionLocal() as db:
        linked = db.scalar(select(User).where(User.google_sub == sub))
        if flow["purpose"] == "link":
            user = db.get(User, request.session.get("uid") or 0)
            if not user:
                return go("/login")
            if linked and linked.id != user.id:
                flash(request, f"{email} is already linked to {linked.name}.", "error")
                return go("/settings#account")
            target = user
        elif linked:
            target = linked
        else:
            ok, username = allowed_entry(email)
            first_run = not db.scalar(select(func.count(User.id)))
            status = "active"
            if not ok and not first_run:
                rules = signup_settings(db)
                active = db.scalar(select(func.count(User.id)).where(User.status == "active"))
                if rules["mode"] == "closed":
                    log.info("Google sign-in refused for %s (sign-up closed)", email)
                    flash(request, f"{email} may not sign in here. Ask your admin to add it, or sign in with your "
                                   "password and link Google in Settings.", "error")
                    return go("/login")
                if rules["mode"] == "approval" or (rules["max"] and active >= rules["max"]):
                    if pending_count() >= MAX_PENDING:
                        log.warning("Google sign-up refused for %s: %d requests already waiting", email, MAX_PENDING)
                        flash(request, "This cookbook isn't taking new requests right now. Please try again later.",
                              "error")
                        return go("/login")
                    status = "pending"
            elif not ok:
                log.info("Google sign-in refused for %s (not in GOOGLE_ALLOWED_EMAILS)", email)
                flash(request, f"{email} may not sign in here. Ask your admin to add it, or sign in with your "
                               "password and link Google in Settings.", "error")
                return go("/setup")
            target = db.scalar(select(User).where(User.username == username)) if username else None
            if target and target.google_sub:
                flash(request, f"{target.name} already has another Google account linked.", "error")
                return go("/login")
            if not target:
                target = User(username=username or _username_for(db, email),
                              display_name=str(c.get("given_name") or c.get("name") or "")[:120],
                              password_hash="", is_admin=first_run, status=status,
                              ai_allowed=bool(ok or first_run or signup_settings(db)["ai"]))
                db.add(target)
                log.info("Google sign-up: %s (%s), %s", target.username, email, status)
                if status == "active":
                    flash(request, f"Welcome, {target.name}! This is your own cookbook.")
        target.google_sub, target.google_email, target.google_scopes = sub, email, granted
        if tokens.get("refresh_token"):
            target.google_refresh_token = tokens["refresh_token"]
        db.commit()
        if flow["purpose"] == "link":
            flash(request, f"Google account {email} linked. You can now sign in with Google.")
            return go("/settings#account")
        if target.status != "active":
            request.session.pop("uid", None)
            request.session["waiting_uid"] = target.id
            return go("/auth/google/waiting")
        request.session.pop("waiting_uid", None)
        request.session["uid"] = target.id
    return go(flow.get("next") or "/")


@router.post("/settings/google/unlink")
async def google_unlink(request: Request):
    from .main import current_user, flash, go, read_form
    await read_form(request)
    with SessionLocal() as db:
        user = current_user(request, db)
        if not user.password_hash:
            flash(request, "Set a password first, otherwise you could not sign in any more.", "error")
            return go("/settings#account")
        user.google_sub = user.google_email = user.google_scopes = user.google_refresh_token = None
        db.commit()
    flash(request, "Google account unlinked.")
    return go("/settings#account")


@router.post("/settings/google/link")
async def google_link(request: Request):
    from .main import current_user, read_form
    await read_form(request)
    with SessionLocal() as db:
        current_user(request, db)
    return start(request, "link", "/settings#account")


@router.get("/auth/google/waiting")
def google_waiting(request: Request):
    from .main import go, render
    with SessionLocal() as db:
        who = db.get(User, request.session.get("waiting_uid") or 0)
        if who is None:
            request.session.pop("waiting_uid", None)
            return go("/login")
        if who.status == "active":
            request.session.pop("waiting_uid", None)
            return go("/auth/google")
        return render(request, "waiting.html", {"who": who, "admin": admin_name(db), "hide_nav": True})


def _admin(request: Request, db) -> User:
    from .main import current_user
    user = current_user(request, db)
    if not user.is_admin:
        raise HTTPException(403, "Only an admin can do that.")
    return user


@router.post("/settings/signup")
async def signup_save(request: Request):
    from .main import flash, go, read_form
    form = await read_form(request)
    with SessionLocal() as db:
        _admin(request, db)
        mode = str(form.get("mode", ""))
        if mode in SIGNUP_MODES:
            set_setting(db, "signup_mode", mode)
        set_setting(db, "signup_ai", "1" if form.get("ai") else "0")
        try:
            set_setting(db, "signup_max", str(max(0, min(1000, int(str(form.get("max", "")).strip() or "0")))))
        except ValueError:
            pass
        db.commit()
    flash(request, "Saved who can join.")
    return go("/settings#signup")


@router.post("/settings/signup/{uid}/{action}")
async def signup_decide(request: Request, uid: int, action: str):
    from .main import flash, go, read_form
    await read_form(request)
    with SessionLocal() as db:
        _admin(request, db)
        who = db.get(User, uid)
        if who is None or who.status == "active" or action not in ("approve", "decline", "delete"):
            return go("/settings#signup")
        name = who.name
        if action == "approve":
            who.status = "active"
            flash(request, f"{name} can now sign in with Google.")
        elif action == "decline":
            who.status = "declined"
            flash(request, f"Declined {name}. They see that their request wasn't approved.")
        else:
            db.delete(who)  # a waiting or declined account has no cookbook yet
            flash(request, f"Removed the request from {name}. They can ask again.")
        db.commit()
    return go("/settings#signup")


@router.post("/settings/people/{uid}/ai")
async def person_ai(request: Request, uid: int):
    from .main import flash, go, read_form
    form = await read_form(request)
    with SessionLocal() as db:
        _admin(request, db)
        who = db.get(User, uid)
        if who is not None:
            who.ai_allowed = form.get("on") == "1"
            db.commit()
            flash(request, f"AI features {'on' if who.ai_allowed else 'off'} for {who.name}.")
    return go("/settings#people")
