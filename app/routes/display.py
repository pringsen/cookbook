import secrets
from datetime import date, datetime, timedelta

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import select

from .. import bread, config, meals
from .. import ingredients as ing
from ..db import CookLog, MealPlan, Setting, ShoppingItem, User, bind_owner, set_setting, user_key
from ..web import (
    DISPLAY_MODES,
    MEALS,
    bread_result,
    current_user,
    db_session,
    display_mode,
    flash,
    go,
    read_form,
    recipe_or_404,
    render,
    to_int,
)

router = APIRouter()


@router.get("/display/{mode}")
def set_display(request: Request, mode: str, next: str = "/"):
    if mode not in DISPLAY_MODES:
        raise HTTPException(404)
    if not next.startswith("/") or next.startswith("//"):
        next = "/"
    resp = go(next)
    resp.set_cookie("cookbook_display", mode, max_age=60 * 60 * 24 * 365 * 5, samesite="lax",
                    secure=config.SECURE_COOKIES)
    return resp


@router.get("/recipes/{rid}/cook", response_class=HTMLResponse)
def cook_mode(request: Request, rid: int, step: int = 0, servings: int | None = None,
              piece_weight: float | None = None, total: float | None = None, view: str = ""):
    """Step-by-step view: step 0 = ingredients, 1..n = method steps. Works without JavaScript (paged links),
    which is what e-paper readers need; tablets get swipe/arrow keys and a screen wake lock via app.js."""
    with db_session() as db:
        user = current_user(request, db)
        r = recipe_or_404(db, rid)
        factor = servings / r.servings if servings and r.servings else 1.0
        res = None
        all_steps = meals.meal_steps(r) if r.kind == "meal" else r.steps
        if r.kind == "meal":
            lines = meals.meal_lines(r, servings)
        elif r.kind == "bread":
            res = bread_result(r, servings, piece_weight, total)
            lines = ing.lines(bread.ingredients_text(res))
        else:
            lines = [ing.scale_line(l, factor) for l in ing.lines(r.ingredients)]
        steps = [s for s in all_steps if not ing.is_header(s)]
        step = max(0, min(step, len(steps)))
        # Section header that applies to the current step, if any.
        section = ""
        n = 0
        for s in all_steps:
            if ing.is_header(s):
                section = ing.header_text(s)
            else:
                n += 1
                if n == step:
                    break
        # E-paper shows the whole recipe on one page by default (columns follow the screen size);
        # view=steps gives the one-step-per-screen mode, view=page the whole recipe in any mode.
        mode = display_mode(request)
        if view not in ("page", "steps"):
            view = "page" if mode == "epaper" else "steps"
        q = f"&servings={servings}" if servings else ""
        if res and piece_weight:
            q += f"&piece_weight={piece_weight:g}"
        if res and total:
            q += f"&total={total:g}"
        qb = q  # size only; the view links add their own view
        if mode == "epaper":
            q += "&view=steps"
        return render(request, "cook.html", {
            "r": r, "lines": lines, "steps": steps, "step": step, "total": len(steps),
            "section": section if step else "", "servings": servings or r.servings, "q": q, "res": res,
            "hide_nav": True, "view": view, "all_steps": all_steps, "qb": qb}, user=user)


def kiosk_owner(request: Request, db, token: str) -> int | None:
    """Whose kitchen display to show: the owner of a valid display link, else the signed-in person."""
    if token:
        for s in db.scalars(select(Setting).where(Setting.key.like("kiosk_token:%"))):
            if s.value and secrets.compare_digest(s.value, token):
                return to_int(s.key.split(":", 1)[1])
    uid = request.session.get("uid")
    return uid if uid and db.get(User, uid) else None


@router.get("/kitchen", response_class=HTMLResponse)
def kitchen_display(request: Request, token: str = "", refresh: int = 900, days: int = 3):
    """Read-only overview for a wall tablet or e-paper screen: today's and the next days' meals and the
    shopping list. Opens with a secret display link (no login needed) or when signed in."""
    with db_session() as db:
        owner = kiosk_owner(request, db, token)
        if not owner:
            if not token:
                current_user(request, db)  # redirects to login
            raise HTTPException(403, "This display link is not valid any more. Create a new one in Settings.")
        bind_owner(db, owner)
        today = date.today()
        mode = request.query_params.get("display") or display_mode(request)
        if "days" not in request.query_params and mode == "epaper":
            days = 7  # e-paper: CSS shows as many days as the screen has room for
        days = max(1, min(days, 7))
        plan = db.scalars(select(MealPlan).where(MealPlan.day >= today, MealPlan.day < today + timedelta(days=days))
                          .order_by(MealPlan.day)).all()
        by_day = {today + timedelta(days=i): [] for i in range(days)}
        for e in sorted(plan, key=lambda p: MEALS.index(p.meal) if p.meal in MEALS else 9):
            by_day[e.day].append(e)
        items = db.scalars(select(ShoppingItem).where(ShoppingItem.checked.is_(False))
                           .order_by(ShoppingItem.position)).all()
        last = db.scalars(select(CookLog).order_by(CookLog.cooked_on.desc(), CookLog.id.desc())
                          .limit(6 if mode == "epaper" else 3)).all()
        # "Cooking today": the next uncooked recipe planned for today (dinner first), shown in full on
        # displays with room for it.
        todays = [e for e in by_day.get(today, []) if e.recipe and not e.cooked]
        todays.sort(key=lambda e: 0 if e.meal == "dinner" else 1)
        feature, feature_lines, feature_steps = None, [], []
        if todays:
            e = todays[0]
            feature = e
            feature_steps = meals.meal_steps(e.recipe) if e.recipe.kind == "meal" else e.recipe.steps
            if e.recipe.kind == "meal":
                feature_lines = meals.meal_lines(e.recipe, e.servings)
            elif e.recipe.kind == "bread":
                feature_lines = ing.lines(bread.ingredients_text(bread_result(e.recipe, e.servings)))
            else:
                f = e.servings / e.recipe.servings if e.servings and e.recipe.servings else 1.0
                feature_lines = [ing.scale_line(l, f) for l in ing.lines(e.recipe.ingredients)]
        return render(request, "kitchen.html", {
            "feature": feature, "feature_lines": feature_lines, "feature_steps": feature_steps,
            "by_day": by_day, "items": items, "last": last, "now": datetime.now(),
            "refresh": max(60, refresh) if refresh else 0, "token": token, "mode": mode,
            "signed_in": bool(request.session.get("uid"))})


@router.post("/settings/kiosk")
async def settings_kiosk(request: Request):
    form = await read_form(request)
    with db_session() as db:
        user = current_user(request, db)
        key = user_key("kiosk_token", user.id)
        if form.get("action") == "revoke":
            set_setting(db, key, "")
            flash(request, "Display link turned off.")
        else:
            set_setting(db, key, secrets.token_urlsafe(24))
            flash(request, "New display link created. Old links stop working.")
        db.commit()
    return go("/settings#display")


@router.get("/levain", response_class=HTMLResponse)
def levain_calculator(request: Request, target: float = 45, s: float = 1, w: float = 3, f: float = 5,
                      h: float = 100):
    """Stand-alone sourdough levain build calculator (target weight + feed ratio + starter hydration)."""
    with db_session() as db:
        user = current_user(request, db)
        b = bread.levain_build(target, s, w, f, h)
        return render(request, "levain.html", {"b": b, "target": target, "s": s, "w": w, "f": f, "h": h},
                      user=user)
