import json

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse
from sqlalchemy import select

from .. import ai, kitchen
from ..actions import drop_stale_suggestions
from ..db import Recipe, RecipeReview, Twist
from ..web import (
    Redirect,
    ai_settings,
    current_user,
    db_session,
    flash,
    go,
    latest_review,
    read_form,
    recipe_or_404,
    recipe_twists,
    render,
    to_int,
)

router = APIRouter()


def suggestible(r: Recipe) -> None:
    if r.kind == "meal":
        raise HTTPException(400, "Review and twists work on single recipes. Open one of the meal's dishes.")


def make_variation(db, r: Recipe, user, title: str, description: str, ingredients: list[str], steps: list[str],
                   minutes_delta: int = 0, note: str = "") -> Recipe:
    v = Recipe(title=title[:300] or r.title, description=description, servings=r.servings,
               prep_minutes=r.prep_minutes, cook_minutes=r.cook_minutes, notes=r.notes, tags=r.tags,
               kind=r.kind, bread=r.bread, created_by_id=user.id, variation_of_id=r.id)
    if minutes_delta:
        if v.cook_minutes is not None or v.prep_minutes is None:
            v.cook_minutes = max(0, (v.cook_minutes or 0) + minutes_delta)
        else:
            v.prep_minutes = max(0, v.prep_minutes + minutes_delta)
    if note:
        v.notes = (v.notes + "\n\n" if v.notes else "") + note
    kitchen.set_lines(v, ingredients, steps)
    if r.kind == "bread":
        v.ingredients = r.ingredients
    v.cookbooks = list(r.cookbooks)
    db.add(v)
    db.flush()
    return v


@router.post("/recipes/{rid}/review")
async def review_start(request: Request, rid: int):
    await read_form(request)
    with db_session() as db:
        current_user(request, db)
        r = recipe_or_404(db, rid)
        suggestible(r)
        key, model = ai_settings(db)
        try:
            data = await run_in_threadpool(ai.review_recipe, key, model, kitchen.ai_text(r))
        except ai.AIError as e:
            flash(request, str(e), "error")
            return go(f"/recipes/{rid}")
        for old in db.scalars(select(RecipeReview).where(RecipeReview.recipe_id == r.id)):
            db.delete(old)
        db.add(RecipeReview(recipe_id=r.id, data=json.dumps(kitchen.store_review(r, data), ensure_ascii=False),
                            basis=kitchen.basis(r)))
        db.commit()
    return go(f"/recipes/{rid}#review")


@router.post("/recipes/{rid}/review/clear")
async def review_clear(request: Request, rid: int):
    await read_form(request)
    with db_session() as db:
        current_user(request, db)
        r = recipe_or_404(db, rid)
        for old in db.scalars(select(RecipeReview).where(RecipeReview.recipe_id == r.id)):
            db.delete(old)
        db.commit()
    return go(f"/recipes/{rid}")


def review_selection(request: Request, db, r: Recipe, ids) -> tuple[dict, list[int]]:
    review = kitchen.review_data(latest_review(db, r), r)
    if not review:
        flash(request, "There is no current review for this recipe. Ask for a new one.", "error")
        raise Redirect(f"/recipes/{r.id}")
    wanted = {to_int(i) for i in ids}
    chosen = [n["id"] for n in review["notes"] if n["id"] in wanted]
    return review, chosen


@router.get("/recipes/{rid}/review/preview", response_class=HTMLResponse)
def review_preview(request: Request, rid: int):
    with db_session() as db:
        user = current_user(request, db)
        r = recipe_or_404(db, rid)
        review, chosen = review_selection(request, db, r, request.query_params.getlist("note"))
        if not chosen:
            flash(request, "Include at least one note to preview.", "error")
            return go(f"/recipes/{rid}#review")
        edits = kitchen.selected_edits(review, chosen)
        left, right, _, _ = kitchen.compare(r, edits)
        notes = [n for n in review["notes"] if n["id"] in chosen]
        return render(request, "compare.html", {
            "r": r, "left": left, "right": right, "mode": "review", "chosen": chosen, "notes": notes,
            "kicker": f"✦ Kitchen review · {len(chosen)} change{'s' if len(chosen) != 1 else ''}",
            "heading": r.title, "left_label": "Your recipe", "right_label": "✦ Improved",
            "back": f"/recipes/{r.id}#review", "back_label": "Back to the notes"}, user=user)


@router.post("/recipes/{rid}/review/apply")
async def review_apply(request: Request, rid: int):
    form = await read_form(request)
    with db_session() as db:
        user = current_user(request, db)
        r = recipe_or_404(db, rid)
        review, chosen = review_selection(request, db, r, form.getlist("note"))
        if not chosen:
            return go(f"/recipes/{rid}#review")
        _, _, new_ings, new_steps = kitchen.compare(r, kitchen.selected_edits(review, chosen))
        titles = "; ".join(n["title"] for n in review["notes"] if n["id"] in chosen)
        if form.get("mode") == "copy":
            v = make_variation(db, r, user, f"{r.title} (improved)", r.description, new_ings, new_steps,
                               note=f"Kitchen review changes: {titles}")
            db.commit()
            flash(request, f"Saved as “{v.title}”. Your original is unchanged.")
            return go(f"/recipes/{v.id}")
        db.add(kitchen.snapshot(r, f"Kitchen review: {titles}", "review", user))
        kitchen.set_lines(r, new_ings, new_steps)
        drop_stale_suggestions(db, r)
        db.commit()
    flash(request, "Recipe updated. The old version is under History, if you want it back.")
    return go(f"/recipes/{rid}")


@router.post("/recipes/{rid}/twists")
async def twists_suggest(request: Request, rid: int):
    form = await read_form(request)
    with db_session() as db:
        current_user(request, db)
        r = recipe_or_404(db, rid)
        suggestible(r)
        key, model = ai_settings(db)
        steer = str(form.get("steer", "")).strip()[:300]
        existing = [t.title for t in recipe_twists(db, r)] + [v.title for v in r.variations]
        try:
            raw = await run_in_threadpool(ai.suggest_twists, key, model, kitchen.ai_text(r), existing, steer)
        except ai.AIError as e:
            flash(request, str(e), "error")
            return go(f"/recipes/{rid}#twists")
        b, added = kitchen.basis(r), 0
        for t in raw:
            edits = kitchen.clean_edits(t.get("edits"), r)
            title = str(t.get("title", "")).strip()
            if not edits or not title:
                continue
            try:
                delta = int(t.get("minutes_delta") or 0)
            except (TypeError, ValueError):
                delta = 0
            db.add(Twist(recipe_id=r.id, title=title[:300], angle=str(t.get("angle", "")).strip()[:120],
                         summary=str(t.get("summary", "")).strip()[:600], minutes_delta=max(-600, min(600, delta)),
                         edits=json.dumps(edits, ensure_ascii=False), basis=b))
            added += 1
        db.commit()
    if not added:
        flash(request, "The AI had no usable twist this time. Try again or steer it.", "error")
    return go(f"/recipes/{rid}#twists")


def twist_or_404(db, tid: int) -> Twist:
    t = db.get(Twist, tid)
    if not t or not db.get(Recipe, t.recipe_id):
        raise HTTPException(404, "That twist doesn't exist any more.")
    return t


@router.get("/twists/{tid}", response_class=HTMLResponse)
def twist_preview(request: Request, tid: int):
    with db_session() as db:
        user = current_user(request, db)
        t = twist_or_404(db, tid)
        if t.variation_id:
            return go(f"/recipes/{t.variation_id}")
        r = t.recipe
        if not kitchen.twist_valid(t):
            flash(request, "The recipe changed since this twist was suggested. Ask for new twists.", "error")
            return go(f"/recipes/{r.id}#twists")
        left, right, _, _ = kitchen.compare(r, kitchen.twist_edits(t))
        kick = "✦ Twist" + (f" · {t.angle}" if t.angle else "")
        if t.minutes_delta:
            kick += f" · {'+' if t.minutes_delta > 0 else '−'}{abs(t.minutes_delta)} min"
        return render(request, "compare.html", {
            "r": r, "t": t, "left": left, "right": right, "mode": "twist", "kicker": kick, "heading": t.title,
            "summary": t.summary, "left_label": f"{r.title} · your recipe", "right_label": "✦ With the twist",
            "back": f"/recipes/{r.id}#twists", "back_label": "Back to the twists"}, user=user)


@router.post("/twists/{tid}/save")
async def twist_save(request: Request, tid: int):
    await read_form(request)
    with db_session() as db:
        user = current_user(request, db)
        t = twist_or_404(db, tid)
        if t.variation_id:
            return go(f"/recipes/{t.variation_id}")
        r = t.recipe
        if not kitchen.twist_valid(t):
            raise HTTPException(409, "The recipe changed since this twist was suggested.")
        _, _, new_ings, new_steps = kitchen.compare(r, kitchen.twist_edits(t))
        v = make_variation(db, r, user, t.title, t.summary or r.description, new_ings, new_steps,
                           t.minutes_delta, note=f"A twist on “{r.title}”: {t.summary}".strip())
        t.variation_id = v.id
        db.commit()
        flash(request, f"Saved “{v.title}” as a variation of “{r.title}”.")
        return go(f"/recipes/{v.id}")


@router.post("/twists/{tid}/apply")
async def twist_apply(request: Request, tid: int):
    await read_form(request)
    with db_session() as db:
        user = current_user(request, db)
        t = twist_or_404(db, tid)
        r = t.recipe
        if t.variation_id or not kitchen.twist_valid(t):
            raise HTTPException(409, "This twist can't be applied any more.")
        _, _, new_ings, new_steps = kitchen.compare(r, kitchen.twist_edits(t))
        db.add(kitchen.snapshot(r, f"Twist: {t.title}", "twist", user))
        kitchen.set_lines(r, new_ings, new_steps)
        if t.minutes_delta:
            if r.cook_minutes is not None or r.prep_minutes is None:
                r.cook_minutes = max(0, (r.cook_minutes or 0) + t.minutes_delta)
            else:
                r.prep_minutes = max(0, r.prep_minutes + t.minutes_delta)
        db.delete(t)
        drop_stale_suggestions(db, r)
        db.commit()
        rid = r.id
    flash(request, "Twist applied. The old version is under History, if you want it back.")
    return go(f"/recipes/{rid}")


@router.post("/twists/{tid}/delete")
async def twist_delete(request: Request, tid: int):
    await read_form(request)
    with db_session() as db:
        current_user(request, db)
        t = twist_or_404(db, tid)
        rid = t.recipe_id
        db.delete(t)
        db.commit()
    return go(f"/recipes/{rid}#twists")
