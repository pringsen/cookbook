"""Sign-in for the Claude connector: a small single-household OAuth 2.1 server.

How Claude connects (all standard, so other MCP clients work too):
1. Claude calls /mcp without a token and gets 401 with a link to /.well-known/oauth-protected-resource.
2. That names this app as its own authorization server; Claude reads /.well-known/oauth-authorization-server.
3. Claude registers itself at /oauth/register (Dynamic Client Registration, RFC 7591).
4. You are sent to /oauth/authorize, sign in with your cookbook account if needed, and press Allow.
5. Claude swaps the code for tokens at /oauth/token (PKCE S256 required) and refreshes them there later.

Personal access tokens made in Settings are the fallback without OAuth: send them as
"Authorization: Bearer cbk_…" or add ?token=cbk_… to the connector URL.
Only SHA-256 hashes of codes and tokens are stored, so a database leak does not leak working tokens.
"""
import base64
import hashlib
import json
import secrets
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, unquote, urlencode, urlsplit

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from sqlalchemy import delete, select

from . import config
from .db import ApiToken, OAuthClient, OAuthCode, SessionLocal, User

router = APIRouter()

ACCESS_TTL = timedelta(hours=8)
REFRESH_TTL = timedelta(days=90)
CODE_TTL = timedelta(minutes=10)
SCOPE_READ, SCOPE_WRITE = "cookbook:read", "cookbook:write"
SCOPES = [SCOPE_READ, SCOPE_WRITE]
PERSONAL_PREFIX = "cbk_"


def now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def base_url(request: Request) -> str:
    return config.PUBLIC_URL or str(request.base_url).rstrip("/")


def resource_url(request: Request) -> str:
    return base_url(request) + "/mcp"


def metadata_url(request: Request) -> str:
    return base_url(request) + "/.well-known/oauth-protected-resource/mcp"


def oauth_error(error: str, description: str, status: int = 400) -> JSONResponse:
    return JSONResponse({"error": error, "error_description": description}, status_code=status,
                        headers={"Cache-Control": "no-store"})


def normalize_scope(scope: str) -> str:
    """Known scopes only; asking for nothing means read and write (what Claude does)."""
    asked = [s for s in (scope or "").split() if s in SCOPES]
    if not asked:
        asked = SCOPES[:]
    if SCOPE_WRITE in asked and SCOPE_READ not in asked:
        asked.insert(0, SCOPE_READ)
    return " ".join(s for s in SCOPES if s in asked)


# ---------------------------------------------------------------- tokens

def new_token(db, user_id: int, kind: str, grant: str, scope: str, client_id: str = "", name: str = "",
              ttl: timedelta | None = None) -> str:
    raw = (PERSONAL_PREFIX if kind == "personal" else "") + secrets.token_urlsafe(32)
    db.add(ApiToken(token_hash=digest(raw), kind=kind, grant=grant, scope=scope, client_id=client_id,
                    name=name[:200], hint=raw[-4:], user_id=user_id,
                    expires_at=now() + ttl if ttl else None))
    return raw


def issue_pair(db, user_id: int, client: OAuthClient, scope: str, grant: str) -> dict:
    access = new_token(db, user_id, "access", grant, scope, client.client_id, client.name, ACCESS_TTL)
    refresh = new_token(db, user_id, "refresh", grant, scope, client.client_id, client.name, REFRESH_TTL)
    return {"access_token": access, "token_type": "Bearer", "expires_in": int(ACCESS_TTL.total_seconds()),
            "refresh_token": refresh, "scope": scope}


def authenticate(request: Request) -> tuple[User, ApiToken] | None:
    """The user and token behind a request to /mcp, or None. Accepts a bearer header or ?token=."""
    auth = request.headers.get("authorization", "")
    raw = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
    raw = raw or request.query_params.get("token", "").strip()
    if not raw:
        return None
    with SessionLocal() as db:
        tok = db.scalar(select(ApiToken).where(ApiToken.token_hash == digest(raw)))
        if not tok or tok.kind not in ("access", "personal"):
            return None
        if tok.expires_at and tok.expires_at < now():
            return None
        user = db.get(User, tok.user_id)
        if not user:
            return None
        if not tok.last_used_at or now() - tok.last_used_at > timedelta(minutes=5):
            tok.last_used_at = now()
            db.commit()
        db.expunge_all()
        return user, tok


def cleanup(db) -> None:
    db.execute(delete(OAuthCode).where(OAuthCode.expires_at < now()))
    db.execute(delete(ApiToken).where(ApiToken.expires_at.is_not(None), ApiToken.expires_at < now()))


# ---------------------------------------------------------------- discovery

def protected_resource(request: Request):
    return JSONResponse({
        "resource": resource_url(request),
        "authorization_servers": [base_url(request)],
        "scopes_supported": SCOPES,
        "bearer_methods_supported": ["header"],
        "resource_name": "Cookbook",
    })


router.add_api_route("/.well-known/oauth-protected-resource", protected_resource, methods=["GET"])
router.add_api_route("/.well-known/oauth-protected-resource/mcp", protected_resource, methods=["GET"])


def server_metadata(request: Request):
    b = base_url(request)
    return JSONResponse({
        "issuer": b,
        "authorization_endpoint": b + "/oauth/authorize",
        "token_endpoint": b + "/oauth/token",
        "registration_endpoint": b + "/oauth/register",
        "revocation_endpoint": b + "/oauth/revoke",
        "scopes_supported": SCOPES,
        "response_types_supported": ["code"],
        "response_modes_supported": ["query"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "code_challenge_methods_supported": ["S256"],
        "token_endpoint_auth_methods_supported": ["none", "client_secret_post", "client_secret_basic"],
        "revocation_endpoint_auth_methods_supported": ["none", "client_secret_post", "client_secret_basic"],
    })


router.add_api_route("/.well-known/oauth-authorization-server", server_metadata, methods=["GET"])
router.add_api_route("/.well-known/oauth-authorization-server/mcp", server_metadata, methods=["GET"])


# ---------------------------------------------------------------- registration

def redirect_allowed(uri: str) -> bool:
    try:
        u = urlsplit(uri)
    except ValueError:
        return False
    host = (u.hostname or "").lower()
    if u.fragment or not host:
        return False
    if u.scheme == "http" and host not in ("localhost", "127.0.0.1"):
        return False
    if u.scheme not in ("http", "https"):
        return False
    if "*" in config.MCP_REDIRECT_HOSTS:
        return True
    return any(host == h or host.endswith("." + h) for h in config.MCP_REDIRECT_HOSTS)


async def register(request: Request):
    try:
        body = await request.json()
    except (ValueError, UnicodeDecodeError):
        return oauth_error("invalid_client_metadata", "Send the client metadata as JSON.")
    if not isinstance(body, dict):
        return oauth_error("invalid_client_metadata", "Send the client metadata as a JSON object.")
    uris = body.get("redirect_uris")
    if not isinstance(uris, list) or not uris or not all(isinstance(u, str) for u in uris):
        return oauth_error("invalid_redirect_uri", "redirect_uris is required.")
    bad = [u for u in uris if not redirect_allowed(u)]
    if bad:
        return oauth_error("invalid_redirect_uri",
                           f"Redirect URI not allowed: {bad[0]}. Add its host to MCP_REDIRECT_HOSTS to allow it.")
    method = body.get("token_endpoint_auth_method") or "none"
    if method not in ("none", "client_secret_post", "client_secret_basic"):
        method = "none"
    secret = secrets.token_urlsafe(32) if method != "none" else ""
    client = OAuthClient(client_id="cl_" + secrets.token_urlsafe(18), secret_hash=digest(secret) if secret else "",
                         name=str(body.get("client_name") or "")[:200] or "Unnamed app",
                         redirect_uris=json.dumps(uris[:10]))
    with SessionLocal() as db:
        db.add(client)
        db.commit()
    out = {"client_id": client.client_id, "client_id_issued_at": int(now().timestamp()),
           "client_name": client.name, "redirect_uris": uris[:10], "token_endpoint_auth_method": method,
           "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"],
           "scope": " ".join(SCOPES)}
    if secret:
        out["client_secret"], out["client_secret_expires_at"] = secret, 0
    return JSONResponse(out, status_code=201, headers={"Cache-Control": "no-store"})


router.add_api_route("/oauth/register", register, methods=["POST"])
router.add_api_route("/register", register, methods=["POST"])  # for clients that assume default paths


# ---------------------------------------------------------------- authorize (consent page)

def _client(db, client_id: str) -> OAuthClient | None:
    return db.scalar(select(OAuthClient).where(OAuthClient.client_id == client_id)) if client_id else None


def _check_request(db, p) -> tuple[OAuthClient, str]:
    """Validate the parts that decide where we may redirect to. Errors here are shown, never redirected."""
    client = _client(db, p.get("client_id", ""))
    if not client:
        raise HTTPException(400, "This app is not registered with your cookbook. Remove the connector in "
                                 "Claude and add it again.")
    uris = json.loads(client.redirect_uris or "[]")
    redirect_uri = p.get("redirect_uri") or (uris[0] if len(uris) == 1 else "")
    if redirect_uri not in uris:
        raise HTTPException(400, "The app asked to return to an address it did not register.")
    return client, redirect_uri


def _back(redirect_uri: str, **params) -> RedirectResponse:
    params = {k: v for k, v in params.items() if v}
    sep = "&" if "?" in redirect_uri else "?"
    return RedirectResponse(redirect_uri + sep + urlencode(params), status_code=303)


def authorize_form(request: Request):
    from .main import render  # late import: main includes this router
    p = request.query_params
    with SessionLocal() as db:
        client, redirect_uri = _check_request(db, p)
        state = p.get("state", "")
        if p.get("response_type") != "code":
            return _back(redirect_uri, error="unsupported_response_type", state=state)
        if not p.get("code_challenge") or p.get("code_challenge_method", "plain") != "S256":
            return _back(redirect_uri, error="invalid_request", error_description="PKCE with S256 is required.",
                         state=state)
        uid = request.session.get("uid")
        user = db.get(User, uid) if uid else None
        if user is not None and user.status != "active":
            user = None
        if not user:
            return RedirectResponse("/login?next=" + quote(request.url.path + "?" + request.url.query, safe=""),
                                    status_code=303)
        scope = normalize_scope(p.get("scope", ""))
        return render(request, "oauth_consent.html", {
            "client": client, "host": urlsplit(redirect_uri).hostname, "params": dict(p),
            "redirect_uri": redirect_uri, "wants_write": SCOPE_WRITE in scope}, user=user)


async def authorize_submit(request: Request):
    from .main import read_form
    form = await read_form(request)
    with SessionLocal() as db:
        client, redirect_uri = _check_request(db, form)
        state = str(form.get("state", ""))
        uid = request.session.get("uid")
        user = db.get(User, uid) if uid else None
        if user is not None and user.status != "active":
            user = None
        if not user:
            raise HTTPException(403, "Sign in first.")
        if form.get("decision") != "allow":
            return _back(redirect_uri, error="access_denied", state=state)
        challenge = str(form.get("code_challenge", ""))
        if not challenge or str(form.get("code_challenge_method", "")) != "S256":
            return _back(redirect_uri, error="invalid_request", state=state)
        scope = SCOPE_READ + (" " + SCOPE_WRITE if form.get("allow_write") else "")
        code = secrets.token_urlsafe(32)
        cleanup(db)
        db.add(OAuthCode(code_hash=digest(code), client_id=client.client_id, user_id=user.id,
                         redirect_uri=redirect_uri, challenge=challenge, scope=scope, expires_at=now() + CODE_TTL))
        db.commit()
        return _back(redirect_uri, code=code, state=state)


for path in ("/oauth/authorize", "/authorize"):
    router.add_api_route(path, authorize_form, methods=["GET"])
    router.add_api_route(path, authorize_submit, methods=["POST"])


# ---------------------------------------------------------------- token

def _client_auth(db, request: Request, form) -> OAuthClient | None:
    """Identify the client: client_secret_basic, client_secret_post or a public client_id."""
    cid, secret = str(form.get("client_id", "")), str(form.get("client_secret", ""))
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("basic "):
        try:
            u, _, pw = base64.b64decode(auth[6:]).decode().partition(":")
            cid, secret = unquote(u), unquote(pw)
        except (ValueError, UnicodeDecodeError):
            return None
    client = _client(db, cid)
    if not client:
        return None
    if client.secret_hash and not secrets.compare_digest(client.secret_hash, digest(secret)):
        return None
    return client


async def token(request: Request):
    form = await request.form()
    grant_type = str(form.get("grant_type", ""))
    with SessionLocal() as db:
        client = _client_auth(db, request, form)
        if not client:
            return oauth_error("invalid_client", "Unknown client or wrong client secret.", 401)
        if grant_type == "authorization_code":
            code = db.scalar(select(OAuthCode).where(OAuthCode.code_hash == digest(str(form.get("code", "")))))
            if not code:
                return oauth_error("invalid_grant", "The code is not valid (or was used already).")
            db.delete(code)  # one use only, also when the checks below fail
            db.commit()
            verifier = str(form.get("code_verifier", ""))
            expected = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
            if code.expires_at < now() or code.client_id != client.client_id:
                return oauth_error("invalid_grant", "The code expired or belongs to another app.")
            if str(form.get("redirect_uri") or code.redirect_uri) != code.redirect_uri:
                return oauth_error("invalid_grant", "redirect_uri does not match.")
            if not verifier or not secrets.compare_digest(expected, code.challenge):
                return oauth_error("invalid_grant", "PKCE check failed.")
            out = issue_pair(db, code.user_id, client, code.scope, "g_" + secrets.token_urlsafe(12))
            db.commit()
            return JSONResponse(out, headers={"Cache-Control": "no-store"})
        if grant_type == "refresh_token":
            old = db.scalar(select(ApiToken).where(ApiToken.token_hash == digest(str(form.get("refresh_token", "")))))
            if not old or old.kind != "refresh" or old.client_id != client.client_id or \
                    (old.expires_at and old.expires_at < now()):
                return oauth_error("invalid_grant", "The refresh token is not valid any more. Connect again.")
            # Rotate: the old refresh token and the grant's old access tokens stop working.
            grant, scope, user_id = old.grant, old.scope, old.user_id
            db.execute(delete(ApiToken).where(ApiToken.grant == grant))
            cleanup(db)
            out = issue_pair(db, user_id, client, scope, grant)
            db.commit()
            return JSONResponse(out, headers={"Cache-Control": "no-store"})
        return oauth_error("unsupported_grant_type", "Use authorization_code or refresh_token.")


router.add_api_route("/oauth/token", token, methods=["POST"])
router.add_api_route("/token", token, methods=["POST"])


async def revoke(request: Request):
    """RFC 7009: revoking any token of a connection disconnects the whole connection."""
    form = await request.form()
    with SessionLocal() as db:
        client = _client_auth(db, request, form)
        tok = db.scalar(select(ApiToken).where(ApiToken.token_hash == digest(str(form.get("token", "")))))
        if client and tok and tok.client_id == client.client_id:
            db.execute(delete(ApiToken).where(ApiToken.grant == tok.grant))
            db.commit()
    return Response(status_code=200)


router.add_api_route("/oauth/revoke", revoke, methods=["POST"])
