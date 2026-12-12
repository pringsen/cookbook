"""Sign in with Google: first-run setup, linking, refusals, open-redirect guard, connector OAuth via Google.
# env: GOOGLE_CLIENT_ID=test-client GOOGLE_CLIENT_SECRET=test-secret
"""
import base64
import hashlib
import re
import secrets
from urllib.parse import parse_qs, quote, urlsplit

from fastapi.testclient import TestClient
from sqlalchemy import select

from _google import csrf, google_round, NEXT_CLAIMS  # noqa: F401
from app import config, google  # noqa: F401
from app.db import SessionLocal, User  # noqa: F401
from app.main import app

c = TestClient(app)
# first-run: setup page shows Google button; refused for unknown account
assert "Set up with Google" in c.get("/setup").text
r = google_round(c, "/auth/google", "stranger@gmail.com", "s0")
assert r.headers["location"] == "/setup"
# password setup still works
t = csrf(c, "/setup")
assert c.post("/setup", data={"csrf": t, "username": "philipp", "password": "pass-pass"}, follow_redirects=False).status_code == 303
c.cookies.clear()
# login page has the button; password login works
assert "Continue with Google" in c.get("/login").text
t = csrf(c, "/login")
assert c.post("/login", data={"csrf": t, "username": "philipp", "password": "pass-pass"}, follow_redirects=False).headers["location"] == "/"
from app.db import set_setting
with SessionLocal() as db: set_setting(db, "signup_mode", "closed"); db.commit()
c.cookies.clear()
# allowed address with =philipp links the existing admin
r = google_round(c, "/auth/google?next=/planner", "philipp@gmail.com", "sub-philipp")
assert r.headers["location"] == "/planner", r.headers
assert "Settings" in c.get("/settings").text and "philipp@gmail.com" in c.get("/settings").text
with SessionLocal() as db:
    u = db.scalar(select(User).where(User.username == "philipp"))
    assert u.google_sub == "sub-philipp" and u.is_admin and u.google_scopes
c.cookies.clear()
# bad state, wrong nonce, wrong aud, unverified email -> refused
def badstate(cl): pass
def badnonce(cl): cl["nonce"] = "x"
def badaud(cl): cl["aud"] = "other"
def unverified(cl): cl["email_verified"] = False
for tm in (badstate, badnonce, badaud, unverified):
    r = google_round(c, "/auth/google", "philipp@gmail.com", "sub-philipp", tamper=tm)
    assert r.headers["location"].startswith("/login"), (tm.__name__, r.headers)
    assert c.get("/", follow_redirects=False).headers["location"].startswith("/login"), tm.__name__
# not allowed
r = google_round(c, "/auth/google", "stranger@gmail.com", "s1")
assert r.headers["location"] == "/login"
# domain entry creates a new non-admin user, without a password
r = google_round(c, "/auth/google", "anna.b@family.example", "sub-anna")
assert r.headers["location"] == "/"
with SessionLocal() as db:
    a = db.scalar(select(User).where(User.google_sub == "sub-anna"))
    assert a.username == "anna.b" and not a.is_admin and a.password_hash == "" and a.display_name == "Gee"
s = c.get("/settings").text
assert "Set password" in s and "disabled" in s
t = csrf(c, "/settings")
# cannot unlink without password; set a password; then unlink
c.post("/settings/google/unlink", data={"csrf": t})
with SessionLocal() as db: assert db.scalar(select(User).where(User.username == "anna.b")).google_sub
c.post("/settings/password", data={"csrf": t, "new": "anna-anna"})
c.post("/settings/google/unlink", data={"csrf": t})
with SessionLocal() as db: assert not db.scalar(select(User).where(User.username == "anna.b")).google_sub
# link again from settings (any Google account, even one not on the list)
r = google_round(c, "/settings/google/link", "anna.private@gmail.com", "sub-anna2", method="post", data={"csrf": t})
assert r.headers["location"] == "/settings#account", r.headers
# cannot link an account that belongs to someone else
r = google_round(c, "/settings/google/link", "philipp@gmail.com", "sub-philipp", method="post", data={"csrf": t})
with SessionLocal() as db: assert db.scalar(select(User).where(User.username == "anna.b")).google_sub == "sub-anna2"
c.cookies.clear()
# linked (unlisted) account can sign in
r = google_round(c, "/auth/google", "anna.private@gmail.com", "sub-anna2")
assert r.headers["location"] == "/"
c.cookies.clear()
# open redirect guard
r = google_round(c, "/auth/google?next=//evil.com", "anna.private@gmail.com", "sub-anna2")
assert r.headers["location"] == "/"
c.cookies.clear()

# Claude connector OAuth still works through Google sign-in
reg = c.post("/oauth/register", json={"client_name": "Claude", "redirect_uris": ["https://claude.ai/api/mcp/auth_callback"]}).json()
ver = secrets.token_urlsafe(40); ch = base64.urlsafe_b64encode(hashlib.sha256(ver.encode()).digest()).rstrip(b"=").decode()
auth = "/oauth/authorize?" + "&".join(f"{k}={quote(v, safe='')}" for k, v in dict(response_type="code", client_id=reg["client_id"],
    redirect_uri="https://claude.ai/api/mcp/auth_callback", code_challenge=ch, code_challenge_method="S256", state="st", scope="cookbook:read cookbook:write").items())
r = c.get(auth, follow_redirects=False)
loc = r.headers["location"]; assert loc.startswith("/login?next=")
nxt = parse_qs(urlsplit(loc).query)["next"][0]
r = google_round(c, "/auth/google?next=" + quote(nxt, safe=""), "philipp@gmail.com", "sub-philipp")
assert r.headers["location"] == auth, (r.headers["location"], auth)
page = c.get(auth)
assert page.status_code == 200 and "Allow" in page.text
t = re.search(r'name="csrf" value="([^"]+)"', page.text).group(1)
form = {k: v[0] for k, v in parse_qs(urlsplit(auth).query).items()}
form.update(csrf=t, decision="allow", allow_write="1")
r = c.post("/oauth/authorize", data=form, follow_redirects=False)
code = parse_qs(urlsplit(r.headers["location"]).query)["code"][0]
tok = c.post("/oauth/token", data={"grant_type": "authorization_code", "code": code, "client_id": reg["client_id"],
    "redirect_uri": "https://claude.ai/api/mcp/auth_callback", "code_verifier": ver}).json()
assert tok.get("access_token"), tok
r = c.post("/mcp", headers={"Authorization": "Bearer " + tok["access_token"], "Accept": "application/json, text/event-stream"},
           json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
assert r.status_code == 200 and "search_recipes" in r.text
print("ALL GOOGLE TESTS PASSED")
