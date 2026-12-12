"""Every page as the owner (no 500s), plus AI twist/review/pairing flows with a mocked AI, on an upgraded DB.
# needs: seeds/legacy_household.py
"""
import re
from fastapi.testclient import TestClient
from app.main import app
from app import ai, importer
from app.db import SessionLocal, Recipe, set_setting
from sqlalchemy import select

c = TestClient(app)
t = re.search(r'name="csrf" value="([^"]+)"', c.get("/login").text).group(1)
c.post("/login", data={"csrf": t, "username": "philipp", "password": "pass-pass"})
t = re.search(r'name="csrf" value="([^"]+)"', c.get("/settings").text).group(1)
with SessionLocal(info={"owner_id": 1}) as db:
    ids = list(db.scalars(select(Recipe.id)))
    set_setting(db, "anthropic_api_key", "sk-test"); db.commit()
pages = ["/", "/recipes", "/recipes?kind=meal", "/pantry?have=chicken, rice", "/search.json?q=cu", "/search.json?q=",
         "/cookbooks", "/cookbooks/1", "/calendar", "/planner", "/shopping", "/shopping.txt", "/settings", "/import",
         "/import?tab=url", "/levain", "/kitchen", "/kitchen?display=epaper", "/export.json", "/recipes/new",
         "/recipes/new?kind=meal", "/recipes/new?kind=bread"]
for i in ids:
    pages += [f"/recipes/{i}", f"/recipes/{i}/edit", f"/recipes/{i}/cook", f"/recipes/{i}/cook?view=page", f"/recipes/{i}/history"]
for p in pages:
    r = c.get(p)
    assert r.status_code in (200, 400), (p, r.status_code)
# mocked AI
curry = ids[0]
ai.suggest_twists = lambda key, model, text, existing, steer: [{"title": "Smoky curry", "angle": "Smoky", "summary": "Add paprika",
    "minutes_delta": 5, "edits": [{"list": "ingredients", "action": "insert_after", "index": 0, "text": "1 tsp smoked paprika"}]}]
ai.suggest_pairings = lambda key, model, ctx, existing: [{"title": "Naan", "note": "soft", "role": "Bread"}]
ai.draft_recipe = lambda key, model, title, note, ctx, servings: importer.RecipeDraft(title=title, ingredients=["flour"], instructions=["bake"])
r = c.post(f"/recipes/{curry}/twists", data={"csrf": t}, follow_redirects=False); assert r.status_code == 303
with SessionLocal(info={"owner_id": 1}) as db:
    from app.db import Twist, Pairing
    tw = db.scalars(select(Twist)).all()
print("twists", len(tw))
assert tw
if tw:
    assert c.get(f"/twists/{tw[-1].id}").status_code == 200
    r = c.post(f"/twists/{tw[-1].id}/save", data={"csrf": t}, follow_redirects=False); assert r.status_code == 303, r.status_code
    assert "variation of" in c.get(r.headers["location"]).text.lower()
r = c.post(f"/recipes/{curry}/pairings/suggest", data={"csrf": t}, follow_redirects=False); assert r.status_code == 303
with SessionLocal(info={"owner_id": 1}) as db:
    pid = db.scalar(select(Pairing.id).where(Pairing.title == "Naan"))
r = c.post(f"/pairings/{pid}/draft", data={"csrf": t}); assert r.status_code == 200 and "Naan" in r.text
r = c.post("/recipes/new", data={"csrf": t, "title": "Naan", "pairing_id": pid, "pair_for": curry, "ingredients": "flour"}, follow_redirects=False)
assert r.status_code == 303
with SessionLocal(info={"owner_id": 1}) as db:
    p = db.get(Pairing, pid); assert p.side_id, "idea linked to the new recipe"
# history copy + rollback
r = c.post(f"/recipes/{curry}/history/1", data={"csrf": t, "action": "copy"}, follow_redirects=False); assert r.status_code == 303
r = c.post(f"/recipes/{curry}/history/1", data={"csrf": t, "action": "rollback"}, follow_redirects=False); assert r.status_code == 303
# planner -> shopping, cooked, delete recipe
c.post(f"/recipes/{curry}/plan", data={"csrf": t, "day": "2026-12-02"})
assert c.post("/planner/shopping", data={"csrf": t, "week": "2026-11-30"}, follow_redirects=False).status_code == 303
assert c.post(f"/recipes/{curry}/delete", data={"csrf": t}, follow_redirects=False).status_code == 303
print("SMOKE OK", len(pages), "pages")
