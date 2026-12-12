"""Google sign-up modes: approval (waiting page, admin approves/declines), open, closed, limits.
# env: GOOGLE_CLIENT_ID=test-client GOOGLE_CLIENT_SECRET=test-secret
"""

from fastapi.testclient import TestClient
from sqlalchemy import func, select

from _google import csrf, google_round  # noqa: F401
from app import config, google  # noqa: F401
from app.main import app
from app.db import Recipe, SessionLocal, User
c = TestClient(app)
t = csrf(c, "/setup")
c.post("/setup", data={"csrf": t, "username": "philipp", "display_name": "Philipp", "password": "pass-pass"})
admin = c
# default mode is approval; login page says so
anon = TestClient(app)
lp = anon.get("/login").text
assert "Continue with Google" in lp and "Philipp approves new people" in lp and "Sign in with a username and password" in lp
# stranger -> pending -> waiting page, not signed in
r = google_round(anon, "/auth/google", "max.huber@gmail.com", "sub-max")
assert r.headers["location"] == "/auth/google/waiting", r.headers
w = anon.get("/auth/google/waiting").text
assert "Thanks, Gee" in w and "is with <b>Philipp</b>" in w and "max.huber@gmail.com" in w
assert anon.get("/", follow_redirects=False).headers["location"].startswith("/login")
assert anon.get("/settings", follow_redirects=False).status_code == 303
# signing in again: still waiting, no duplicate
r = google_round(anon, "/auth/google", "max.huber@gmail.com", "sub-max")
assert r.headers["location"] == "/auth/google/waiting"
with SessionLocal() as db:
    assert db.scalar(select(func.count(User.id)).where(User.google_sub == "sub-max")) == 1
    mx = db.scalar(select(User).where(User.google_sub == "sub-max"))
    assert mx.status == "pending" and not mx.ai_allowed and mx.password_hash == "" and not mx.is_admin
    mid = mx.id
# admin sees badge + request
s = admin.get("/settings").text
assert 'class="badge">1<' in s and "Waiting for you · 1" in s and "max.huber@gmail.com" in s
assert "@max.huber" not in s.split('id="people"')[1].split("</section>")[0]  # not in People yet
# a non-admin can't approve
# approve
t = csrf(admin, "/settings")
admin.post(f"/settings/signup/{mid}/approve", data={"csrf": t})
with SessionLocal() as db: assert db.get(User, mid).status == "active"
assert 'class="badge"' not in admin.get("/settings").text
# waiting page now forwards to Google; sign in works -> welcome page with photo card disabled (AI off)
assert anon.get("/auth/google/waiting", follow_redirects=False).headers["location"] == "/auth/google"
r = google_round(anon, "/auth/google", "max.huber@gmail.com", "sub-max")
assert r.headers["location"] == "/"
h = anon.get("/").text
assert "Your cookbook, Gee" in h and "Ask Philipp to turn on AI features" in h
assert "aren't turned on for you" in anon.get("/import?tab=photo").text
# pending user can't approve others (non-admin) -> 403
t2 = csrf(anon, "/settings")
assert anon.post(f"/settings/signup/{mid}/approve", data={"csrf": t2}).status_code == 403
assert anon.post("/settings/signup", data={"csrf": t2, "mode": "open"}).status_code == 403
# admin turns AI on for Max
admin.post(f"/settings/people/{mid}/ai", data={"csrf": t, "on": "1"})
assert "Ask Philipp to turn on AI" not in anon.get("/").text
# decline flow
r = google_round(TestClient(app), "/auth/google", "spam@gmail.com", "sub-spam")
with SessionLocal() as db: sid = db.scalar(select(User).where(User.google_sub == "sub-spam")).id
admin.post(f"/settings/signup/{sid}/decline", data={"csrf": t})
sp = TestClient(app)
r = google_round(sp, "/auth/google", "spam@gmail.com", "sub-spam")
assert r.headers["location"] == "/auth/google/waiting" and "didn't approve" in sp.get("/auth/google/waiting").text
assert "Declined · 1" in admin.get("/settings").text
admin.post(f"/settings/signup/{sid}/delete", data={"csrf": t})
with SessionLocal() as db: assert db.get(User, sid) is None
# open mode: straight in, AI off by default; limit -> pending when full
admin.post("/settings/signup", data={"csrf": t, "mode": "open", "max": "3"})
assert "right away" in TestClient(app).get("/login").text
o = TestClient(app)
r = google_round(o, "/auth/google", "lena@gmail.com", "sub-lena")   # 3rd active person -> in
assert r.headers["location"] == "/", r.headers
assert "Your cookbook, Gee" in o.get("/").text
o2 = TestClient(app)
r = google_round(o2, "/auth/google", "ben@gmail.com", "sub-ben")    # would be 4th -> waits
assert r.headers["location"] == "/auth/google/waiting"
# open mode with AI for new people
admin.post("/settings/signup", data={"csrf": t, "mode": "open", "max": "0", "ai": "1"})
o3 = TestClient(app)
google_round(o3, "/auth/google", "cleo@gmail.com", "sub-cleo")
with SessionLocal() as db: assert db.scalar(select(User).where(User.google_sub == "sub-cleo")).ai_allowed
# closed mode: refused, no account
admin.post("/settings/signup", data={"csrf": t, "mode": "closed"})
r = google_round(TestClient(app), "/auth/google", "dora@gmail.com", "sub-dora")
assert r.headers["location"] == "/login"
with SessionLocal() as db: assert not db.scalar(select(User).where(User.google_sub == "sub-dora"))
assert "New here?" not in TestClient(app).get("/login").text
# pending request cap
from app import google as gmod
admin.post("/settings/signup", data={"csrf": t, "mode": "approval"})
gmod.MAX_PENDING = 2  # ben is already waiting
google_round(TestClient(app), "/auth/google", "e1@gmail.com", "sub-e1")
r = google_round(TestClient(app), "/auth/google", "e2@gmail.com", "sub-e2")
assert r.headers["location"] == "/login"
# wrong password keeps the password form open
lr = TestClient(app); tt = csrf(lr, "/login")
r = lr.post("/login", data={"csrf": tt, "username": "philipp", "password": "nope"}, follow_redirects=False)
assert "password=1" in r.headers["location"] and 'class="pwlogin" open' in lr.get(r.headers["location"]).text
# Max's cookbook is separate from Philipp's
with SessionLocal() as db:
    bind_owner = __import__("app.db", fromlist=["bind_owner"]).bind_owner
    bind_owner(db, mid); assert db.scalar(select(func.count(Recipe.id))) == 0
print("ALL SIGNUP TESTS PASSED")
