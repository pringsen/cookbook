import secrets

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import select

from .. import bread, meals
from .. import ingredients as ing
from ..db import MealPart, Recipe, SessionLocal, User
from ..web import bread_result, copy_image, current_user, db_session, flash, go, read_form, recipe_or_404, render

router = APIRouter()


@router.post("/recipes/{rid}/share")
async def recipe_share(request: Request, rid: int):
    """Turn the recipe's share link on (keeps an existing one) or off (old links stop working)."""
    form = await read_form(request)
    with db_session() as db:
        current_user(request, db)
        r = recipe_or_404(db, rid)
        if form.get("action") == "stop":
            r.share_token = None
            flash(request, "Sharing stopped. The old link doesn't work any more; copies people saved stay theirs.")
        elif not r.share_token:
            r.share_token = secrets.token_urlsafe(16)
            flash(request, "Share link created. Anyone who has an account here and gets the link can read the "
                           "recipe and save a copy in their own cookbook.")
        db.commit()
    return go(f"/recipes/{rid}#share")


def shared_recipe(token: str):
    """The recipe behind a share link, read from its owner's cookbook (read-only session), or 404."""
    src = SessionLocal(info={"all_owners": True})
    r = src.scalar(select(Recipe).where(Recipe.share_token == token)) if token and len(token) <= 40 else None
    if not r:
        src.close()
        raise HTTPException(404, "This share link doesn't work any more. Ask for a new one.")
    return src, r


@router.get("/s/{token}", response_class=HTMLResponse)
def shared_view(request: Request, token: str):
    with db_session() as db:
        user = current_user(request, db)
        src, r = shared_recipe(token)
        with src:
            owner = src.get(User, r.owner_id)
            mine = r.owner_id == user.id
            copies = [] if mine else list(db.scalars(select(Recipe).where(Recipe.shared_from_id == r.id)
                                                     .order_by(Recipe.id)))
            res, chapters = None, []
            if r.kind == "meal":
                chapters = meals.chapters(r)
                lines, steps = [], []
            elif r.kind == "bread":
                res = bread_result(r)
                lines, steps = ing.lines(bread.ingredients_text(res)), r.steps
            else:
                lines, steps = ing.lines(r.ingredients), r.steps
            return render(request, "shared.html", {
                "r": r, "owner": owner.name if owner else "someone", "mine": mine, "copies": copies,
                "lines": lines, "steps": steps, "res": res, "chapters": chapters, "token": token}, user=user)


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
            c = copy_recipe(db, r, user, owner.name if owner else "", {})
            db.commit()
    flash(request, f"Saved “{c.title}” in your cookbook. It's your own copy now: change it as you like.")
    return go(f"/recipes/{c.id}")
