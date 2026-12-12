import io
import json
import uuid
from datetime import date

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse
from PIL import Image, ImageOps
from sqlalchemy import or_, select

from .. import bakelog, bread, config, guests, importer, kitchen, meals, photos
from .. import ingredients as ing
from ..actions import add_to_shopping, recipe_change
from ..db import ROLES, Cookbook, CookLog, MealPart, MealPlan, Pairing, Recipe
from ..web import (
    MEALS,
    _float,
    ai_settings,
    bread_result,
    current_user,
    db_session,
    delete_image,
    dish_choices,
    flash,
    go,
    latest_review,
    meal_context,
    my_pairing,
    read_form,
    recipe_or_404,
    recipe_twists,
    render,
    share_url,
    to_date,
    to_int,
    version_count,
    warn_flash,
    week_start,
)

router = APIRouter()


@router.get("/recipes", response_class=HTMLResponse)
def recipe_list(request: Request, q: str = "", tag: str = "", fav: int = 0, sort: str = "title", kind: str = ""):
    with db_session() as db:
        user = current_user(request, db)
        stmt = select(Recipe)
        if q:
            like = f"%{q}%"
            stmt = stmt.where(or_(Recipe.title.ilike(like), Recipe.tags.ilike(like),
                                  Recipe.ingredients.ilike(like), Recipe.description.ilike(like)))
        if tag:
            stmt = stmt.where(Recipe.tags.ilike(f"%{tag}%"))
        if fav:
            stmt = stmt.where(Recipe.favorite.is_(True))
        if kind in ("bread", "meal"):
            stmt = stmt.where(Recipe.kind == kind)
        order = {"new": Recipe.created_at.desc(), "rating": Recipe.rating.desc().nulls_last()}.get(sort, Recipe.title)
        recipes = db.scalars(stmt.order_by(order, Recipe.title)).all()
        if tag:  # exact tag match after the coarse SQL filter
            recipes = [r for r in recipes if tag.lower() in (t.lower() for t in r.tag_list)]
        all_tags = sorted({t for r in db.scalars(select(Recipe)).all() for t in r.tag_list}, key=str.lower)
        return render(request, "recipes.html", {"recipes": recipes, "q": q, "tag": tag, "fav": fav,
                                                "sort": sort, "all_tags": all_tags, "kind": kind}, user=user)


@router.get("/recipes/new", response_class=HTMLResponse)
def recipe_new(request: Request, cookbook: int | None = None, kind: str = "standard", meal: int | None = None,
               role: str = "", pairing: int | None = None, title: str = ""):
    with db_session() as db:
        user = current_user(request, db)
        cookbooks = db.scalars(select(Cookbook).order_by(Cookbook.name)).all()
        draft = importer.RecipeDraft(title=title) if title else None
        return render(request, "recipe_form.html", {
            "recipe": None, "draft": draft, "cookbooks": cookbooks,
            "selected_cookbooks": {cookbook} if cookbook else set(),
            "kind": kind if kind in ("bread", "meal") else "standard", "bread_spec": bread.default_spec(),
            "dishes": dish_choices(db), **meal_context(db, meal, pairing, role)}, user=user)


def apply_form(db, r: Recipe, form) -> None:
    r.title = str(form.get("title", "")).strip()[:300] or "Untitled recipe"
    r.description = str(form.get("description", "")).strip()
    r.servings = to_int(form.get("servings"))
    r.prep_minutes = to_int(form.get("prep_minutes"))
    r.cook_minutes = to_int(form.get("cook_minutes"))
    r.ingredients = "\n".join(ing.lines(str(form.get("ingredients", ""))))
    r.instructions = "\n".join(ing.lines(str(form.get("instructions", ""))))
    r.notes = str(form.get("notes", "")).strip()
    r.tags = ", ".join(t.strip() for t in str(form.get("tags", "")).split(",") if t.strip())[:500]
    r.source_url = str(form.get("source_url", "")).strip()[:1000]
    r.rating = to_int(form.get("rating"))
    kind = form.get("kind")
    r.kind = kind if kind in ("bread", "meal") else "standard"
    if r.kind == "meal":
        r.ingredients = ""  # the parts hold the ingredients
        r.serve_at = str(form.get("serve_at", "")).strip()[:5] if meals.parse_time(str(form.get("serve_at", ""))) else ""
        set_parts(db, r, form)
    elif r.parts:
        r.parts.clear()
    if r.kind == "bread":
        spec = bread.from_form(form)
        res = bread.compute(spec)
        r.bread = bread.dump(spec)
        r.servings = spec["pieces"]
        r.ingredients = bread.ingredients_text(res)  # totals, for search / shopping list / cook mode
    ids = [to_int(x) for x in form.getlist("cookbooks")]
    r.cookbooks = list(db.scalars(select(Cookbook).where(Cookbook.id.in_([i for i in ids if i])))) if ids else []


def set_parts(db, meal: Recipe, form) -> None:
    """Replace a meal's parts with the rows of the editor (role, recipe, optional servings)."""
    roles, rids, srv = form.getlist("part_role"), form.getlist("part_recipe"), form.getlist("part_servings")
    rows = []
    for i, rid in enumerate(rids):
        rid = to_int(rid)
        dish = db.get(Recipe, rid) if rid else None
        if not dish or dish.kind == "meal" or dish.id == meal.id:
            continue
        role = str(roles[i]) if i < len(roles) and str(roles[i]) in ROLES else "Side"
        rows.append((dish.id, role, to_int(srv[i]) if i < len(srv) else None))
    meal.parts.clear()
    db.flush()
    for pos, (rid, role, s) in enumerate(rows):
        meal.parts.append(MealPart(recipe_id=rid, role=role, position=pos, servings=s))


def store_image(img: Image.Image, max_side: int) -> str:
    img = img.copy()
    img.thumbnail((max_side, max_side))
    name = f"{uuid.uuid4().hex}.jpg"
    img.save(config.UPLOAD_DIR / name, "JPEG", quality=88 if max_side > 1600 else 85)
    return name


def upload_path(name: str):
    if not name or "/" in name or ".." in name:
        return None
    p = config.UPLOAD_DIR / name
    return p if p.is_file() else None


async def apply_image(r: Recipe, form) -> None:
    """Photo field of the recipe form. With the photo editor (v1.16) the form also sends `image_edit`: the crop and
    rotation to apply to the photo as pasted or chosen (or, without a new photo, to the original kept from last
    time). The original is kept in image_original so the edit can be changed later; see photos.py."""
    upload = form.get("image")
    data = b""
    if upload is not None and getattr(upload, "filename", ""):
        data = await upload.read()
    if form.get("remove_image"):
        for name in {r.image, r.image_original}:
            delete_image(name)
        r.image, r.image_original, r.image_edit = "", "", ""
    edit = photos.parse(form.get("image_edit"))
    if data:
        try:
            img = Image.open(io.BytesIO(data))
            img = ImageOps.exif_transpose(img).convert("RGB")
        except Exception:
            raise HTTPException(400, "That file doesn't look like an image.")
        old = {r.image, r.image_original}
        if edit is None:
            r.image, r.image_original, r.image_edit = store_image(img, 1600), "", ""
        else:
            r.image_original = store_image(img, photos.MAX_ORIGINAL)
            r.image = store_image(photos.apply(img, edit), photos.MAX_FINAL)
            r.image_edit = json.dumps(edit)
        for name in old:
            delete_image(name)
        return
    if not r.image and form.get("image_existing"):
        name = str(form.get("image_existing"))
        if upload_path(name):
            r.image = name
    if edit is not None and r.image:
        src = r.image_original if upload_path(r.image_original) else r.image
        path = upload_path(src)
        if not path:
            return
        try:
            final = store_image(photos.apply(photos.load(path), edit), photos.MAX_FINAL)
        except Exception:
            raise HTTPException(400, "That photo couldn't be edited.")
        if r.image != src:
            delete_image(r.image)
        r.image, r.image_original, r.image_edit = final, src, json.dumps(edit)


@router.post("/recipes/new")
async def recipe_create(request: Request):
    form = await read_form(request)
    with db_session() as db:
        user = current_user(request, db)
        r = Recipe(created_by_id=user.id)
        apply_form(db, r, form)
        await apply_image(r, form)
        db.add(r)
        db.flush()
        back = link_new_dish(db, r, form)
        db.commit()
        flash(request, f"Saved “{r.title}”." + (" Added to the meal." if back and form.get("after", "add") != "keep" and form.get("for_meal") else ""))
        return go(back or f"/recipes/{r.id}")


def link_new_dish(db, r: Recipe, form) -> str:
    """After saving a recipe written for a meal or from a "Serve with" idea: link it where it belongs.
    Returns the page to go back to (the meal), or ''."""
    pairing = my_pairing(db, to_int(form.get("pairing_id")))
    if pairing:
        pairing.side_id, pairing.title = r.id, r.title
    pair_for = db.get(Recipe, to_int(form.get("pair_for"))) if form.get("pair_for") else None
    if pair_for and not pairing and pair_for.id != r.id:
        db.add(Pairing(recipe_id=pair_for.id, side_id=r.id, role=str(form.get("role") or "Side")))
    meal = db.get(Recipe, to_int(form.get("for_meal"))) if form.get("for_meal") else None
    if not meal or meal.kind != "meal":
        return f"/recipes/{pair_for.id}" if pair_for else ""
    role = str(form.get("role", "Side"))
    role = role if role in ROLES else "Side"
    after = str(form.get("after", "add"))
    if after.startswith("replace:"):
        part = db.get(MealPart, to_int(after.split(":", 1)[1]))
        if part and part.meal_id == meal.id:
            # the replaced dish stays around as an alternative
            if not any(p.side_id == part.recipe_id for p in meal.pairings):
                db.add(Pairing(recipe_id=meal.id, side_id=part.recipe_id, role=part.role))
            part.recipe_id, part.servings = r.id, None
    elif after == "add":
        meal.parts.append(MealPart(recipe_id=r.id, role=role, position=len(meal.parts)))
    elif not pairing:  # keep: remember it as an alternative for this meal
        db.add(Pairing(recipe_id=meal.id, side_id=r.id, role=role))
    if form.get("pair_main"):
        for p in meal.parts:
            if p.role == "Main" and p.recipe_id != r.id and not any(x.side_id == r.id for x in p.recipe.pairings):
                db.add(Pairing(recipe_id=p.recipe_id, side_id=r.id, role=role))
    return f"/recipes/{meal.id}"


@router.get("/recipes/{rid}", response_class=HTMLResponse)
def recipe_view(request: Request, rid: int, servings: int | None = None, piece_weight: float | None = None,
                total: float | None = None, bake: int | None = None):
    with db_session() as db:
        user = current_user(request, db)
        r = recipe_or_404(db, rid)
        if r.kind == "meal":
            return meal_view(request, db, user, r, servings)
        factor = 1.0
        res = None
        if r.kind == "bread":
            res = bread_result(r, servings, piece_weight, total)
            lines = ing.lines(bread.ingredients_text(res))
            servings = res.pieces
        else:
            if servings and r.servings:
                factor = servings / r.servings
            lines = [ing.scale_line(l, factor) for l in ing.lines(r.ingredients)]
        cookbooks = db.scalars(select(Cookbook).order_by(Cookbook.name)).all()
        review = kitchen.review_data(latest_review(db, r), r)
        table = guest_table(request, db, r, lines)
        bakes = bake_log(r, bake) if r.kind == "bread" else None
        return render(request, "recipe.html", {
            "r": r, "lines": lines, "servings": servings or r.servings, "factor": factor, "res": res,
            "piece_weight": piece_weight, "total": total,
            "cookbooks": cookbooks, "logs": r.logs[:10], "times_cooked": len(r.logs),
            "meals": MEALS, "ideas": meals.serve_with(r), "dishes": dish_choices(db, r.id),
            "in_meals": in_meals(db, r), "ai_ready": bool(ai_settings(db)[0]),
            "review": review, "notes_at": kitchen.notes_at(review),
            "marks": kitchen.marks(review, r, scaled=factor != 1),
            "twists": recipe_twists(db, r), "version_count": version_count(db, r),
            "share_url": share_url(request, r), "table": table,
            "people": guests.known_names(db), "bakes": bakes}, user=user)


def bake_log(r: Recipe, edit_id: int | None) -> dict:
    """The bake log under a bread's method (v1.18): the bakes, the log form (a new bake filled in from the recipe
    and the last bake, or the bake being changed), and the hydration tip."""
    es = bakelog.entries(r.logs)
    res = bread.compute(bread.load(r.bread))
    show, same = bakelog.columns(es)
    edit = next((e for e in es if e.log.id == edit_id), None)
    if edit:
        form = {k: bakelog.fmt(k, v).replace(f" {bakelog.UNIT[k]}", "") if k in bakelog.NUMERIC else v
                for k, v in edit.values.items() if k in bakelog.KEYS}
    else:
        form = bakelog.prefill(es, res)
    return {"entries": es, "show": show, "same": same, "edit": edit, "form": form,
            "fields": bakelog.FIELDS, "tip": bakelog.tip(es, res),
            "any_data": any(bakelog.has_data(e.log) for e in es)}


def guest_table(request: Request, db, r: Recipe, lines: list[str]) -> dict | None:
    """Who this recipe is being cooked for: ?for=Anna,Tom, else the next time it is planned with guests.
    Returns the people, their notes per ingredient line, and the plan entry it came from."""
    want = request.query_params.get("for")
    plan = None
    if want is None:
        plan = db.scalars(select(MealPlan).where(MealPlan.recipe_id == r.id, MealPlan.day >= date.today(),
                                                 MealPlan.cooked.is_(False), MealPlan.served.any())
                          .order_by(MealPlan.day, MealPlan.id).limit(1)).first()
        want = plan.guests if plan else ""
    names = guests.split_names(want)
    if not names:
        return None
    people = guests.profiles(db, names)
    notes = [n for n in guests.check(r, people, lines) if n.warns]
    by_line: dict[int, list] = {}
    for n in notes:
        if n.index >= 0:
            by_line.setdefault(n.index, []).append(n)
    return {"names": names, "who": ", ".join(names), "plan": plan, "people": people, "by_line": by_line,
            "whole": [n for n in notes if n.index < 0], "summary": guests.summary(notes),
            "steer": "Make it suit these guests: " + "; ".join(
                f"{n.guest} {n.text}" for n in guests.summary(notes) if n.kind != "like")[:290]}


def in_meals(db, r: Recipe) -> list[Recipe]:
    return list(db.scalars(select(Recipe).join(MealPart, MealPart.meal_id == Recipe.id)
                           .where(MealPart.recipe_id == r.id).distinct().order_by(Recipe.title)))


def meal_view(request: Request, db, user, r: Recipe, servings: int | None):
    serve_at = request.query_params.get("serve") or r.serve_at
    plan, missing = meals.game_plan(r, serve_at)
    total, hands_on = meals.meal_minutes(r)
    cookbooks = db.scalars(select(Cookbook).order_by(Cookbook.name)).all()
    return render(request, "meal.html", {
        "r": r, "chapters": meals.chapters(r, servings), "servings": servings or r.servings,
        "plan": plan, "missing": missing, "serve_at": serve_at if meals.parse_time(serve_at) else "",
        "total": total, "hands_on": hands_on, "ideas": meals.serve_with(r), "dishes": dish_choices(db, r.id),
        "ai_ready": bool(ai_settings(db)[0]), "cookbooks": cookbooks, "logs": r.logs[:10],
        "times_cooked": len(r.logs), "meals": MEALS, "share_url": share_url(request, r)}, user=user)


@router.get("/recipes/{rid}/edit", response_class=HTMLResponse)
def recipe_edit(request: Request, rid: int):
    with db_session() as db:
        user = current_user(request, db)
        r = recipe_or_404(db, rid)
        cookbooks = db.scalars(select(Cookbook).order_by(Cookbook.name)).all()
        return render(request, "recipe_form.html", {
            "recipe": r, "draft": None, "cookbooks": cookbooks,
            "selected_cookbooks": {c.id for c in r.cookbooks},
            "kind": r.kind, "bread_spec": bread.load(r.bread), "dishes": dish_choices(db, r.id)}, user=user)


@router.post("/recipes/{rid}/edit")
async def recipe_update(request: Request, rid: int):
    form = await read_form(request)
    with db_session() as db:
        user = current_user(request, db)
        r = recipe_or_404(db, rid)
        with recipe_change(db, r, "Edited", "edit", user):
            apply_form(db, r, form)
            await apply_image(r, form)
        db.commit()
        flash(request, "Changes saved.")
        return go(f"/recipes/{r.id}")


@router.post("/recipes/{rid}/delete")
async def recipe_delete(request: Request, rid: int):
    await read_form(request)
    with db_session() as db:
        current_user(request, db)
        r = recipe_or_404(db, rid)
        delete_image(r.image)
        delete_image(r.image_original)
        title = r.title
        for l in r.logs:  # keep the name in the cooking calendar
            l.title = l.title or title
        db.delete(r)
        db.commit()
    flash(request, f"Deleted “{title}”.")
    return go("/recipes")


@router.post("/recipes/{rid}/favorite")
async def recipe_favorite(request: Request, rid: int):
    await read_form(request)
    with db_session() as db:
        current_user(request, db)
        r = recipe_or_404(db, rid)
        r.favorite = not r.favorite
        db.commit()
        return go(f"/recipes/{rid}")


@router.post("/recipes/{rid}/cookbooks")
async def recipe_cookbooks(request: Request, rid: int):
    form = await read_form(request)
    with db_session() as db:
        current_user(request, db)
        r = recipe_or_404(db, rid)
        ids = [to_int(x) for x in form.getlist("cookbooks")]
        r.cookbooks = list(db.scalars(select(Cookbook).where(Cookbook.id.in_([i for i in ids if i])))) if ids else []
        db.commit()
        flash(request, "Cookbooks updated.")
        return go(f"/recipes/{rid}")


@router.post("/recipes/{rid}/shopping")
async def recipe_to_shopping(request: Request, rid: int):
    form = await read_form(request)
    with db_session() as db:
        current_user(request, db)
        r = recipe_or_404(db, rid)
        servings = to_int(form.get("servings"))
        if r.kind == "meal":
            picked_m = set(form.getlist("item"))
            n = 0
            for c in meals.chapters(r, servings):
                for i, line in enumerate(c.lines):
                    if (form.get("all") or f"{c.part.id}:{i}" in picked_m) and not ing.is_header(line):
                        add_to_shopping(db, line, 1.0, f"{r.title} · {c.r.title}")
                        n += 1
            db.commit()
            flash(request, f"Added {n} item{'s' if n != 1 else ''} to the shopping list.")
            return go(f"/recipes/{rid}" + (f"?servings={servings}" if servings else ""))
        picked = {to_int(x) for x in form.getlist("item")}
        factor = servings / r.servings if servings and r.servings else 1.0
        all_lines = ing.lines(r.ingredients)
        if r.kind == "bread":  # amounts already resized by the bread calculator
            res = bread_result(r, servings, _float(form.get("piece_weight")), _float(form.get("total")))
            all_lines, factor = ing.lines(bread.ingredients_text(res)), 1.0
        n = 0
        for i, line in enumerate(all_lines):
            if i in picked and not ing.is_header(line):
                add_to_shopping(db, line, factor, r.title)
                n += 1
        db.commit()
    flash(request, f"Added {n} item{'s' if n != 1 else ''} to the shopping list.")
    return go(f"/recipes/{rid}" + (f"?servings={servings}" if servings else ""))


@router.post("/recipes/{rid}/cooked")
async def recipe_cooked(request: Request, rid: int):
    form = await read_form(request)
    with db_session() as db:
        user = current_user(request, db)
        r = recipe_or_404(db, rid)
        db.add(CookLog(recipe_id=r.id, cooked_on=to_date(form.get("cooked_on"), date.today()),
                       guests=str(form.get("guests", "")).strip(), notes=str(form.get("notes", "")).strip(),
                       rating=to_int(form.get("rating")), user_id=user.id))
        db.commit()
    flash(request, "Added to your cooking calendar.")
    return go(f"/recipes/{rid}")


@router.post("/recipes/{rid}/plan")
async def recipe_plan(request: Request, rid: int):
    form = await read_form(request)
    with db_session() as db:
        current_user(request, db)
        r = recipe_or_404(db, rid)
        day = to_date(form.get("day"), date.today())
        meal = str(form.get("meal", "dinner"))
        e = MealPlan(day=day, meal=meal if meal in MEALS else "dinner", recipe_id=r.id,
                     servings=to_int(form.get("servings")),
                     guests=guests.join_names(guests.split_names(str(form.get("guests", "")))))
        db.add(e)
        db.commit()
        flash(request, f"Planned for {day.strftime('%a %d %b')}.")
        warn_flash(request, db, e)
    return go(f"/planner?week={week_start(day).isoformat()}")
