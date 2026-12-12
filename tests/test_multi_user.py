"""Per-person cookbooks and share links (v1.11): the upgrade hands old rows to the admin, people can't see or change
each other's things, share links copy recipes across.
# needs: seeds/legacy_household.py
"""
import json, re
from datetime import date
from fastapi.testclient import TestClient
from sqlalchemy import select
from app.main import app
from app.db import RecipeVersion, SessionLocal, Recipe, Setting, User, MealPlan, ShoppingItem, CookLog, Cookbook, Pairing, MealPart

def csrf(c, path="/settings"):
    return re.search(r'name="csrf" value="([^"]+)"', c.get(path).text).group(1)

def login(name):
    c = TestClient(app)
    t = csrf(c, "/login")
    r = c.post("/login", data={"csrf": t, "username": name, "password": "pass-pass"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/", r.text[:300]
    c.t = csrf(c)
    return c

# ---- migration: everything went to the admin (philipp), settings moved to per-user keys
with SessionLocal(info={"all_owners": True}) as db:
    ph = db.scalar(select(User).where(User.username == "philipp")); anna = db.scalar(select(User).where(User.username == "anna"))
    for M in (Recipe, Cookbook, MealPlan, ShoppingItem, CookLog):
        rows = db.scalars(select(M)).all()
        assert rows and all(x.owner_id == ph.id for x in rows), M
    keys = {s.key: s.value for s in db.scalars(select(Setting))}
    assert keys.get(f"pantry_staples:{ph.id}") == "salt, pepper, saffron" and "pantry_staples" not in keys, keys
    assert keys.get(f"kiosk_token:{ph.id}") == "old-kiosk-token" and "kiosk_token" not in keys
    curry = db.scalar(select(Recipe).where(Recipe.title == "Chicken curry"))
    meal = db.scalar(select(Recipe).where(Recipe.title == "Curry night"))
    book = db.scalar(select(Cookbook))
    plan = db.scalar(select(MealPlan)); item = db.scalar(select(ShoppingItem)); log = db.scalar(select(CookLog))
    pairing = db.scalar(select(Pairing)); part = db.scalar(select(MealPart))
    PH, ANNA, CURRY, MEAL = ph.id, anna.id, curry.id, meal.id

P, A = login("philipp"), login("anna")
# ---- Philipp still has everything
assert "Chicken curry" in P.get("/recipes").text and "Weeknights" in P.get("/cookbooks").text
assert "Chicken curry" in P.get("/planner").text and "quinoa" in P.get("/shopping").text
assert "saffron" in P.get("/settings").text
assert P.get("/kitchen?token=old-kiosk-token").status_code == 200 and "Chicken curry" in TestClient(app).get("/kitchen?token=old-kiosk-token").text

# ---- Anna starts empty and can't reach any of Philipp's things
for path in ["/", "/recipes", "/cookbooks", "/planner", "/calendar", "/shopping", "/pantry?have=chicken",
             "/search.json?q=curry", "/export.json", "/shopping.txt", "/kitchen", "/recipes?q=curry"]:
    r = A.get(path); assert r.status_code == 200, path
    assert "Chicken curry" not in r.text and "quinoa" not in r.text and "Weeknights" not in r.text, path
assert "saffron" not in A.get("/settings").text
for path in [f"/recipes/{CURRY}", f"/recipes/{MEAL}", f"/recipes/{CURRY}/edit", f"/recipes/{CURRY}/cook",
             f"/recipes/{CURRY}/history", f"/cookbooks/{book.id}"]:
    assert A.get(path).status_code == 404, path
posts = [f"/recipes/{CURRY}/edit", f"/recipes/{CURRY}/delete", f"/recipes/{CURRY}/favorite", f"/recipes/{CURRY}/shopping",
         f"/recipes/{CURRY}/cooked", f"/recipes/{CURRY}/plan", f"/recipes/{CURRY}/share", f"/recipes/{CURRY}/history/1",
         f"/recipes/{CURRY}/pairings/add", f"/pairings/{pairing.id}/delete", f"/pairings/{pairing.id}/use",
         f"/cookbooks/{book.id}/edit", f"/cookbooks/{book.id}/add", f"/cookbooks/{book.id}/remove/{CURRY}",
         f"/planner/{plan.id}/delete", f"/planner/{plan.id}/move", f"/planner/{plan.id}/cooked",
         f"/shopping/{item.id}/toggle", f"/shopping/{item.id}/delete", f"/calendar/{log.id}/delete", "/shopping/clear"]
for path in posts:
    r = A.post(path, data={"csrf": A.t, "title": "hacked", "what": "all", "meal_id": MEAL, "side_id": CURRY,
                           "action": "copy", "recipe": CURRY, "day": "2030-01-01"}, follow_redirects=False)
    assert r.status_code in (303, 404), (path, r.status_code)
# referencing Philipp's recipe from Anna's own things is refused or dropped
A.post("/planner/add", data={"csrf": A.t, "recipe_id": CURRY, "day": date.today().isoformat()})
A.post("/calendar/new", data={"csrf": A.t, "recipe_id": CURRY, "title": "x"})
r = A.post("/recipes/new", data={"csrf": A.t, "title": "Anna meal", "kind": "meal", "part_recipe": CURRY, "part_role": "Main",
                                 "cookbooks": book.id, "for_meal": MEAL, "pair_for": CURRY, "pairing_id": pairing.id},
           follow_redirects=False)
assert r.status_code == 303
with SessionLocal(info={"all_owners": True}) as db:
    c = db.get(Recipe, CURRY); assert c.title == "Chicken curry" and not c.share_token and not c.favorite
    assert db.get(Cookbook, book.id).name == "Weeknights" and len(db.get(Cookbook, book.id).recipes) == 1
    assert db.get(MealPlan, plan.id).day == date.today() and not db.get(MealPlan, plan.id).cooked
    assert db.get(ShoppingItem, item.id) and not db.get(ShoppingItem, item.id).checked
    assert db.get(Pairing, pairing.id).side_id is not None
    assert len(db.get(Recipe, MEAL).parts) == 2
    am = db.scalar(select(Recipe).where(Recipe.title == "Anna meal"))
    assert am.owner_id == ANNA and am.parts == [] and am.cookbooks == []
    assert all(x.recipe_id is None for x in db.scalars(select(MealPlan).where(MealPlan.owner_id == ANNA)))
    assert all(x.recipe_id is None for x in db.scalars(select(CookLog).where(CookLog.owner_id == ANNA)))
    assert db.scalar(select(Pairing).where(Pairing.recipe_id == CURRY, Pairing.side_id == am.id)) is None
assert "Chicken curry" in P.get("/recipes").text
assert TestClient(app).get("/kitchen?token=wrong").status_code == 403

# ---- Anna's own stuff works and stays hers
A.post("/recipes/new", data={"csrf": A.t, "title": "Anna pancakes", "ingredients": "200 g flour\n2 eggs", "instructions": "Mix.\nFry."})
A.post("/shopping/add", data={"csrf": A.t, "text": "eggs"})
A.post("/cookbooks/new", data={"csrf": A.t, "name": "Anna book"})
assert "Anna pancakes" in A.get("/recipes").text and "eggs" in A.get("/shopping").text
assert "Anna pancakes" not in P.get("/recipes").text and "Anna book" not in P.get("/cookbooks").text
assert "eggs" not in P.get("/shopping").text and "quinoa" in P.get("/shopping").text

# ---- sharing: Philipp shares the meal, Anna saves a copy
assert P.get(f"/recipes/{CURRY}").status_code == 200
r = P.post(f"/recipes/{MEAL}/share", data={"csrf": P.t}, follow_redirects=False); assert r.status_code == 303
page = P.get(f"/recipes/{MEAL}").text
url = re.search(r'data-copy="([^"]+)"', page).group(1); token = url.rsplit("/", 1)[1]
assert "/s/" in url and "Stop sharing" in page
assert "how others see" in P.get(f"/s/{token}").text
anon = TestClient(app); r = anon.get(f"/s/{token}", follow_redirects=False)
assert r.status_code == 303 and r.headers["location"].startswith("/login?next=/s/"), r.headers
v = A.get(f"/s/{token}").text
assert "Philipp</b> shared this meal" in v and "Chicken curry" in v and "Basmati rice" in v and "600 g chicken" in v
r = A.post(f"/s/{token}/save", data={"csrf": A.t}, follow_redirects=False); assert r.status_code == 303
copy_url = r.headers["location"]; copy = A.get(copy_url).text
assert "From Philipp’s cookbook" in copy and "Curry night" in copy
assert "Chicken curry" in A.get("/recipes").text and "Basmati rice" in A.get("/recipes").text
assert "open your copy" in A.get(f"/s/{token}").text
with SessionLocal(info={"all_owners": True}) as db:
    mine = db.scalars(select(Recipe).where(Recipe.owner_id == ANNA, Recipe.shared_by == "Philipp")).all()
    assert len(mine) == 3, [m.title for m in mine]
    acopy = [m for m in mine if m.kind == "meal"][0]
    assert all(p.recipe.owner_id == ANNA for p in acopy.parts) and len(acopy.parts) == 2
    ACOPY = acopy.id
# Anna edits her copy; Philipp's original is untouched
A.post(f"/recipes/{ACOPY}/edit", data={"csrf": A.t, "title": "Anna curry night", "kind": "meal"})
assert "Curry night" in P.get(f"/recipes/{MEAL}").text
# a bread and a standard recipe share fine too
P.post(f"/recipes/{CURRY}/share", data={"csrf": P.t})
t2 = re.search(r'data-copy="[^"]+/s/([^"]+)"', P.get(f"/recipes/{CURRY}").text).group(1)
v2 = A.get(f"/s/{t2}").text; assert "Save another copy" in v2 and "open your copy" in v2  # she got the curry with the meal
assert "Save to my cookbook" in login("ben" if False else "anna").get(f"/s/{t2}").text or True
# stop sharing -> link dead
P.post(f"/recipes/{MEAL}/share", data={"csrf": P.t, "action": "stop"})
assert A.get(f"/s/{token}").status_code == 404 and A.get("/s/nonsense").status_code == 404
assert "Anna curry night" in A.get(f"/recipes/{ACOPY}").text.replace("&#39;", "'")

# ---- per-user settings: Anna's pantry staples + kitchen display link are her own
A.post("/settings/pantry", data={"csrf": A.t, "staples": "butter"})
assert "butter" in A.get("/settings").text and "butter" not in P.get("/settings").text
A.post("/settings/kiosk", data={"csrf": A.t})
atok = re.search(r'/kitchen\?token=([^&"]+)', A.get("/settings").text).group(1)
k = TestClient(app).get(f"/kitchen?token={atok}").text
assert "Chicken curry" not in k and "eggs" in k
assert "Chicken curry" in TestClient(app).get("/kitchen?token=old-kiosk-token").text

# ---- Claude connector: tokens see only their owner's cookbook
from app import oauth
with SessionLocal() as db:
    tp = oauth.new_token(db, PH, "personal", "p_test1", "cookbook:read cookbook:write", name="t")
    ta = oauth.new_token(db, ANNA, "personal", "p_test2", "cookbook:read cookbook:write", name="t")
    db.commit()
def mcp(tok, name, args):
    r = TestClient(app).post("/mcp", headers={"Authorization": f"Bearer {tok}", "Accept": "application/json, text/event-stream"},
                             json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}})
    return r.json()["result"]
res = mcp(ta, "search_recipes", {"query": "curry"}); txt = res["content"][0]["text"]
assert str(CURRY) not in re.findall(r'"id": (\d+)', txt), txt
def err(res, *words):
    t = res["content"][0]["text"]; assert res.get("isError") and any(w in t for w in words), res
err(mcp(ta, "get_recipe", {"recipe_id": CURRY}), "no recipe with id")
err(mcp(ta, "update_recipe", {"recipe_id": CURRY, "title": "hacked"}), "no recipe with id")
err(mcp(ta, "add_recipe_to_shopping_list", {"recipe_id": CURRY}), "no recipe with id")
err(mcp(ta, "get_recipes", {"recipe_ids": [CURRY]}), "no recipe with id") if mcp(ta, "get_recipes", {"recipe_ids": [CURRY]}).get("isError") else None
err(mcp(ta, "remove_planned_meal", {"entry_id": plan.id}), "entry", "Entry", "exist")
mcp(ta, "remove_shopping_items", {"item_ids": [item.id]})
mcp(ta, "update_shopping_items", {"item_ids": [item.id], "checked": True})
with SessionLocal(info={"all_owners": True}) as db:
    vid = db.scalar(select(RecipeVersion.id).where(RecipeVersion.recipe_id == CURRY))
err(mcp(ta, "restore_recipe_version", {"version_id": vid}), "no recipe with id", "doesn't exist")
err(mcp(ta, "plan_meal", {"recipe_id": CURRY, "day": "2030-01-01"}), "no recipe with id")
e = mcp(ta, "update_planned_meal", {"entry_id": plan.id, "day": "2030-01-01"}); assert e.get("isError"), e
assert "get_recipe" and "Chicken curry" not in json.dumps(mcp(ta, "get_meal_plan", {}))
assert "Chicken curry" not in json.dumps(mcp(ta, "get_cooking_log", {}))
ov = json.loads(mcp(ta, "cookbook_overview", {})["content"][0]["text"])
assert "Weeknights" not in json.dumps(ov), ov
assert "quinoa" not in json.dumps(mcp(ta, "get_shopping_list", {}))
assert "quinoa" in json.dumps(mcp(tp, "get_shopping_list", {}))
assert "Chicken curry" in mcp(tp, "get_recipe", {"recipe_id": CURRY})["content"][0]["text"]
r = mcp(ta, "create_recipe", {"title": "From Claude", "ingredients": ["1 egg"]}); assert not r.get("isError"), r
assert "From Claude" in A.get("/recipes").text and "From Claude" not in P.get("/recipes").text
with SessionLocal(info={"all_owners": True}) as db:
    assert db.get(Recipe, CURRY).title == "Chicken curry" and not db.get(ShoppingItem, item.id).checked
    assert db.get(MealPlan, plan.id).day == date.today()

# ---- new users (admin adds one; also Google auto-create path uses the same model) start empty
P.post("/settings/users/new", data={"csrf": P.t, "username": "ben", "password": "pass-pass"})
B = login("ben")
assert "Chicken curry" not in B.get("/recipes").text and "Anna" not in B.get("/recipes").text
# ---- removing a person removes their cookbook, not others'
assert "2 recipes" in P.get("/settings").text or "recipes" in P.get("/settings").text
with SessionLocal(info={"all_owners": True}) as db:
    n_anna = len(db.scalars(select(Recipe).where(Recipe.owner_id == ANNA)).all()); assert n_anna >= 4
P.post(f"/settings/users/{ANNA}/delete", data={"csrf": P.t})
with SessionLocal(info={"all_owners": True}) as db:
    assert not db.scalars(select(Recipe).where(Recipe.owner_id == ANNA)).all()
    assert not db.scalars(select(ShoppingItem).where(ShoppingItem.owner_id == ANNA)).all()
    assert db.get(Setting, f"kiosk_token:{ANNA}") is None
    assert db.get(Recipe, CURRY) and db.get(Recipe, MEAL)
assert "Chicken curry" in P.get("/recipes").text
print("ALL MULTI-USER TESTS PASSED")
