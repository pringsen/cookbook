"""Guest book + food warnings + year view (v1.13). Run on an EMPTY database:
   DATA_DIR=$(mktemp -d) PYTHONPATH=. python test_guest_book.py      (or DATABASE_URL=postgresql+psycopg://…)"""
import re
from datetime import date, timedelta
from fastapi.testclient import TestClient
from sqlalchemy import select
from app.main import app
from app import auth, guests, mcp_server
from app.db import SessionLocal, User, Recipe, CookLog, MealPlan, Guest

T = date.today()
with SessionLocal() as db:
    ph = User(username="philipp", display_name="Philipp", password_hash=auth.hash_password("pass-pass"), is_admin=True)
    an = User(username="anna", display_name="Anna", password_hash=auth.hash_password("pass-pass"))
    db.add_all([ph, an]); db.commit(); PH, AN = ph.id, an.id
with SessionLocal(info={"owner_id": PH}) as db:
    R = {}
    for title, ingr in [
        ("Mushroom risotto", "300 g risotto rice\n300 g mushrooms\n50 g parmesan\n30 g butter\n1 onion"),
        ("Pumpkin soup", "1 Hokkaido pumpkin\n400 ml coconut milk\n1 thumb ginger"),
        ("Chocolate cake", "200 g dark chocolate\n200 g butter\n4 eggs\n80 g flour"),
        ("Ratatouille", "1 eggplant\n2 zucchini\n1 tsp nutmeg\nOlive oil"),
        ("GF pancakes", "200 g gluten-free flour\n300 ml oat milk\n1 banana"),
        ("Beef stew", "1 kg beef\n500 ml red wine\n3 carrots\nFor the mash:\n1 kg potatoes"),
    ]:
        r = Recipe(title=title, ingredients=ingr, instructions="Cook.", servings=4, created_by_id=PH)
        db.add(r); db.flush(); R[title] = r.id
    db.add(CookLog(recipe_id=R["Beef stew"], cooked_on=T - timedelta(days=800), guests="Anna, Tom", notes="First visit", rating=5))
    db.add(CookLog(recipe_id=R["Pumpkin soup"], cooked_on=T - timedelta(days=400), guests="Anna", rating=5))
    db.add(CookLog(recipe_id=R["Beef stew"], cooked_on=T - timedelta(days=5), guests="Annabel"))
    db.add(CookLog(title="Raclette", cooked_on=T - timedelta(days=40), guests="Tom, Lena"))
    db.commit()


def csrf(c, path="/settings"):
    return re.search(r'name="csrf" value="([^"]+)"', c.get(path).text).group(1)


def login(name):
    c = TestClient(app)
    t = csrf(c, "/login")
    r = c.post("/login", data={"csrf": t, "username": name, "password": "pass-pass"}, follow_redirects=False)
    assert r.status_code == 303, r.text[:200]
    c.t = csrf(c)
    return c


# ---- matching rules
G = Guest(name="X", profile="[]")
def notes(title, *traits):
    G.set_traits([{"kind": k, "label": l, "strong": s} for k, l, s in traits])
    with SessionLocal(info={"owner_id": PH}) as db:
        return [(n.kind, n.label, n.line) for n in guests.check(db.get(Recipe, R[title]), [G])]
assert notes("Pumpkin soup", ("intolerance", "Lactose", False)) == [], "coconut milk is not dairy"
assert [x[2] for x in notes("Mushroom risotto", ("intolerance", "dairy", False))] == ["50 g parmesan", "30 g butter"]
assert notes("Ratatouille", ("allergy", "Eggs", False), ("allergy", "Nuts", False)) == [], "eggplant / nutmeg"
assert [x[2] for x in notes("Chocolate cake", ("allergy", "egg", False))] == ["4 eggs"]
assert notes("GF pancakes", ("intolerance", "Gluten", False), ("intolerance", "Lactose", False)) == []
assert [x[2] for x in notes("Chocolate cake", ("intolerance", "Gluten", False))] == ["80 g flour"]
assert notes("Mushroom risotto", ("dislike", "Mushrooms", True))[0][2] == "300 g mushrooms", "plural label"
assert notes("Beef stew", ("like", "beef stew", True))[0][:2] == ("like", "beef stew"), "recipe by name"
assert notes("Beef stew", ("dislike", "Potatoes", False))[0][2] == "1 kg potatoes"  # header line skipped
assert guests.verdict([guests.Note("A", "dislike", "x", False, "l")]) == "ok"  # mild dislike: no warning

P, A = login("philipp"), login("anna")

# ---- guest book: everyone from "for whom", exact names, all years
r = P.get("/guests"); assert r.status_code == 200
for n in ("Anna", "Annabel", "Tom", "Lena"):
    assert f">{n}</b>" in r.text, n
page = P.get("/guests/Anna").text
assert "First visit" in page and "Pumpkin soup" in page and str((T - timedelta(days=800)).year) in page, "all-time history"
assert page.count("served 2×") == 0 and "Beef stew" in page
assert "Annabel" not in page.split("At the table")[0].replace("Guest book", ""), "exact name match"
# calendar month filter is exact too, and links to the guest book
m = (T - timedelta(days=5)).strftime("%Y-%m")
cal = P.get(f"/calendar?month={m}&guest=Anna").text
# since v1.14 other people's meals stay in the grid, faded (day class "none"), and are left out of the list
assert "Everything Anna was ever served" in cal and "for Annabel" not in cal.split('Served to Anna')[-1].split('Log a meal')[0]
assert re.search(r'class="calday[^"]*\bnone\b[^"]*">\s*<span class="num">' + str((T - timedelta(days=5)).day) + '<', cal)

# ---- profile editing
r = P.post("/guests/Anna/traits", data={"csrf": P.t, "kind": "dislike", "label": "mushrooms", "strong": "1"}, follow_redirects=False)
assert r.status_code == 303
P.post("/guests/Anna/traits", data={"csrf": P.t, "kind": "like", "label": "pumpkin", "strong": "1"})
P.post("/guests/Anna/traits", data={"csrf": P.t, "kind": "allergy", "label": "hazelnuts"})
P.post("/guests/Tom/traits", data={"csrf": P.t, "kind": "intolerance", "label": "lactose"})
P.post("/guests/Lena/traits", data={"csrf": P.t, "kind": "allergy", "label": "egg"})
P.post("/guests/Lena/traits", data={"csrf": P.t, "kind": "like", "label": "olives"})
P.post("/guests/Lena/traits/1/delete", data={"csrf": P.t})
P.post("/guests/Lena/notes", data={"csrf": P.t, "notes": "Bring the good chocolate"})
with SessionLocal(info={"owner_id": PH}) as db:
    lena = guests.get(db, "lena")
    assert [t["label"] for t in lena.traits] == ["Eggs"] and lena.notes == "Bring the good chocolate"
    assert guests.get(db, "Anna").traits[0] == {"kind": "dislike", "label": "Mushrooms", "strong": True, "words": "", "except": ""}
page = P.get("/guests/Anna").text
assert "Hazelnuts" in page and "Mushrooms" in page and "really" in page.lower()

# ---- planner: for whom + warnings + heads-up flash
sat = T + timedelta(days=3)
r = P.post("/planner/add", data={"csrf": P.t, "day": sat.isoformat(), "meal": "dinner", "recipe_id": R["Mushroom risotto"],
                                 "guests": "Anna, Tom, anna"})
pl = P.get(f"/planner?week={sat.isoformat()}").text
assert "for Anna, Tom" in pl and "really dislikes mushrooms" in pl and "intolerant to lactose" in pl, "planner warnings"
with SessionLocal(info={"owner_id": PH}) as db:
    e = db.scalar(select(MealPlan).where(MealPlan.recipe_id == R["Mushroom risotto"]))
    assert e.guests == "Anna, Tom"
    EID = e.id
# "Who's coming?" sorts recipes; a clash asks first
pick = P.get(f"/planner/pick?day={sat.isoformat()}&who=Anna,Tom").text
assert "They’ll love it" in pick and "Needs a swap" in pick and "no lactose" in pick
love = pick.split("They’ll love it")[1].split('class="grp')[0]
assert "Pumpkin soup" in love, "pumpkin + coconut milk is fine for Tom, Anna loves pumpkin"
swap = pick.split("Needs a swap")[1]
assert "Mushroom risotto" in swap and "recipe_id=" in swap
conf = P.get(f"/planner/pick?day={sat.isoformat()}&who=Anna,Tom&recipe_id={R['Mushroom risotto']}").text
assert "Before you add this" in conf and "Plan it anyway" in conf and "Better fits" in conf
part = P.get(f"/planner/pick?day={sat.isoformat()}&who=Lena&partial=1").text
assert "<html" not in part and "Not for this table" in part and "Chocolate cake" in part.split("Not for this table")[1]
assert "&drop=Lena" in part
# change who it is for
P.post(f"/planner/{EID}/guests", data={"csrf": P.t, "guests": "Tom"})
assert "really dislikes" not in P.get(f"/planner?week={sat.isoformat()}").text
P.post(f"/planner/{EID}/guests", data={"csrf": P.t, "guests": "Anna, Tom"})

# ---- recipe page: planned bar + margin notes; ?for= overrides; scale keeps it
rp = P.get(f"/recipes/{R['Mushroom risotto']}").text
assert 'class="forbar"' in rp and "Planned" in rp and rp.count('class="mnote') == 3, rp.count('class="mnote')
assert "olive oil" in rp
rp = P.get(f"/recipes/{R['Chocolate cake']}?for=Lena").text
assert "Cooking for" in rp and "allergic to eggs" in rp and 'name="for" value="Lena"' in rp
assert 'class="forbar"' not in P.get(f"/recipes/{R['Chocolate cake']}").text
assert 'class="forbar"' not in P.get(f"/recipes/{R['Mushroom risotto']}?for=").text
# plan from the recipe page with guests -> heads-up
r = P.post(f"/recipes/{R['Chocolate cake']}/plan", data={"csrf": P.t, "day": sat.isoformat(), "meal": "lunch", "guests": "Lena"})
assert "Heads-up" in r.text and "Lena allergic to eggs" in r.text

# ---- marking cooked copies the guests into the log
P.post(f"/planner/{EID}/cooked", data={"csrf": P.t})
with SessionLocal(info={"owner_id": PH}) as db:
    assert db.scalar(select(CookLog).where(CookLog.cooked_on == sat)).guests == "Anna, Tom"

# ---- year view (calendar + guest page)
y = (T - timedelta(days=400)).year
yv = P.get(f"/calendar?view=year&year={y}&guest=Anna").text
assert "Anna in" in yv and "Pumpkin soup" in yv and 'class="mm"' in yv and yv.count('class="mm"') == 12
assert "Open Anna’s guest book" in yv
assert P.get("/calendar?view=year").status_code == 200
gy = P.get(f"/guests/Anna?view=year&year={y}").text
assert "Anna in" in gy and 'class="a' in gy and 'class="ystrip"' in gy

# ---- other people's cookbooks: Anna (the user) sees none of this
assert "Tom" not in A.get("/guests").text and "Hazelnuts" not in A.get("/guests/Anna").text
assert "really dislikes" not in A.get("/calendar?view=year&guest=Anna").text
with SessionLocal(info={"owner_id": AN}) as db:
    assert db.scalars(select(Guest)).all() == []

# ---- Claude connector
with SessionLocal(info={"owner_id": PH}) as db:
    ctx = mcp_server.Ctx(db, db.get(User, PH), "")
    call = lambda name, args: mcp_server.TOOLS[name]["fn"](ctx, args)
    out = call("get_guests", {})
    assert {g["name"] for g in out["guests"]} >= {"Anna", "Tom", "Lena", "Annabel"}
    anna = call("get_guests", {"name": "anna"})
    assert anna["name"] == "Anna" and len(anna["served"]) == 3 and anna["profile"][0]["label"] == "Mushrooms"
    p = call("plan_meal", {"day": (T + timedelta(days=4)).isoformat(), "recipe_id": R["Chocolate cake"], "guests": "Lena, Tom"})
    assert any("Lena allergic to eggs" in w for w in p["warnings"]) and any("Tom intolerant to lactose" in w for w in p["warnings"])
    u = call("update_guest", {"name": "Tom", "add": {"kind": "like", "label": "Beef stew", "strong": True}})
    assert [t["label"] for t in u["guest"]["profile"]] == ["Lactose", "Beef stew"]
    u = call("update_guest", {"name": "Tom", "remove_index": 1})
    assert len(u["guest"]["profile"]) == 1
    mp = call("get_meal_plan", {"days": 10})
    assert any(e["guests"] == "Lena, Tom" and e["warnings"] for e in mp["entries"])
    log = call("get_cooking_log", {"guest": "tom"})
    assert len(log["entries"]) >= 2

# ---- every page renders (no 500s) in all display modes
for mode in ("standard", "tablet", "epaper"):
    P.get(f"/display/{mode}?next=/")
    for path in ["/guests", "/guests/Anna", "/guests/Anna?view=year", "/guests/Nobody", "/planner",
                 f"/planner/pick?day={sat.isoformat()}", f"/planner/pick?day={sat.isoformat()}&who=Anna&q=soup",
                 "/calendar", "/calendar?view=year", f"/recipes/{R['Beef stew']}?for=Tom", "/export.json"]:
        r = P.get(path); assert r.status_code == 200, (mode, path, r.status_code)
print("guest book tests passed")
