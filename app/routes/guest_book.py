from datetime import date
from urllib.parse import quote, unquote

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import func, select

from .. import guests
from ..db import CookLog
from ..web import current_user, db_session, delete_image, flash, go, my_recipe_id, read_form, render, to_date, to_int

router = APIRouter()


@router.get("/guests", response_class=HTMLResponse)
def guest_book(request: Request):
    with db_session() as db:
        user = current_user(request, db)
        rows = []
        logs = db.scalars(select(CookLog).where(CookLog.served.any()).order_by(CookLog.cooked_on, CookLog.id)).all()
        for name in guests.known_names(db):
            mine = [l for l in logs if guests.has_name(l.guests, name)]
            rows.append({"name": name, "n": len(mine), "first": mine[0].cooked_on if mine else None,
                         "last": mine[-1] if mine else None, "guest": guests.get(db, name)})
        total = db.scalar(select(func.count(CookLog.id)))
        first = db.scalar(select(func.min(CookLog.cooked_on)))
        return render(request, "guests.html", {"rows": rows, "total": total, "since": first}, user=user)


@router.post("/guests/new")
async def guest_new(request: Request):
    form = await read_form(request)
    name = " ".join(str(form.get("name", "")).replace(",", " ").split())[:120]
    if not name:
        return go("/guests")
    with db_session() as db:
        current_user(request, db)
        guests.get_or_create(db, name)
        db.commit()
    return go(f"/guests/{quote(name)}")


@router.get("/guests/{name}", response_class=HTMLResponse)
def guest_page(request: Request, name: str, view: str = "", year: int | None = None):
    with db_session() as db:
        user = current_user(request, db)
        name = " ".join(unquote(name).split())
        gb = guests.book(db, name)
        if gb.guest:
            name = gb.guest.name
        elif gb.logs:
            name = next(n for n in guests.split_names(gb.logs[-1].guests) if n.lower() == name.lower())
        today = date.today()
        coming = []
        for e in guests.plans_for(db, name, today):
            coming.append((e, guests.warnings(e.recipe, [gb.guest]) if e.recipe and gb.guest else []))
        ctx = {"gb": gb, "name": name, "g": gb.guest, "coming": coming, "view": "year" if view == "year" else "meals",
               "favs": guests.favourites(gb.logs), "fresh": guests.never_served(db, gb.logs, gb.guest),
               "common_allergies": guests.COMMON_ALLERGIES, "common_intolerances": guests.COMMON_INTOLERANCES,
               "last": gb.logs[-1] if gb.logs else None}
        if ctx["view"] == "year":
            all_logs = db.scalars(select(CookLog).order_by(CookLog.cooked_on, CookLog.id)).all()
            y = year or (gb.logs[-1].cooked_on.year if gb.logs else today.year)
            ctx["yv"] = guests.year_view(all_logs, name, y)
        return render(request, "guest.html", ctx, user=user)


@router.post("/guests/{name}/traits")
async def guest_trait_add(request: Request, name: str):
    form = await read_form(request)
    name = " ".join(unquote(name).split())
    t = guests.parse_traits_form(form)
    with db_session() as db:
        current_user(request, db)
        if not t:
            flash(request, "Say what it is, e.g. “Eggs” or “Mushrooms”.", "error")
        else:
            g = guests.get_or_create(db, name)
            traits = [x for x in g.traits if not (x.get("kind") == t["kind"] and
                                                   x.get("label", "").lower() == t["label"].lower())]
            g.set_traits(traits + [t])
            db.commit()
    return go(f"/guests/{quote(name)}#table")


@router.post("/guests/{name}/traits/{i}/delete")
async def guest_trait_delete(request: Request, name: str, i: int):
    await read_form(request)
    name = " ".join(unquote(name).split())
    with db_session() as db:
        current_user(request, db)
        g = guests.get(db, name)
        if g and 0 <= i < len(g.traits):
            traits = g.traits
            traits.pop(i)
            g.set_traits(traits)
            db.commit()
    return go(f"/guests/{quote(name)}#table")


@router.post("/guests/{name}/notes")
async def guest_notes(request: Request, name: str):
    form = await read_form(request)
    name = " ".join(unquote(name).split())
    with db_session() as db:
        current_user(request, db)
        g = guests.get_or_create(db, name)
        g.notes = str(form.get("notes", "")).strip()[:2000]
        db.commit()
    return go(f"/guests/{quote(name)}#table")


@router.post("/calendar/new")
async def calendar_add(request: Request):
    form = await read_form(request)
    with db_session() as db:
        user = current_user(request, db)
        rid = my_recipe_id(db, to_int(form.get("recipe_id")))
        title = str(form.get("title", "")).strip()
        if not rid and not title:
            flash(request, "Pick a recipe or type what you cooked.", "error")
            return go("/calendar")
        d = to_date(form.get("cooked_on"), date.today())
        db.add(CookLog(recipe_id=rid, title=title, cooked_on=d, guests=str(form.get("guests", "")).strip(),
                       notes=str(form.get("notes", "")).strip(), rating=to_int(form.get("rating")),
                       user_id=user.id))
        db.commit()
    return go(f"/calendar?month={d.strftime('%Y-%m')}")


@router.post("/calendar/{lid}/delete")
async def calendar_delete(request: Request, lid: int):
    await read_form(request)
    with db_session() as db:
        current_user(request, db)
        l = db.get(CookLog, lid)
        m = l.cooked_on.strftime("%Y-%m") if l else ""
        if l:
            delete_image(l.photo)   # a bake's crumb photo
            db.delete(l)
            db.commit()
    return go(f"/calendar?month={m}")
