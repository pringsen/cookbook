from datetime import date, timedelta

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import select

from .. import guests
from ..actions import add_recipe_to_shopping
from ..db import CookLog, MealPlan, Recipe
from ..web import (
    MEALS,
    current_user,
    db_session,
    flash,
    go,
    my_recipe_id,
    read_form,
    render,
    to_date,
    to_int,
    warn_flash,
    week_start,
)

router = APIRouter()


@router.get("/planner", response_class=HTMLResponse)
def planner(request: Request, week: str = ""):
    with db_session() as db:
        user = current_user(request, db)
        ws = week_start(to_date(week, date.today()))
        days = [ws + timedelta(days=i) for i in range(7)]
        entries = db.scalars(select(MealPlan).where(MealPlan.day >= ws, MealPlan.day < ws + timedelta(days=7))
                             .order_by(MealPlan.id)).all()
        grid: dict[tuple, list] = {}
        for e in entries:
            grid.setdefault((e.day, e.meal), []).append(e)
        return render(request, "planner.html", {
            "days": days, "grid": grid, "meals": MEALS, "ws": ws, "warn": plan_warnings(db, entries),
            "prev_w": ws - timedelta(days=7), "next_w": ws + timedelta(days=7),
            "has_entries": bool(entries), "people": guests.known_names(db)}, user=user)


def plan_warnings(db, entries) -> dict[int, list]:
    """Planner entry id -> warnings for the people it is planned for."""
    out = {}
    for e in entries:
        names = guests.split_names(e.guests)
        if e.recipe and names:
            out[e.id] = guests.warnings(e.recipe, guests.profiles(db, names))
    return out


def pick_groups(db, people: list) -> dict[str, list]:
    """Every recipe sorted for this table: love / ok / swap / no, each with its notes."""
    groups: dict[str, list] = {"love": [], "ok": [], "swap": [], "no": []}
    for r in db.scalars(select(Recipe).order_by(Recipe.title)):
        notes = guests.summary(guests.check(r, people)) if people else []
        shown = [n for n in notes if n.warns or n.kind == "like"]
        groups[guests.verdict(notes)].append((r, shown))
    return groups


@router.get("/planner/pick", response_class=HTMLResponse)
def planner_pick(request: Request, day: str = "", meal: str = "dinner", who: str = "", add: str = "",
                 drop: str = "", q: str = "", recipe_id: int | None = None, partial: int = 0):
    """Add to the planner: say who is coming, then pick from recipes sorted by what suits them."""
    with db_session() as db:
        user = current_user(request, db)
        d = to_date(day, date.today())
        meal = meal if meal in MEALS else "dinner"
        names = [n for n in guests.split_names(who + "," + add) if n.lower() != drop.strip().lower()]
        people = guests.profiles(db, names)
        groups = pick_groups(db, people)
        if q.strip():
            ql = q.strip().lower()
            groups = {k: [x for x in v if ql in x[0].title.lower()] for k, v in groups.items()}
        picked, picked_notes, better = None, [], []
        rid = my_recipe_id(db, recipe_id)
        if rid:
            picked = db.get(Recipe, rid)
            picked_notes = guests.warnings(picked, people)
            better = (groups["love"] + groups["ok"])[:3]
        needs = [(n, g) for g in people for n in g.traits
                 if n.get("kind") in ("allergy", "intolerance") or (n.get("kind") == "dislike" and n.get("strong"))]
        loves = [(n, g) for g in people for n in g.traits if n.get("kind") == "like"]
        return render(request, "planner_pick.html", {
            "day": d, "meal": meal, "meals": MEALS, "names": names, "who": guests.join_names(names),
            "people": people, "known": [n for n in guests.known_names(db) if n.lower() not in
                                        {x.lower() for x in names}],
            "groups": groups, "q": q, "picked": picked, "picked_notes": picked_notes, "better": better,
            "needs": needs, "loves": loves, "partial": bool(partial),
            "back": f"/planner?week={week_start(d).isoformat()}"}, user=user)


@router.post("/planner/add")
async def planner_add(request: Request):
    form = await read_form(request)
    with db_session() as db:
        current_user(request, db)
        day = to_date(form.get("day"), date.today())
        rid = my_recipe_id(db, to_int(form.get("recipe_id")))
        note = str(form.get("note", "")).strip()
        meal = str(form.get("meal", "dinner"))
        who = guests.join_names(guests.split_names(str(form.get("guests", ""))))
        if rid or note:
            e = MealPlan(day=day, meal=meal if meal in MEALS else "dinner", recipe_id=rid, note=note,
                         servings=to_int(form.get("servings")), guests=who)
            db.add(e)
            db.commit()
            warn_flash(request, db, e)
    return go(f"/planner?week={week_start(day).isoformat()}")


@router.post("/planner/{pid}/guests")
async def planner_guests(request: Request, pid: int):
    form = await read_form(request)
    with db_session() as db:
        current_user(request, db)
        e = db.get(MealPlan, pid)
        if not e:
            return go("/planner")
        e.guests = guests.join_names(guests.split_names(str(form.get("guests", ""))))
        db.commit()
        warn_flash(request, db, e)
        return go(f"/planner?week={week_start(e.day).isoformat()}")


@router.post("/planner/{pid}/delete")
async def planner_delete(request: Request, pid: int):
    await read_form(request)
    with db_session() as db:
        current_user(request, db)
        e = db.get(MealPlan, pid)
        ws = week_start(e.day).isoformat() if e else ""
        if e:
            db.delete(e)
            db.commit()
    return go(f"/planner?week={ws}")


@router.post("/planner/{pid}/move")
async def planner_move(request: Request, pid: int):
    form = await read_form(request)
    with db_session() as db:
        current_user(request, db)
        e = db.get(MealPlan, pid)
        if e:
            e.day = to_date(form.get("day"), e.day)
            meal = str(form.get("meal", e.meal))
            e.meal = meal if meal in MEALS else e.meal
            db.commit()
            return go(f"/planner?week={week_start(e.day).isoformat()}")
    return go("/planner")


@router.post("/planner/{pid}/cooked")
async def planner_cooked(request: Request, pid: int):
    form = await read_form(request)
    with db_session() as db:
        user = current_user(request, db)
        e = db.get(MealPlan, pid)
        if not e:
            return go("/planner")
        e.cooked = True
        db.add(CookLog(recipe_id=e.recipe_id, title="" if e.recipe_id else e.note, cooked_on=e.day,
                       guests=str(form.get("guests", "")).strip() or e.guests, user_id=user.id))
        db.commit()
        flash(request, f"Logged “{e.label}” in your cooking calendar.")
        return go(f"/planner?week={week_start(e.day).isoformat()}")


@router.post("/planner/shopping")
async def planner_shopping(request: Request):
    form = await read_form(request)
    with db_session() as db:
        current_user(request, db)
        ws = week_start(to_date(form.get("week"), date.today()))
        entries = db.scalars(select(MealPlan).where(MealPlan.day >= ws, MealPlan.day < ws + timedelta(days=7),
                                                    MealPlan.recipe_id.is_not(None),
                                                    MealPlan.leftovers.is_(False))).all()
        n = sum(add_recipe_to_shopping(db, e.recipe, e.servings) for e in entries)
        db.commit()
    flash(request, f"Added ingredients from {len(entries)} planned meal{'s' if len(entries) != 1 else ''} "
                   f"to the shopping list ({n} lines, duplicates merged).")
    return go("/shopping")
