"""Recipe history (v1.8): version list, tracked changes, roll back, undo, copy as a new recipe.
# needs: seeds/recipe_history.py
"""
import re
from fastapi.testclient import TestClient
from app.main import app
from app.db import SessionLocal, Recipe
from app import history
c = TestClient(app)
lt = re.search(r'name="csrf" value="([^"]+)"', c.get("/login").text).group(1)
r = c.post("/login", data={"username": "philipp", "password": "demo-demo", "csrf": lt}, follow_redirects=True)
assert r.status_code == 200
page = c.get("/recipes/1/history")
assert page.status_code == 200 and "Version 5 of 6" in page.text, page.text[:500]
for v in range(1, 7):
    for show in ("since", "change", "clean", "bogus"):
        assert c.get(f"/recipes/1/history?v={v}&show={show}").status_code == 200
assert c.get("/recipes/1/history?v=99").status_code == 200
assert "History · 6" in c.get("/recipes/1").text
tok = re.search(r'name="csrf" value="([^"]+)"', page.text).group(1)
# roll back to v3 (before kitchen review)
r = c.post("/recipes/1/history/3", data={"csrf": tok, "action": "rollback"}, follow_redirects=False)
assert r.status_code in (302, 303), r.status_code
with SessionLocal(info={"owner_id": 1}) as db:
    rec = db.get(Recipe, 1)
    assert "chicken breast" in rec.ingredients and "garam" not in rec.ingredients and rec.cook_minutes == 35
    vs = history.versions(db, rec)
    assert len(vs) == 7 and vs[-1].source == "restore" and vs[-1].who == "Philipp", (len(vs), vs[-1])
    assert "garam masala" in vs[-2].content["ingredients"]
# undo: roll back to v6
c.post("/recipes/1/history/6", data={"csrf": tok, "action": "rollback"})
with SessionLocal(info={"owner_id": 1}) as db:
    assert "garam masala" in db.get(Recipe, 1).ingredients
# copy v1
r = c.post("/recipes/1/history/1", data={"csrf": tok, "action": "copy", "title": "Original curry"}, follow_redirects=False)
nid = int(r.headers["location"].rsplit("/", 1)[1])
with SessionLocal(info={"owner_id": 1}) as db:
    n = db.get(Recipe, nid)
    assert n.title == "Original curry" and n.servings == 2 and "300 g" in n.ingredients and n.variation_of_id == 1
    assert n.image and n.image != db.get(Recipe, 1).image, n.image
    assert len(history.versions(db, db.get(Recipe, 1))) == 8
print("history page:", "Rolled back to version 3" in c.get("/recipes/1/history").text)
# rollback to current = no-op
r = c.post("/recipes/1/history/8", data={"csrf": tok, "action": "rollback"}, follow_redirects=False)
with SessionLocal(info={"owner_id": 1}) as db:
    assert len(history.versions(db, db.get(Recipe, 1))) == 8
# recipe with no history
assert c.get(f"/recipes/{nid}/history").status_code == 200
assert c.post("/recipes/1/history/99", data={"csrf": tok, "action": "rollback"}).status_code == 404
print("ALL OK")
