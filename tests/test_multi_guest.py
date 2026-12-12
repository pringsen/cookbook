"""Cooking calendar: filter by several guests (v1.14). Run on an EMPTY database:
   DATA_DIR=$(mktemp -d) PYTHONPATH=. python test_multi_guest.py      (or DATABASE_URL=postgresql+psycopg://…)"""
import re
from html import unescape
from datetime import date
from fastapi.testclient import TestClient
from app.main import app
from app import auth, guests
from app.db import SessionLocal, User, Recipe, CookLog

with SessionLocal() as db:
    ph = User(username="philipp", display_name="Philipp", password_hash=auth.hash_password("pass-pass"), is_admin=True)
    db.add(ph); db.commit(); PH = ph.id
D = lambda d: date(2026, 11, d)
with SessionLocal(info={"owner_id": PH}) as db:
    r = Recipe(title="Soup", ingredients="1 pumpkin", instructions="Cook.", created_by_id=PH); db.add(r); db.flush()
    for day, g in [(1, "Anna, Tom, Lena"),        # all three
                   (5, "Tom"),                    # some
                   (7, "Anna"), (7, "Tom, Lena"), # all three over two meals of the same day
                   (12, "Annabel"),               # nobody selected (no partial name match)
                   (14, ""),                      # nobody
                   (20, "Anna, Lena")]:           # some
        db.add(CookLog(recipe_id=r.id, cooked_on=D(day), guests=g))
    db.add(CookLog(title="Raclette", cooked_on=date(2025, 12, 31), guests="Oma, Opa"))
    db.commit()

# ---- pure helpers
with SessionLocal(info={"owner_id": PH}) as db:
    logs = db.query(CookLog).all()
sel = ["Anna", "Tom", "Lena"]
st = guests.day_states(logs, sel)
assert st[D(1)].state == "all" and st[D(7)].state == "all", st
assert st[D(5)].state == "some" and st[D(5)].hit == ["Tom"] and st[D(5)].missing == ["Anna", "Lena"]
assert st[D(20)].state == "some" and st[D(20)].hit == ["Anna", "Lena"]
assert st[D(12)].state == "none" and st[D(14)].state == "none"
assert guests.day_states(logs, ["Tom"])[D(5)].state == "all"
assert guests.selection(["Anna, Tom", "tom", "", "Lena"]) == ["Anna", "Tom", "Lena"]
assert guests.initials(["Oma", "Opa", "Anna"]) == {"Oma": "Om", "Opa": "Op", "Anna": "A"}
assert guests.all_label(["Anna"]) == "Served to Anna" and guests.all_label(["A", "B"]) == "Both were served"
assert guests.all_label(["A", "B", "C"]) == "All three were served"
yv = guests.year_view(logs, sel, 2026)
assert yv["n_all"] == 2 and yv["n_some"] == 2 and yv["hit"] == {D(1), D(7)}, yv
assert guests.year_view(logs, "Anna", 2026)["hit"] == {D(1), D(7), D(20)}   # single name still works (guest page)

# ---- pages
c = TestClient(app)
t = re.search(r'name="csrf" value="([^"]+)"', c.get("/login").text).group(1)
assert c.post("/login", data={"csrf": t, "username": "philipp", "password": "pass-pass"}, follow_redirects=False).status_code == 303

h = unescape(c.get("/calendar?month=2026-11&guest=Anna&guest=Tom&guest=Lena").text)
cells = re.findall(r'<div class="calday ([^"]*)">\s*<span class="num">(\d+)</span>', h)
cls = {int(n): k.split() for k, n in cells if "other" not in k}
assert "all" in cls[1] and "all" in cls[7] and "some" in cls[5] and "some" in cls[20], cls
assert "none" in cls[12] and "none" in cls[14] and not {"all", "some", "none"} & set(cls[2]), cls
assert "All three were served</b> · 2 days" in h and "Some of them</b> · 2 days" in h, h[:3000]
assert h.count('class="who"') == 2 and '<span class="off" title="Anna – not there">A</span>' in h
assert 'aria-pressed="true"' in h and h.count('aria-pressed="true"') == 3
# chip links toggle: Tom's chip removes Tom, Oma's chip adds Oma
assert 'href="/calendar?month=2026-11&guest=Anna&guest=Lena" aria-pressed="true" title="Remove Tom"' in h
assert 'href="/calendar?month=2026-11&guest=Anna&guest=Tom&guest=Lena&guest=Oma" aria-pressed="false"' in h
assert "Served to Anna, Tom or Lena" in h and "Guest books:" in h
assert 'href="/calendar?month=2026-10&guest=Anna&guest=Tom&guest=Lena"' in h   # pager keeps the selection
# the list only has meals for the selected people (12th Annabel, 14th nobody are left out)
lst = h[h.index('class="loglist"'):]
lst = lst[:lst.index("</ul>")]
assert lst.count("<li>") == 5, lst

# one guest: old links still work, no "some" days, guest-book link
h1 = unescape(c.get("/calendar?month=2026-11&guest=anna").text)
assert "Served to Anna</b> · 3 days" in h1 and "Some of them" not in h1 and "Everything Anna was ever served" in h1
assert 'class="tag on" href="/calendar?month=2026-11" aria-pressed="true"' in h1   # canonical case, toggles off

# nobody selected: unchanged calendar
h0 = unescape(c.get("/calendar?month=2026-11").text)
assert 'class="tag on" href="/calendar?month=2026-11">Everyone' in h0 and "flegend" not in h0 and 'class="who"' not in h0

# year view
hy = unescape(c.get("/calendar?view=year&year=2026&guest=Anna&guest=Tom&guest=Lena").text)
assert "2 days: all 3 were served" in hy and "2 days: some of them" in hy
assert hy.count('class="a"') >= 2 and hy.count('class="s"') == 2, hy.count('class="s"')
assert "Anna, Tom and Lena in 2026" in hy and 'href="/calendar?month=2026-11&guest=Anna&guest=Tom&guest=Lena"' in hy
# guest page year view still renders with the single-name macro call
hg = unescape(c.get("/guests/Anna?view=year&year=2026").text)
assert "served to Anna" in hg
assert 'href="/calendar?month=2026-11&guest=Anna"' in hg
for mode in ("epaper", "tablet"):
    c.get(f"/display/{mode}?next=/")
    assert c.get("/calendar?month=2026-11&guest=Anna&guest=Tom").status_code == 200
print("multi-guest calendar: all good")
