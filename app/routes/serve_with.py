from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import select

from .. import ai, bread, importer, meals
from ..db import ROLES, Cookbook, MealPart, Pairing, Recipe
from ..web import (
    ai_settings,
    current_user,
    db_session,
    dish_choices,
    flash,
    go,
    meal_context,
    my_pairing,
    read_form,
    recipe_or_404,
    render,
    to_int,
)

router = APIRouter()


def pairing_or_404(db, pid: int) -> Pairing:
    p = my_pairing(db, pid)
    if not p:
        raise HTTPException(404, "That idea doesn't exist any more.")
    return p


@router.post("/recipes/{rid}/pairings/add")
async def pairing_add(request: Request, rid: int):
    form = await read_form(request)
    with db_session() as db:
        current_user(request, db)
        r = recipe_or_404(db, rid)
        side = db.get(Recipe, to_int(form.get("side_id"))) if form.get("side_id") else None
        role = str(form.get("role", "Side"))
        if side and side.id != r.id and not any(p.side_id == side.id for p in r.pairings):
            db.add(Pairing(recipe_id=r.id, side_id=side.id, role=role if role in ROLES else "Side"))
            db.commit()
    return go(f"/recipes/{rid}#serve-with")


@router.post("/pairings/{pid}/delete")
async def pairing_delete(request: Request, pid: int):
    form = await read_form(request)
    with db_session() as db:
        current_user(request, db)
        p = pairing_or_404(db, pid)
        back = to_int(form.get("back")) or p.recipe_id
        db.delete(p)
        db.commit()
    return go(f"/recipes/{back}#serve-with")


@router.post("/pairings/{pid}/use")
async def pairing_use(request: Request, pid: int):
    """Put a "Serve with" dish into a meal: add it, or swap it for one of the meal's parts."""
    form = await read_form(request)
    with db_session() as db:
        current_user(request, db)
        p = pairing_or_404(db, pid)
        meal = recipe_or_404(db, to_int(form.get("meal_id"), 0))
        if meal.kind != "meal" or not p.side_id:
            raise HTTPException(400, "Only a recipe can be added to a meal.")
        swap = db.get(MealPart, to_int(form.get("part_id"))) if form.get("part_id") else None
        if swap and swap.meal_id == meal.id:
            old = swap.recipe_id
            swap.recipe_id, swap.servings = p.side_id, None
            if p.recipe_id == meal.id:   # the idea and the replaced dish trade places
                p.side_id, p.title = old, ""
            else:
                db.add(Pairing(recipe_id=meal.id, side_id=old, role=swap.role))
            msg = "Swapped."
        else:
            meal.parts.append(MealPart(recipe_id=p.side_id, role=p.role if p.role in ROLES else "Side",
                                       position=len(meal.parts)))
            msg = f"Added “{p.label}” to the meal."
        db.commit()
    flash(request, msg)
    return go(f"/recipes/{meal.id}")


@router.post("/recipes/{rid}/pairings/suggest")
async def pairing_suggest(request: Request, rid: int):
    await read_form(request)
    with db_session() as db:
        current_user(request, db)
        r = recipe_or_404(db, rid)
        key, model = ai_settings(db)
        existing = [p.label for p in meals.serve_with(r)] + [p.recipe.title for p in r.parts if p.recipe]
        try:
            ideas = await run_in_threadpool(ai.suggest_pairings, key, model, meals.ai_context(r), existing)
        except ai.AIError as e:
            flash(request, str(e), "error")
            return go(f"/recipes/{rid}#serve-with")
        for i in ideas:
            db.add(Pairing(recipe_id=r.id, title=i["title"], note=i["note"],
                           role=i["role"] if i["role"] in ROLES else "Side", source="ai"))
        db.commit()
    flash(request, f"{len(ideas)} new idea{'s' if len(ideas) != 1 else ''} from the AI.")
    return go(f"/recipes/{rid}#serve-with")


@router.post("/pairings/{pid}/draft")
async def pairing_draft(request: Request, pid: int):
    """Turn a "Serve with" idea into a recipe: the AI drafts it, you check and save it."""
    form = await read_form(request)
    with db_session() as db:
        user = current_user(request, db)
        p = pairing_or_404(db, pid)
        ctx_recipe = (db.get(Recipe, to_int(form.get("meal_id"))) if to_int(form.get("meal_id")) else None) or p.recipe
        key, model = ai_settings(db)
        cookbooks = db.scalars(select(Cookbook).order_by(Cookbook.name)).all()
        note = ""
        draft = importer.RecipeDraft(title=p.title, description=p.note)
        if key:
            try:
                draft = await run_in_threadpool(ai.draft_recipe, key, model, p.title, p.note,
                                                meals.ai_context(ctx_recipe), ctx_recipe.servings)
                note = f"Drafted by AI from the idea “{p.title}”. Check it, change anything, then save."
            except ai.AIError as e:
                note = f"The AI could not draft it ({e}). Write it yourself below."
        else:
            note = "Add an Anthropic API key under Settings to have the AI draft this. For now, write it yourself."
        return render(request, "recipe_form.html", {
            "recipe": None, "draft": draft, "cookbooks": cookbooks, "selected_cookbooks": set(),
            "kind": "standard", "bread_spec": bread.default_spec(), "import_note": note,
            "dishes": dish_choices(db), **meal_context(db, ctx_recipe.id, p.id)}, user=user)
