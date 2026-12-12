"""Public share links + recipe card (v1.19). Runs on its own empty database:
   PYTHONPATH=. python tests/test_public_share.py      (or with pytest)"""
import os
import re
import tempfile
from datetime import datetime, timedelta

if "DATABASE_URL" not in os.environ:
    os.environ["DATA_DIR"] = tempfile.mkdtemp()
    os.makedirs(os.path.join(os.environ["DATA_DIR"], "uploads"), exist_ok=True)

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import select  # noqa: E402

from app import auth, bread  # noqa: E402
from app.db import MealPart, Recipe, RecipeShare, SessionLocal, User, init_db  # noqa: E402
from app.main import app  # noqa: E402


def csrf(c, path):
    return re.search(r'name="csrf" value="([^"]+)"', c.get(path).text).group(1)


def login(name):
    c = TestClient(app)
    r = c.post("/login", data={"username": name, "password": "pass-pass", "csrf": csrf(c, "/login")},
               follow_redirects=False)
    assert r.status_code == 303, r.text
    return c


def link(c, rid):
    return re.search(r'value="https?://[^"]+(/s/[^"]+)"', c.get(f"/recipes/{rid}").text).group(1)


def share(c, rid, **form):
    data = {"csrf": csrf(c, f"/recipes/{rid}"), **form}
    assert c.post(f"/recipes/{rid}/share", data=data, follow_redirects=False).status_code == 303


def test_public_share():
    init_db()
    with SessionLocal() as db:
        ph = User(username="sharer", display_name="Philipp", password_hash=auth.hash_password("pass-pass"),
                  is_admin=True)
        an = User(username="friend", display_name="Anna", password_hash=auth.hash_password("pass-pass"))
        db.add_all([ph, an])
        db.commit()
        PH = ph.id
    with SessionLocal(info={"owner_id": PH}) as db:
        pasta = Recipe(title="Lemon pasta", servings=4, ingredients="400 g spaghetti\n250 g ricotta\nSalt",
                       instructions="Boil.\nToss.", notes="Secret: nutmeg", image="pic.jpg", description="Bright.")
        loaf = Recipe(title="Loaf", kind="bread", bread=bread.dump(bread.default_spec()), instructions="Bake.")
        db.add_all([pasta, loaf])
        db.flush()
        meal = Recipe(title="Sunday", kind="meal", servings=4)
        meal.parts.append(MealPart(recipe_id=pasta.id, role="Main", position=0))
        db.add(meal)
        db.commit()
        PASTA, LOAF, MEAL = pasta.id, loaf.id, meal.id

    c = login("sharer")
    anon = TestClient(app)

    # an accounts-only link (the v1.11 behaviour) still sends visitors to sign in
    share(c, PASTA, action="create", who="accounts", show_photo="1", expires="")
    url = link(c, PASTA)
    r = anon.get(url, follow_redirects=False)
    assert r.status_code in (302, 303, 307) and "/login" in r.headers["location"]
    with SessionLocal(info={"all_owners": True}) as db:
        s = db.get(RecipeShare, PASTA)
        assert s and not s.public

    # switch to "anyone": the same link now opens without an account, as a recipe card
    share(c, PASTA, action="settings", who="anyone", show_photo="1", expires="")
    assert link(c, PASTA) == url
    r = anon.get(url)
    assert r.status_code == 200 and "Lemon pasta" in r.text and "400 g spaghetti" in r.text
    assert r.headers["x-robots-tag"] == "noindex, nofollow" and 'name="robots"' in r.text
    assert "og:image" in r.text and "/media/pic.jpg" in r.text
    assert "Secret: nutmeg" not in r.text            # notes stay out unless switched on
    assert "/login?next=/s/" in r.text               # "Save to my cookbook" asks to sign in
    assert "mainnav" not in r.text                   # no app menus for visitors
    r = anon.get(url + "?servings=6")
    assert "600 g spaghetti" in r.text and "375 g ricotta" in r.text and "Serves 6" in r.text

    # views are counted for visitors (not for − / + taps), not for the owner
    c.get(url)
    with SessionLocal(info={"all_owners": True}) as db:
        assert db.get(RecipeShare, PASTA).views == 1
    assert "Opened 1 time since" in c.get(f"/recipes/{PASTA}").text
    assert anon.get(url + "?servings=0").status_code == 200

    # notes on, photo off
    share(c, PASTA, action="settings", who="anyone", show_notes="1", expires="")
    r = anon.get(url)
    assert "Secret: nutmeg" in r.text and "/media/pic.jpg" not in r.text

    # a signed-in friend gets the card with a real save button; the copy leaves hidden notes out
    share(c, PASTA, action="settings", who="anyone", show_photo="1", expires="")
    a = login("friend")
    r = a.get(url)
    assert r.status_code == 200 and 'action="/s/' in r.text
    tok = re.search(r'name="csrf" value="([^"]+)"', r.text).group(1)
    r = a.post(url + "/save", data={"csrf": tok}, follow_redirects=False)
    assert r.status_code == 303
    with SessionLocal(info={"all_owners": True}) as db:
        copy = db.scalar(select(Recipe).where(Recipe.shared_from_id == PASTA))
        assert copy and copy.notes == "" and copy.ingredients.startswith("400 g")

    # someone without the link can't change the share
    assert a.post(f"/recipes/{PASTA}/share", data={"csrf": tok, "action": "stop"}).status_code == 404

    # expiry: the "keep" choice keeps the date, and an expired link stops working
    share(c, PASTA, action="settings", who="anyone", show_photo="1", expires="7")
    with SessionLocal(info={"all_owners": True}) as db:
        exp = db.get(RecipeShare, PASTA).expires_at
        assert exp and exp > datetime.now() + timedelta(days=6)
    share(c, PASTA, action="settings", who="anyone", show_photo="1", expires="keep")
    with SessionLocal(info={"all_owners": True}) as db:
        assert db.get(RecipeShare, PASTA).expires_at == exp
    with SessionLocal(info={"owner_id": PH}) as db:
        db.get(RecipeShare, PASTA).expires_at = datetime.now() - timedelta(minutes=1)
        db.commit()
    assert anon.get(url).status_code == 404
    share(c, PASTA, action="settings", who="anyone", show_photo="1", expires="")
    assert anon.get(url).status_code == 200

    # stop: the link and its settings go
    share(c, PASTA, action="stop")
    assert anon.get(url).status_code == 404
    with SessionLocal(info={"all_owners": True}) as db:
        assert db.get(RecipeShare, PASTA) is None and db.get(Recipe, PASTA).share_token is None

    # bread and meals work as public cards too
    share(c, LOAF, action="create", who="anyone", expires="")
    r = anon.get(link(c, LOAF) + "?servings=3")
    assert r.status_code == 200 and "Makes 3" in r.text
    share(c, MEAL, action="create", who="anyone", expires="")
    r = anon.get(link(c, MEAL))
    assert r.status_code == 200 and "Lemon pasta" in r.text and "Secret: nutmeg" not in r.text

    # deleting a shared recipe takes its share row along
    with SessionLocal(info={"owner_id": PH}) as db:
        db.delete(db.get(Recipe, LOAF))
        db.commit()
    with SessionLocal(info={"all_owners": True}) as db:
        assert db.get(RecipeShare, LOAF) is None


if __name__ == "__main__":
    test_public_share()
    print("public share: all tests passed")
