from datetime import date
from urllib.parse import quote, unquote

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse

from .. import config, pantry
from ..actions import add_to_shopping
from ..db import set_setting, user_key
from ..web import current_user, db_session, flash, go, read_form, recipe_or_404, render, to_int

router = APIRouter()


PANTRY_COOKIE = "cookbook_pantry"


@router.get("/pantry", response_class=HTMLResponse)
def pantry_page(request: Request, have: str | None = None, add: str = "", remove: str = ""):
    """"What can I cook?": the person lists what they have, recipes come back sorted by what's missing."""
    with db_session() as db:
        user = current_user(request, db)
        terms = pantry.terms_from(unquote(request.cookies.get(PANTRY_COOKIE, "")) if have is None else have)
        if add or remove:  # chip added or removed: clean URL, remember on this device
            terms = [t for t in terms + [t for t in pantry.terms_from(add) if t not in terms]
                     if t != remove.strip().lower()]
            resp = go("/pantry?have=" + quote(", ".join(terms)))
        else:
            tiers, more = pantry.cook_from(db, terms)
            vocab = [n for n, _ in pantry.vocabulary(db)]
            have_words = [" ".join(pantry.words(t)) for t in terms]
            common = [n for n in vocab if " ".join(pantry.words(n)) not in have_words][:8]
            resp = render(request, "pantry.html", {
                "have": terms, "have_str": ", ".join(terms), "tiers": tiers, "more": more, "vocab": vocab,
                "common": common, "staples": pantry.staples(db), "cooked": pantry.last_cooked(db)}, user=user)
        resp.set_cookie(PANTRY_COOKIE, quote(", ".join(terms)), max_age=60 * 60 * 24 * 30, samesite="lax",
                        httponly=True, secure=config.SECURE_COOKIES)
        return resp


@router.post("/pantry/shopping")
async def pantry_shopping(request: Request):
    """Put what a recipe still needs (given what the person has) on the shopping list."""
    form = await read_form(request)
    terms = pantry.terms_from(str(form.get("have", "")))
    with db_session() as db:
        current_user(request, db)
        r = recipe_or_404(db, to_int(form.get("rid")) or 0)
        m = pantry.match_recipe(r, [pantry.words(t) for t in terms], terms,
                                [pantry.words(s) for s in pantry.staples(db)])
        for line in m.missing:
            add_to_shopping(db, line, 1.0, r.title)
        db.commit()
        n = len(m.missing)
        flash(request, f"Added {n} item{'s' if n != 1 else ''} for {r.title} to the shopping list.")
    return go("/pantry?have=" + quote(", ".join(terms)))


@router.post("/settings/pantry")
async def settings_pantry(request: Request):
    form = await read_form(request)
    with db_session() as db:
        user = current_user(request, db)
        key = user_key(pantry.STAPLES_KEY, user.id)
        if form.get("reset"):
            set_setting(db, key, "")
        else:
            set_setting(db, key, ", ".join(pantry.terms_from(str(form.get("staples", "")))))
        db.commit()
    flash(request, "Pantry staples saved.")
    return go(str(form.get("next") or "/settings#pantry"))


@router.get("/search.json")
def search_json(request: Request, q: str = ""):
    """Results for the quick find palette (press / on any page)."""
    with db_session() as db:
        current_user(request, db)
        return JSONResponse(pantry.quick_find(db, q[:100], date.today()))
