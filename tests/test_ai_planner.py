"""AI meal plan for the next 5 days (v1.15). Run on an EMPTY database:
   DATA_DIR=$(mktemp -d) PYTHONPATH=. python test_ai_planner.py      (or DATABASE_URL=postgresql+psycopg://…)
The Anthropic call is replaced by a scripted answer, so no API key is needed."""
import json
import re
from datetime import date, timedelta
from fastapi.testclient import TestClient
from sqlalchemy import select
from app import ai, auth, autoplan, config, guests, web
from app.main import app
from app.db import SessionLocal, User, Recipe, MealPlan, ShoppingItem, get_setting, user_key

# ---------------------------------------------------------------- holidays and defaults
assert autoplan.easter(2026) == date(2026, 4, 5) and autoplan.easter(2027) == date(2027, 3, 28)
assert autoplan.holiday(date(2026, 12, 8), "AT") == "Mariä Empfängnis"
assert autoplan.holiday(date(2026, 4, 6), "AT") == "Ostermontag"
assert autoplan.holiday(date(2026, 6, 4), "AT") == "Fronleichnam"
assert autoplan.holiday(date(2026, 12, 8), "DE") == "" and autoplan.holiday(date(2026, 4, 3), "DE") == "Karfreitag"
assert autoplan.holiday(date(2026, 10, 26), "") == ""
assert autoplan.default_budget(date(2026, 12, 7), "AT") == "quick"      # Monday
assert autoplan.default_budget(date(2026, 12, 5), "AT") == "any"        # Saturday
assert autoplan.default_budget(date(2026, 12, 8), "AT") == "any"        # Tuesday, but a holiday
assert autoplan.default_budget(date(2026, 12, 8), "DE") == "quick"

T = date.today()
with SessionLocal() as db:
    ph = User(username="philipp", display_name="Philipp", password_hash=auth.hash_password("pass-pass"), is_admin=True)
    an = User(username="anna", display_name="Anna", password_hash=auth.hash_password("pass-pass"))
    db.add_all([ph, an]); db.commit(); PH, AN = ph.id, an.id
with SessionLocal(info={"owner_id": PH}) as db:
    R = {}
    for title, ingr, prep, cook in [
        ("Spaghetti al limone", "250 g spaghetti\n1 lemon\n40 g butter\n60 g parmesan", 5, 12),
        ("Beef stew", "1.2 kg beef\n500 ml red wine\n200 g mushrooms\n2 onions", 30, 180),
        ("Mushroom risotto", "300 g risotto rice\n300 g mushrooms\n40 g parmesan\n1 onion", 10, 30),
        ("Hazelnut cake", "200 g hazelnuts\n4 eggs\n100 g sugar", 20, 40),
        ("Pumpkin soup", "1 Hokkaido pumpkin\n400 ml coconut milk\n1 thumb ginger\n1 onion", 15, 30),
        ("Lentil dal", "250 g red lentils\n1 onion\n200 g spinach", 10, 20),
        ("Chicken pie", "800 g chicken\n3 leeks\n1 sheet puff pastry\n200 ml cream", 30, 45),
    ]:
        r = Recipe(title=title, ingredients=ingr, instructions="Cook.", servings=4, prep_minutes=prep,
                   cook_minutes=cook, created_by_id=PH)
        db.add(r); db.flush(); R[title] = r.id
    for name, traits in {"Anna": [("allergy", "Hazelnuts", False), ("like", "Pumpkin", True),
                                  ("dislike", "Mushrooms", True)],
                         "Oma": [("intolerance", "Gluten", False), ("like", "Soup", False)]}.items():
        g = guests.get_or_create(db, name)
        g.set_traits([{"kind": k, "label": l, "strong": s, "words": "", "except": ""} for k, l, s in traits])
    db.commit()

D = [(T + timedelta(i)).isoformat() for i in range(1, 6)]
ANSWERS, PROMPTS = [], []


def fake_request(api_key, model, system, content, schema, max_tokens=0):
    PROMPTS.append(content[0]["text"])
    return ANSWERS.pop(0)


ai._request = fake_request
config.ANTHROPIC_API_KEY = "test-key"  # ai_settings() reads it on every call


def day(i, title, left="", why="ok", notes=()):
    return {"date": D[i], "recipe_id": R[title], "leftovers_from": D[left] if left != "" else "", "why": why,
            "notes": [{"kind": k, "text": t} for k, t in notes]}


def csrf(c, path="/planner/ai"):
    return re.search(r'name="csrf" value="([^"]+)"', c.get(path).text).group(1)


def login(name):
    c = TestClient(app)
    c.post("/login", data={"username": name, "password": "pass-pass", "csrf": csrf(c, "/login")})
    return c


def form(c, **extra):
    """The sheet's current fields, like a browser would send them, plus extra."""
    html = c.get("/planner/ai").text
    f = {"csrf": csrf(c), "start": D[0], "meal": "dinner", "home": "2", "country": "AT", "weight": "clearly"}
    for i in range(5):
        f[f"seen_{i}"] = "1"
        m = re.search(rf'name="budget_{i}" value="(\w+)" checked', html)
        f[f"budget_{i}"] = m.group(1) if m else "quick"
    f.update(extra)
    return f


def state(uid=None):
    with SessionLocal() as db:
        return json.loads(get_setting(db, user_key(autoplan.STATE_KEY, uid or PH)) or "{}")


ph = login("philipp")
r = ph.get("/planner/ai")
assert r.status_code == 200 and "How much time do you have?" in r.text
assert "✦ Plan 5 days" in r.text
assert "/planner/ai" in ph.get("/planner").text   # the planner links to it

# ---------------------------------------------------------------- planning with guests
# Day 1 Anna, day 4 Oma. The scripted AI breaks rules on purpose:
#  day 0 quick: spaghetti (ok)            day 1: hazelnut cake (Anna's allergy -> replaced)
#  day 2: beef stew (ok if not quick)     day 3: beef stew leftovers from day 2 (ok)
#  day 4: chicken pie (Oma: gluten -> replaced)
ANSWERS.append({"summary": "s", "days": [
    day(0, "Spaghetti al limone"), day(1, "Hazelnut cake"), day(2, "Beef stew"),
    day(3, "Beef stew", left=2, why="Leftovers"), day(4, "Chicken pie")],
    "shared": [{"what": "Parmesan", "buy": "100 g", "cooked": False,
                "uses": [{"date": D[0], "amount": "60 g"}, {"date": D[2], "amount": "40 g"}]},
               {"what": "Beef stew", "buy": "6", "cooked": True,
                "uses": [{"date": D[2], "amount": "4"}, {"date": D[3], "amount": "2"}]}],
    "checks": ["fine"]})
f = form(ph, do="plan", guests_1="Anna", more_4="Oma", budget_2="any", budget_3="quick", budget_0="quick",
         budget_1="any", budget_4="any", wishes="no fish")
r = ph.post("/planner/ai", data=f)
assert r.status_code == 200, r.status_code
p = PROMPTS[-1]
assert "Hazelnut cake (Anna allergic to hazelnuts)" in p or "Anna allergic to hazelnuts" in p, p
assert "guests: Anna" in p and "guests: Oma" in p and "no fish" in p
assert "Anna loves pumpkin" in p                       # likes are passed on
assert "Anna really dislikes mushrooms" in p
assert "Weighting of guests' likes: Prefer" in p
st = state()
ids = [d["recipe_id"] for d in st["days"]]
assert ids[0] == R["Spaghetti al limone"]
assert ids[1] not in (R["Hazelnut cake"], None), "allergy pick must be replaced"
assert ids[2] == R["Beef stew"] and ids[3] == R["Beef stew"] and st["days"][3]["leftovers_from"] == D[2]
assert ids[4] not in (R["Chicken pie"], None), "gluten pick must be replaced for Oma"
assert st["days"][1]["guests"] == ["Anna"] and st["days"][4]["guests"] == ["Oma"]
assert any("Changed 2 picks" in c for c in st["checks"]), st["checks"]
assert autoplan.servings_for(st)[D[2]] == 4, autoplan.servings_for(st)   # 2 at home + 2 for the leftovers day
page = ph.get("/planner/ai").text
assert "At the table" in page and "Hazelnuts allergy" in page and "Gluten intolerance" in page
assert "Where the shopping goes" in page and "Parmesan" in page
assert "(leftovers from" in page

# ---------------------------------------------------------------- rules on time and repetition
ANSWERS.append({"summary": "", "days": [
    day(0, "Beef stew"),                                  # 210 min on a quick day -> replaced
    day(1, "Lentil dal"), day(2, "Lentil dal"), day(3, "Lentil dal"),   # 3 in a row -> last replaced
    day(4, "Pumpkin soup", left=0)],                      # leftovers of a different dish -> replaced
    "shared": [], "checks": []})
r = ph.post("/planner/ai", data=form(ph, do="plan", budget_0="quick", budget_1="any", budget_2="any",
                                     budget_3="any", budget_4="any", guests_1="Anna", more_4="Oma"))
st = state()
ids = [d["recipe_id"] for d in st["days"]]
assert ids[0] != R["Beef stew"]
with SessionLocal(info={"owner_id": PH}) as db:
    assert (db.get(Recipe, ids[0]).total_minutes or 0) <= 30, ids
for i in range(5):
    assert autoplan.run_length(st["days"], i) <= 2, ids
assert st["days"][4]["leftovers_from"] == "" and ids[4] is not None

# ---------------------------------------------------------------- lock + "other" for one day
ANSWERS.append({"summary": "", "days": [day(0, "Spaghetti al limone"), day(1, "Pumpkin soup", notes=[("love", "Anna loves pumpkin")]),
                                       day(2, "Beef stew"), day(3, "Beef stew", left=2), day(4, "Pumpkin soup")],
                "shared": [], "checks": []})
ph.post("/planner/ai", data=form(ph, do="plan", budget_2="any", budget_4="any", budget_1="any", guests_1="Anna", more_4="Oma"))
st = state()
assert st["days"][1]["notes"][0]["kind"] == "love"
# lock day 0, ask for something other than the stew on day 2: day 3 (its leftovers) is re-planned with it
ANSWERS.append({"summary": "", "days": [day(2, "Mushroom risotto"), day(3, "Lentil dal")], "shared": [], "checks": []})
ph.post("/planner/ai", data=form(ph, do="swap:2", lock_0="1", budget_2="any", budget_4="any", budget_1="any",
                                 guests_1="Anna", more_4="Oma"))
p = PROMPTS[-1]
assert f"other than recipe {R['Beef stew']}" in p
assert f"fixed: recipe {R['Spaghetti al limone']}" in p
st2 = state()
assert st2["days"][0]["recipe_id"] == R["Spaghetti al limone"] and st2["days"][0]["locked"]
assert st2["days"][2]["recipe_id"] == R["Mushroom risotto"]
assert st2["days"][3]["recipe_id"] == R["Lentil dal"] and st2["days"][3]["leftovers_from"] == ""
assert st2["days"][1]["recipe_id"] == st["days"][1]["recipe_id"]    # not asked for: kept

# ---------------------------------------------------------------- skip day, already planned day, apply
with SessionLocal(info={"owner_id": PH}) as db:
    db.add(MealPlan(day=T + timedelta(4), meal="dinner", recipe_id=R["Lentil dal"])); db.commit()
ANSWERS.append({"summary": "", "days": [day(0, "Spaghetti al limone"), day(2, "Beef stew"), day(4, "Beef stew", left=2)],
                "shared": [], "checks": []})
ph.post("/planner/ai", data=form(ph, do="plan", budget_1="skip", budget_2="any", budget_4="any", more_4="Oma"))
p = PROMPTS[-1]
assert f"{D[1]} " in p and "skip, no cooking" in p
assert "already in the planner: Lentil dal" in p
st = state()
assert st["days"][1]["recipe_id"] is None and st["days"][3]["recipe_id"] is None
assert "Already planned" in ph.get("/planner/ai").text
r = ph.post("/planner/ai", data=form(ph, do="apply", budget_1="skip", budget_2="any", budget_4="any", more_4="Oma"))
assert r.status_code == 200 and "Added 3 meals to the planner" in r.text, r.text[:2000]
with SessionLocal(info={"owner_id": PH}) as db:
    rows = {e.day.isoformat(): e for e in db.scalars(select(MealPlan))}
    assert rows[D[0]].recipe_id == R["Spaghetti al limone"] and rows[D[0]].servings == 2
    assert rows[D[2]].servings == 5 and not rows[D[2]].leftovers           # 2 + Oma's day (2 + 1)
    assert rows[D[4]].leftovers and rows[D[4]].guests == "Oma" and rows[D[4]].note.startswith("Leftovers from")
    assert D[1] not in rows
    assert sum(1 for e in db.scalars(select(MealPlan)) if e.day.isoformat() == D[3]) == 1   # existing kept, not doubled
assert state()["planned"] is False                                       # a fresh sheet after applying
# the shopping list skips the leftovers day
wk = web.week_start(T + timedelta(1)).isoformat()
for w in sorted({web.week_start(date.fromisoformat(x)).isoformat() for x in D}):
    ph.post("/planner/shopping", data={"csrf": csrf(ph, "/planner"), "week": w})
with SessionLocal(info={"owner_id": PH}) as db:
    beef = [i for i in db.scalars(select(ShoppingItem)) if "beef" in i.name.lower()]
    assert len(beef) == 1 and abs((beef[0].quantity or 0) - 1500) < 1, [(i.name, i.quantity, i.unit) for i in beef]

# ---------------------------------------------------------------- errors, other people, start day, display modes
def broken(*a, **k):
    raise ai.AIError("No Anthropic API key configured. Add one under Settings.")
ai._request = broken
r = ph.post("/planner/ai", data=form(ph, do="plan"))
assert r.status_code == 200 and "No Anthropic API key" in r.text
ai._request = fake_request

an = login("anna")
assert 'value="Oma"' not in an.get("/planner/ai").text        # Philipp's guest book is not Anna's
assert state(AN) == {} or not state(AN).get("planned")
r = ph.post("/planner/ai", data=form(ph, do="save", start=(T + timedelta(3)).isoformat(), country="DE"))
st = state()
assert st["start"] == (T + timedelta(3)).isoformat() and len(st["days"]) == 5
with SessionLocal() as db:
    assert get_setting(db, user_key(autoplan.COUNTRY_KEY, PH)) == "DE"
r = ph.post("/planner/ai", data=form(ph, do="save", start=(T - timedelta(3)).isoformat()))
assert state()["start"] >= T.isoformat()                                 # never in the past
for mode in ("epaper", "tablet"):
    ph.get(f"/display/{mode}?next=/")
    assert ph.get("/planner/ai").status_code == 200
assert ph.post("/planner/ai", data=form(ph, do="reset")).status_code == 200
print("ok: AI meal plan")
