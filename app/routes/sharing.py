import secrets
from datetime import datetime, timedelta
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import select

from .. import bread, meals, oauth
from .. import ingredients as ing
from ..db import MealPart, Recipe, RecipeShare, SessionLocal, User, bind_owner
from ..web import (
    bread_result, copy_image, current_user, db_session, flash, go, read_form, recipe_or_404, render,
)

router = APIRouter()

EXPIRY_DAYS = {"7": 7, "30": 30}


@router.post("/recipes/{rid}/share")
async def recipe_share(request: Request, rid: int):
    """Turn the recipe's share link on (keeps an existing one), change who can open it, or turn it off."""
    form = await read_form(request)
    action = form.get("action")
    with db_session() as db:
        current_user(request, db)
        r = recipe_or_404(db, rid)
        if action == "stop":
            r.share_token = None
            r.share = None
            flash(request, "Sharing stopped. The old link doesn't work any more; copies people saved stay theirs.")
        else:
            new = not r.share_token
            if new:
                r.share_token = secrets.token_urlsafe(16)
            s = r.share or RecipeShare()
            r.share = s
            public = form.get("who") == "anyone"
            if new or (public and not s.public):
                s.created_at = datetime.now()   # "opened N times since ..." counts from here
                s.views, s.last_view_at = 0, None
            s.public = public
            s.show_photo = bool(form.get("show_photo"))
            s.show_notes = bool(form.get("show_notes"))
            exp = form.get("expires", "")
            if exp in EXPIRY_DAYS:
                s.expires_at = datetime.now() + timedelta(days=EXPIRY_DAYS[exp])
            elif exp != "keep":
                s.expires_at = None
            if new:
                flash(request, "Share link created. " + (
                    "Anyone who gets the link can read the recipe, no sign-in needed." if public else
                    "Anyone who has an account here and gets the link can read the recipe and save a copy."))
            else:
                flash(request, "Share settings saved.")
        db.commit()
    return go(f"/recipes/{rid}#share")


def shared_recipe(token: str):
    """The recipe behind a share link, read from its owner's cookbook (read-only session), or 404."""
    src = SessionLocal(info={"all_owners": True})
    r = src.scalar(select(Recipe).where(Recipe.share_token == token)) if token and len(token) <= 40 else None
    if not r:
        src.close()
        raise HTTPException(404, "This share link doesn't work any more. Ask for a new one.")
    if r.share and r.share.expired:
        src.close()
        raise HTTPException(404, "This share link has expired. Ask for a new one.")
    return src, r


def signed_in(request: Request, db) -> User | None:
    """The person signed in on this device, or None (a public link works without an account)."""
    uid = request.session.get("uid")
    user = db.get(User, uid) if uid else None
    if user is None or user.status != "active":
        return None
    bind_owner(db, user.id)
    return user


def count_view(recipe_id: int, owner_id: int) -> None:
    with SessionLocal() as w:
        bind_owner(w, owner_id)
        s = w.get(RecipeShare, recipe_id)
        if s:
            s.views = (s.views or 0) + 1
            s.last_view_at = datetime.now()
            w.commit()


def recipe_content(r: Recipe, servings: int | None) -> dict:
    res, chapters, lines, steps, factor = None, [], [], [], 1.0
    if r.kind == "meal":
        chapters = meals.chapters(r, servings)
    elif r.kind == "bread":
        res = bread_result(r, servings)
        lines, steps = ing.lines(bread.ingredients_text(res)), r.steps
    else:
        if servings and r.servings:
            factor = servings / r.servings
        lines, steps = [ing.scale_line(line, factor) for line in ing.lines(r.ingredients)], r.steps
    return {"res": res, "chapters": chapters, "lines": lines, "steps": steps,
            "servings": res.pieces if res else (servings or r.servings)}


@router.get("/s/{token}", response_class=HTMLResponse)
def shared_view(request: Request, token: str, servings: int | None = None):
    servings = servings if servings and 0 < servings <= 200 else None
    with db_session() as db:
        src, r = shared_recipe(token)
        with src:
            share = r.share
            public = bool(share and share.public)
            user = signed_in(request, db) if public else current_user(request, db)
            owner = src.get(User, r.owner_id)
            mine = bool(user and r.owner_id == user.id)
            copies = [] if mine or not user else list(
                db.scalars(select(Recipe).where(Recipe.shared_from_id == r.id).order_by(Recipe.id)))
            ctx = {"r": r, "owner": owner.name if owner else "someone", "mine": mine, "copies": copies,
                   "token": token, "card": public, "show_photo": True, "show_notes": True, **recipe_content(r, servings)}
            if not public:
                return render(request, "shared.html", ctx, user=user)
            if not mine and not servings:   # a tap on − / + is the same visit
                count_view(r.id, r.owner_id)
            base = oauth.base_url(request)
            ctx.update(share=share, page_url=f"{base}/s/{token}", base_url=base, hide_nav=True,
                       show_photo=share.show_photo and bool(r.image), show_notes=share.show_notes,
                       login_url="/login?next=" + quote(f"/s/{token}", safe="/"))
            resp = render(request, "shared_card.html", ctx, user=user)
    resp.headers["X-Robots-Tag"] = "noindex, nofollow"
    resp.headers["Referrer-Policy"] = "no-referrer"
    resp.headers["Cache-Control"] = "private, no-store"
    return resp


def copy_recipe(db, src: Recipe, user: User, owner_name: str, done: dict[int, Recipe]) -> Recipe:
    """A copy of someone's recipe in this person's cookbook. A meal brings copies of its dishes along."""
    if src.id in done:
        return done[src.id]
    c = Recipe(title=src.title, description=src.description, servings=src.servings, prep_minutes=src.prep_minutes,
               cook_minutes=src.cook_minutes, ingredients=src.ingredients, instructions=src.instructions,
               notes=src.notes, tags=src.tags, source_url=src.source_url, image=copy_image(src.image),
               kind=src.kind, bread=src.bread, serve_at=src.serve_at, created_by_id=user.id,
               shared_by=owner_name[:120], shared_from_id=src.id)
    db.add(c)
    db.flush()
    done[src.id] = c
    for p in src.parts:
        if p.recipe and p.recipe.kind != "meal":
            dish = copy_recipe(db, p.recipe, user, owner_name, done)
            c.parts.append(MealPart(recipe_id=dish.id, role=p.role, position=p.position, servings=p.servings))
    return c


@router.post("/s/{token}/save")
async def shared_save(request: Request, token: str):
    await read_form(request)
    with db_session() as db:
        user = current_user(request, db)
        src, r = shared_recipe(token)
        with src:
            if r.owner_id == user.id:
                return go(f"/recipes/{r.id}")
            owner = src.get(User, r.owner_id)
            done: dict[int, Recipe] = {}
            c = copy_recipe(db, r, user, owner.name if owner else "", done)
            if r.share and r.share.public and not r.share.show_notes:
                for d in done.values():
                    d.notes = ""   # the owner kept their notes out of the public link
            db.commit()
    flash(request, f"Saved “{c.title}” in your cookbook. It's your own copy now: change it as you like.")
    return go(f"/recipes/{c.id}")
