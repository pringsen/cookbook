"""Bake log for bread recipes (v1.18). Runs on its own empty database:
   PYTHONPATH=. python tests/test_bake_log.py      (or with pytest)"""
import io
import os
import re
import tempfile

if "DATABASE_URL" not in os.environ:
    os.environ["DATA_DIR"] = tempfile.mkdtemp()
    os.makedirs(os.path.join(os.environ["DATA_DIR"], "uploads"), exist_ok=True)

from fastapi.testclient import TestClient  # noqa: E402
from PIL import Image  # noqa: E402
from sqlalchemy import select  # noqa: E402

from app import bakelog, bread, config  # noqa: E402
from app.db import CookLog, Recipe, RecipeVersion, SessionLocal, User, init_db  # noqa: E402
from app.main import app  # noqa: E402
from app import auth  # noqa: E402


def csrf(c, path):
    return re.search(r'name="csrf" value="([^"]+)"', c.get(path).text).group(1)


def jpeg() -> bytes:
    b = io.BytesIO()
    Image.new("RGB", (40, 30), (230, 210, 170)).save(b, "JPEG")
    return b.getvalue()


def test_units():
    assert bakelog.num("74 %") == 74 and bakelog.num("25,5") == 25.5 and bakelog.num("") is None
    assert bakelog.num("warm") is None
    assert bakelog.fmt("hydration", 74.0) == "74 %" and bakelog.fmt("dough", 25.5) == "25.5 °C"
    assert bakelog.fmt("bulk", "4 h 45") == "4 h 45" and bakelog.fmt("room", None) == ""
    spec = bread.default_spec()   # water 70 %
    assert bakelog.set_hydration(spec, 74, 70) and spec["others"][0]["pct"] == 74
    assert round(bread.compute(spec).hydration, 1) == 74
    assert not bakelog.set_hydration({"others": [{"name": "Salt", "pct": 2, "liquid": False}]}, 74, 70)


def test_bake_log():
    init_db()
    with SessionLocal() as db:
        ph = User(username="baker", display_name="Philipp", password_hash=auth.hash_password("pass-pass"),
                  is_admin=True)
        an = User(username="anna2", display_name="Anna", password_hash=auth.hash_password("pass-pass"))
        db.add_all([ph, an])
        db.commit()
        PH, AN = ph.id, an.id
    with SessionLocal(info={"owner_id": PH}) as db:
        spec = bread.default_spec()
        spec["others"][0]["pct"] = 72        # 72 % hydration
        loaf = Recipe(title="Sourdough loaf", kind="bread", bread=bread.dump(spec), servings=2,
                      ingredients=bread.ingredients_text(bread.compute(spec)), instructions="Mix.\nBake.",
                      created_by_id=PH)
        soup = Recipe(title="Soup", ingredients="1 l water", instructions="Cook.", created_by_id=PH)
        db.add_all([loaf, soup])
        db.commit()
        LOAF, SOUP = loaf.id, soup.id

    c = TestClient(app)
    c.post("/login", data={"username": "baker", "password": "pass-pass", "csrf": csrf(c, "/login")})
    page = c.get(f"/recipes/{LOAF}").text
    assert 'id="bakelog"' in page and "Nothing logged yet" in page
    assert 'name="hydration" inputmode="decimal" value="72"' in page          # from the recipe
    assert 'id="bakelog"' not in c.get(f"/recipes/{SOUP}").text               # only breads
    tok = csrf(c, f"/recipes/{LOAF}")
    assert c.post(f"/recipes/{SOUP}/bakes", data={"csrf": tok}, follow_redirects=False).status_code == 400

    def bake(day, hyd, rating, notes="", photo=False, **more):
        data = {"csrf": tok, "cooked_on": day, "hydration": hyd, "levain": "20", "rating": str(rating),
                "notes": notes, "oven": "250 → 230 °C · 45 min", **more}
        files = {"photo": ("crumb.jpg", jpeg(), "image/jpeg")} if photo else None
        r = c.post(f"/recipes/{LOAF}/bakes", data=data, files=files, follow_redirects=False)
        assert r.status_code == 303, r.text

    bake("2026-11-01", "70", 3, "Tight crumb.", room="21", dough="24", bulk="5 h 30", rise="+40 %")
    bake("2026-11-15", "72 %", 4, room="22", dough="25", bulk="5 h", rise="+50 %", photo=True)
    bake("2026-11-29", "74", 5, "Open and glossy.", room="23", dough="26", bulk="4 h 45", rise="+60 %", photo=True)
    bake("2026-12-06", "76", 3, "Too slack.", room="23", dough="26", bulk="4 h 30", rise="+70 %")

    with SessionLocal(info={"owner_id": PH}) as db:
        logs = db.scalars(select(CookLog).where(CookLog.recipe_id == LOAF).order_by(CookLog.cooked_on)).all()
        assert len(logs) == 4                                   # every bake is in the cooking calendar too
        assert bakelog.load(logs[1].bake)["hydration"] == 72 and logs[1].photo
        assert (config.UPLOAD_DIR / logs[1].photo).is_file()
        ids = [l.id for l in logs]
        photo2 = logs[1].photo
        es = bakelog.entries(logs)
        assert [e.log.id for e in es] == ids[::-1]
        assert es[0].changed == {"hydration", "bulk", "rise"}   # 06 Dec vs 29 Nov
        assert es[-1].changed == set() and [e.best for e in es] == [False, True, False, False]

    page = c.get(f"/recipes/{LOAF}").text
    assert "4 bakes · since 01 Nov 2026" in page and "Best so far" in page
    assert 'class="chg">76 %' in page
    assert "<th>Bake</th>" not in page and "Levain 20 % and bake 250 → 230 °C · 45 min every time" in page
    assert 'name="hydration" inputmode="decimal" value="72"' in page          # recipe still 72 %
    assert 'name="bulk" value="4 h 30"' in page                               # last bake
    # the tip: best bake 74 % (5 stars), recipe 72 %
    assert "For the next bake" in page and "Set recipe to 74 %" in page and "At 76 % you gave it ★★★" in page

    # change a bake (add notes later), and its photo stays
    page = c.get(f"/recipes/{LOAF}?bake={ids[1]}").text
    assert "Change the bake of 15 Nov" in page and 'name="log_id"' in page and 'value="5 h"' in page
    c.post(f"/recipes/{LOAF}/bakes", data={"csrf": tok, "log_id": ids[1], "cooked_on": "2026-11-15",
                                           "hydration": "72", "rating": "4", "notes": "Dense bottom."})
    with SessionLocal(info={"owner_id": PH}) as db:
        l = db.get(CookLog, ids[1])
        assert l.notes == "Dense bottom." and l.photo == photo2 and len(bakelog.load(l.bake)) == 1

    # Keep hides the tip; Set changes the water and keeps the old version in History
    c.post(f"/recipes/{LOAF}/bakes/{ids[2]}/hydration", data={"csrf": tok, "action": "keep"})
    assert "For the next bake" not in c.get(f"/recipes/{LOAF}").text
    c.post(f"/recipes/{LOAF}/bakes/{ids[2]}/hydration", data={"csrf": tok, "action": "set"})
    with SessionLocal(info={"owner_id": PH}) as db:
        r = db.get(Recipe, LOAF)
        assert round(bread.compute(bread.load(r.bread)).hydration, 1) == 74
        v = db.scalars(select(RecipeVersion).where(RecipeVersion.recipe_id == LOAF)).all()
        assert any("Hydration set to 74 %" in x.reason for x in v)
    page = c.get(f"/recipes/{LOAF}").text
    assert "For the next bake" not in page and 'name="hydration" inputmode="decimal" value="74"' in page

    # another person can't see or change these bakes
    a = TestClient(app)
    a.post("/login", data={"username": "anna2", "password": "pass-pass", "csrf": csrf(a, "/login")})
    atok = csrf(a, "/shopping")
    assert a.post(f"/recipes/{LOAF}/bakes/{ids[1]}/delete", data={"csrf": atok}).status_code == 404
    assert a.post(f"/recipes/{LOAF}/bakes", data={"csrf": atok, "log_id": ids[1]}).status_code == 404

    # delete removes the bake and its photo
    c.post(f"/recipes/{LOAF}/bakes/{ids[1]}/delete", data={"csrf": tok})
    with SessionLocal(info={"owner_id": PH}) as db:
        assert db.get(CookLog, ids[1]) is None
    assert not (config.UPLOAD_DIR / photo2).exists()
    assert AN


if __name__ == "__main__":
    test_units()
    test_bake_log()
    print("bake log: all tests passed")
