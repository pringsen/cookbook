"""Claude connector: a remote MCP server (streamable HTTP transport) at /mcp.

Stateless JSON-RPC over HTTP POST: every request is answered with a single JSON response, so no session id
or SSE stream is needed (GET /mcp answers 405, which the spec allows). Every request needs a bearer token
from the OAuth flow in oauth.py or a personal access token from Settings.

Recipe edits go through actions.recipe_change, the same path as the edit form, so the version before each
change stays in the recipe's History and can be restored in the app.
"""
import json
import logging
from datetime import date, datetime, timedelta

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response
from sqlalchemy import func, or_, select

from . import bakelog, bread, config, guests, kitchen, meals, oauth
from . import ingredients as ing
from .actions import add_recipe_to_shopping, add_to_shopping, recipe_change
from .db import (
    ROLES, CookLog, Cookbook, MealPart, MealPlan, OwnershipError, Recipe, RecipeVersion, ServedGuest, SessionLocal,
    ShoppingItem, User, bind_owner,
)

log = logging.getLogger("cookbook.mcp")
router = APIRouter()

VERSION = "1.11"
PROTOCOLS = ["2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05"]
MEALS = ["breakfast", "lunch", "dinner", "snack"]

INSTRUCTIONS = """This is the signed-in person's own cookbook in a self-hosted cookbook app (each person who uses
the app has their own; you only see this person's recipes, meal plan and shopping list). Recipes have ingredient lines (one per line, amount
first, e.g. "200 g flour"; a line ending in ":" is a section header) and step lines. Kinds: "standard",
"bread" (ingredients come from a baker's-percentage table and can't be edited here; steps and notes can) and
"meal" (a menu made of other recipes, its "parts", each with a role like Main or Side).
Use search_recipes or cookbook_overview to find recipe ids, then get_recipe for details.
Every change to a recipe keeps the previous version in its History (get_recipe_history,
restore_recipe_version), so edits can be undone. Recipes can't be deleted through this connector.
For small changes prefer edit_recipe_lines; for larger rewrites use update_recipe with full lists.
Dates are ISO (YYYY-MM-DD). The meal plan has breakfast, lunch, dinner and snack slots."""


class ToolError(Exception):
    pass


# ---------------------------------------------------------------- schema helpers

def S(type_, desc="", **kw):
    d = {"type": type_}
    if desc:
        d["description"] = desc
    d.update(kw)
    return d


STR_LIST = {"type": "array", "items": {"type": "string"}}
ID = S("integer", "Recipe id")
RECIPE_FIELDS = {
    "title": S("string"),
    "description": S("string", "Short intro shown under the title"),
    "servings": S(["integer", "null"], "Servings (for bread: number of pieces)"),
    "prep_minutes": S(["integer", "null"], "Hands-on minutes"),
    "cook_minutes": S(["integer", "null"], "Cooking / baking minutes"),
    "ingredients": {**STR_LIST, "description": "All ingredient lines, amount first ('2 tbsp olive oil'). A line "
                    "ending in ':' starts a section. Replaces the whole list. Not for bread or meal recipes."},
    "steps": {**STR_LIST, "description": "All method steps in order, one string each. Replaces the whole list."},
    "notes": S("string", "Cook's notes"),
    "tags": {**STR_LIST, "description": "Replaces all tags"},
    "source_url": S("string"),
    "rating": S(["integer", "null"], "1 to 5 stars, null to clear", minimum=1, maximum=5),
    "favorite": S("boolean"),
    "cookbooks": {**STR_LIST, "description": "Names of existing cookbooks to file the recipe in (replaces)."},
    "serve_at": S("string", "Meals only: usual serving time HH:MM, used for the game plan"),
    "parts": {"type": "array", "description": "Meals only: the dishes, in order (replaces).", "items": {
        "type": "object", "required": ["recipe_id"], "properties": {
            "recipe_id": S("integer"), "role": S("string", "One of " + ", ".join(ROLES), enum=ROLES),
            "servings": S(["integer", "null"], "Servings override for this dish")}}},
}

TOOLS: dict[str, dict] = {}


def tool(name, title, description, props=None, required=(), write=False, destructive=False):
    def deco(fn):
        TOOLS[name] = {
            "fn": fn, "write": write,
            "spec": {
                "name": name, "title": title, "description": description,
                "inputSchema": {"type": "object", "properties": props or {}, "required": list(required),
                                "additionalProperties": False},
                "annotations": {"title": title, "readOnlyHint": not write, "destructiveHint": destructive,
                                "idempotentHint": not write, "openWorldHint": False},
            },
        }
        return fn
    return deco


# ---------------------------------------------------------------- conversion helpers

class Ctx:
    def __init__(self, db, user: User, base: str):
        self.db, self.user, self.base = db, user, base

    def url(self, path: str) -> str:
        return self.base + path


def _int(args, key, default=None, lo=None, hi=None):
    v = args.get(key, default)
    if v is None:
        return None
    try:
        v = int(v)
    except (TypeError, ValueError):
        raise ToolError(f"{key} must be a whole number.")
    if lo is not None and v < lo or hi is not None and v > hi:
        raise ToolError(f"{key} must be between {lo} and {hi}.")
    return v


def _date(args, key, default=None) -> date:
    v = args.get(key)
    if not v:
        return default
    try:
        return date.fromisoformat(str(v)[:10])
    except ValueError:
        raise ToolError(f"{key} must be a date like 2026-12-24.")


def _recipe(ctx: Ctx, rid) -> Recipe:
    r = ctx.db.get(Recipe, _int({"id": rid}, "id"))
    if not r:
        raise ToolError(f"There is no recipe with id {rid}. Use search_recipes to find ids.")
    return r


def _lines(v, key) -> list[str]:
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
        raise ToolError(f"{key} must be a list of strings.")
    return [l.strip() for l in v if l.strip()]


def cook_stats(ctx: Ctx) -> dict[int, tuple[int, date]]:
    rows = ctx.db.execute(select(CookLog.recipe_id, func.count(CookLog.id), func.max(CookLog.cooked_on))
                          .where(CookLog.recipe_id.is_not(None)).group_by(CookLog.recipe_id)).all()
    return {rid: (n, last) for rid, n, last in rows}


def summary(ctx: Ctx, r: Recipe, stats: dict) -> dict:
    n, last = stats.get(r.id, (0, None))
    out = {"id": r.id, "title": r.title, "kind": r.kind, "tags": r.tag_list, "servings": r.servings,
           "total_minutes": r.total_minutes, "rating": r.rating, "favorite": r.favorite,
           "times_cooked": n, "last_cooked": last.isoformat() if last else None}
    if r.description:
        out["description"] = r.description[:200]
    if r.variation_of_id:
        out["variation_of"] = r.variation_of_id
    return out


def full(ctx: Ctx, r: Recipe, servings: int | None = None) -> dict:
    stats = cook_stats(ctx)
    out = summary(ctx, r, stats)
    out.update({
        "description": r.description, "prep_minutes": r.prep_minutes, "cook_minutes": r.cook_minutes,
        "ingredients": kitchen.ingredient_lines(r) if r.kind != "meal" else [],
        "steps": r.steps, "notes": r.notes, "source_url": r.source_url,
        "cookbooks": [c.name for c in r.cookbooks], "url": ctx.url(f"/recipes/{r.id}"),
        "created_at": r.created_at.isoformat() if r.created_at else None,
        "updated_at": r.updated_at.isoformat() if r.updated_at else None,
        "versions_in_history": ctx.db.scalar(select(func.count(RecipeVersion.id))
                                             .where(RecipeVersion.recipe_id == r.id)),
    })
    if servings and r.kind != "meal":
        out["scaled_to_servings"] = servings
        out["scaled_ingredients"] = meals.scaled_lines(r, servings)
    if r.kind == "bread":
        res = meals.bread_result(r, servings)
        out["bread"] = {"spec": bread.load(r.bread), "pieces": res.pieces, "piece_weight_g": round(res.piece_weight),
                        "dough_weight_g": round(res.total_weight), "hydration_pct": round(res.hydration, 1),
                        "levain_g": round(res.levain_weight), "warnings": res.warnings}
    if r.kind == "meal":
        out["serve_at"] = r.serve_at
        out["parts"] = [{"recipe_id": c.r.id, "title": c.r.title, "role": c.part.role, "servings": c.servings,
                         "ingredients": c.lines} for c in meals.chapters(r, servings)]
        steps, missing = meals.game_plan(r, r.serve_at)
        out["game_plan"] = [{"minutes_before": s.offset, "clock": s.clock, "who": s.who, "text": s.text}
                            for s in steps]
    out["serve_with"] = [{"recipe_id": p.side_id, "title": p.label, "role": p.role, "note": p.note,
                          "is_idea": p.is_idea} for p in meals.serve_with(r)]
    if r.variations:
        out["variations"] = [{"id": v.id, "title": v.title} for v in r.variations]
    if r.variation_of:
        out["variation_of"] = {"id": r.variation_of.id, "title": r.variation_of.title}
    logs = r.logs[:5]
    if logs:
        out["recent_cooking"] = [{"date": l.cooked_on.isoformat(), "guests": l.guests, "notes": l.notes,
                                  "rating": l.rating} for l in logs]
    return out


def apply_fields(ctx: Ctx, r: Recipe, a: dict) -> None:
    db = ctx.db
    if "title" in a:
        r.title = str(a["title"]).strip()[:300] or r.title or "Untitled recipe"
    for k in ("description", "notes"):
        if k in a:
            setattr(r, k, str(a[k] or "").strip())
    for k in ("servings", "prep_minutes", "cook_minutes"):
        if k in a:
            setattr(r, k, _int(a, k, lo=0, hi=100000))
    if "rating" in a:
        r.rating = _int(a, "rating", lo=1, hi=5)
    if "favorite" in a:
        r.favorite = bool(a["favorite"])
    if "source_url" in a:
        r.source_url = str(a["source_url"] or "").strip()[:1000]
    if "tags" in a:
        r.tags = ", ".join(t.strip().replace(",", " ") for t in _lines(a["tags"], "tags"))[:500]
    if "ingredients" in a:
        if r.kind == "bread":
            raise ToolError("Bread ingredients come from the baker's-percentage table. Change them in the app's "
                            "bread editor; here you can change steps, notes and the other fields.")
        if r.kind == "meal":
            raise ToolError("A meal has no ingredients of its own; edit its parts (the dishes) instead.")
        r.ingredients = "\n".join(_lines(a["ingredients"], "ingredients"))
    if "steps" in a:
        r.instructions = "\n".join(_lines(a["steps"], "steps"))
    if "cookbooks" in a:
        names = _lines(a["cookbooks"], "cookbooks")
        books = db.scalars(select(Cookbook)).all()
        by_name = {b.name.strip().lower(): b for b in books}
        missing = [n for n in names if n.lower() not in by_name]
        if missing:
            raise ToolError(f"No cookbook called {', '.join(missing)}. Existing: "
                            f"{', '.join(b.name for b in books) or 'none'}. Use create_cookbook first.")
        r.cookbooks = [by_name[n.lower()] for n in names]
    if "serve_at" in a:
        if r.kind != "meal":
            raise ToolError("serve_at is for meals only.")
        r.serve_at = str(a["serve_at"]).strip()[:5] if meals.parse_time(str(a["serve_at"] or "")) else ""
    if "parts" in a:
        if r.kind != "meal":
            raise ToolError("parts is for meals only (kind 'meal').")
        rows = []
        for p in a["parts"] or []:
            dish = db.get(Recipe, _int(p, "recipe_id"))
            if not dish:
                raise ToolError(f"There is no recipe with id {p.get('recipe_id')}.")
            if dish.kind == "meal" or dish.id == r.id:
                raise ToolError(f"“{dish.title}” is a meal itself and can't be a part of a meal.")
            role = p.get("role") if p.get("role") in ROLES else "Side"
            rows.append(MealPart(recipe_id=dish.id, role=role, position=len(rows),
                                 servings=_int(p, "servings", lo=1, hi=1000)))
        r.parts.clear()
        db.flush()
        r.parts.extend(rows)


def plan_entry(e: MealPlan) -> dict:
    return {"entry_id": e.id, "day": e.day.isoformat(), "weekday": e.day.strftime("%A"), "meal": e.meal,
            "recipe_id": e.recipe_id, "title": e.label, "note": e.note, "servings": e.servings,
            "guests": e.guests, "cooked": e.cooked, "leftovers": e.leftovers}


def plan_warnings(ctx: Ctx, e: MealPlan) -> list[str]:
    if not (e.recipe and e.guests):
        return []
    return [f"{n.guest} {n.text}" + (f" ({n.line})" if n.line and n.kind != "like" else "")
            for n in guests.warnings(e.recipe, guests.profiles(ctx.db, guests.split_names(e.guests)))]


def guest_info(ctx: Ctx, name: str, with_meals: bool = False) -> dict:
    g = guests.get(ctx.db, name)
    out = {"name": g.name if g else name,
           "profile": [{"index": i, "kind": t.get("kind"), "label": t.get("label"), "strong": bool(t.get("strong")),
                        "also_matches": t.get("words", ""), "does_not_count": t.get("except", "")}
                       for i, t in enumerate(g.traits)] if g else [],
           "notes": g.notes if g else ""}
    if with_meals:
        out["served"] = [{"date": l.cooked_on.isoformat(), "recipe_id": l.recipe_id, "title": l.label,
                          "with": l.guests, "notes": l.notes, "rating": l.rating}
                         for l in reversed(guests.logs_for(ctx.db, out["name"]))]
    return out


def shop_item(i: ShoppingItem) -> dict:
    return {"item_id": i.id, "text": " ".join(x for x in [ing.display_amount(i.quantity, i.unit), i.name] if x),
            "name": i.name, "quantity": i.quantity, "unit": i.unit, "note": i.note, "checked": i.checked}


def shopping_list(ctx: Ctx, include_checked=False) -> list[dict]:
    stmt = select(ShoppingItem).order_by(ShoppingItem.checked, ShoppingItem.position)
    if not include_checked:
        stmt = stmt.where(ShoppingItem.checked.is_(False))
    return [shop_item(i) for i in ctx.db.scalars(stmt)]


# ---------------------------------------------------------------- read tools

@tool("cookbook_overview", "Cookbook overview",
      "Counts, cookbooks, all tags with counts, recently added and most cooked recipes. A good first call.")
def t_overview(ctx: Ctx, a):
    db = ctx.db
    recipes = db.scalars(select(Recipe)).all()
    stats = cook_stats(ctx)
    tags: dict[str, int] = {}
    for r in recipes:
        for t in r.tag_list:
            tags[t] = tags.get(t, 0) + 1
    kinds: dict[str, int] = {}
    for r in recipes:
        kinds[r.kind] = kinds.get(r.kind, 0) + 1
    by_id = {r.id: r for r in recipes}
    most = sorted(stats.items(), key=lambda kv: -kv[1][0])[:10]
    return {
        "recipes": len(recipes), "by_kind": kinds, "favorites": sum(1 for r in recipes if r.favorite),
        "never_cooked": sum(1 for r in recipes if r.id not in stats),
        "cookbooks": [{"name": b.name, "description": b.description, "recipes": len(b.recipes)}
                      for b in db.scalars(select(Cookbook).order_by(Cookbook.name))],
        "tags": dict(sorted(tags.items(), key=lambda kv: (-kv[1], kv[0].lower()))),
        "recently_added": [{"id": r.id, "title": r.title} for r in
                           sorted(recipes, key=lambda r: r.created_at or datetime.min, reverse=True)[:10]],
        "most_cooked": [{"id": rid, "title": by_id[rid].title, "times": n, "last": last.isoformat()}
                        for rid, (n, last) in most if rid in by_id],
        "open_shopping_items": db.scalar(select(func.count(ShoppingItem.id)).where(ShoppingItem.checked.is_(False))),
        "app_url": ctx.base,
    }


@tool("search_recipes", "Search recipes",
      "Find recipes by words in title, description, tags or ingredients, and filter by tag, cookbook, kind, "
      "favourite or time. Returns short summaries with ids; use get_recipe for the full recipe.",
      {"query": S("string", "Words to look for (all must match)"),
       "ingredient": S("string", "Only recipes with an ingredient line containing this"),
       "tag": S("string", "Exact tag"), "cookbook": S("string", "Cookbook name"),
       "kind": S("string", enum=["standard", "bread", "meal"]), "favorite": S("boolean"),
       "max_total_minutes": S("integer"),
       "sort": S("string", enum=["title", "newest", "rating", "most_cooked", "least_recently_cooked"]),
       "limit": S("integer", "Default 50, max 200"), "offset": S("integer")})
def t_search(ctx: Ctx, a):
    stmt = select(Recipe)
    for word in str(a.get("query") or "").split():
        like = f"%{word}%"
        stmt = stmt.where(or_(Recipe.title.ilike(like), Recipe.tags.ilike(like), Recipe.ingredients.ilike(like),
                              Recipe.description.ilike(like), Recipe.notes.ilike(like)))
    if a.get("ingredient"):
        stmt = stmt.where(Recipe.ingredients.ilike(f"%{a['ingredient']}%"))
    if a.get("kind"):
        stmt = stmt.where(Recipe.kind == a["kind"])
    if a.get("favorite") is not None:
        stmt = stmt.where(Recipe.favorite.is_(bool(a["favorite"])))
    recipes = list(ctx.db.scalars(stmt.order_by(Recipe.title)))
    if a.get("tag"):
        t = str(a["tag"]).lower()
        recipes = [r for r in recipes if t in (x.lower() for x in r.tag_list)]
    if a.get("cookbook"):
        c = str(a["cookbook"]).strip().lower()
        recipes = [r for r in recipes if any(b.name.strip().lower() == c for b in r.cookbooks)]
    if a.get("max_total_minutes") is not None:
        m = _int(a, "max_total_minutes")
        recipes = [r for r in recipes if r.total_minutes is not None and r.total_minutes <= m]
    stats = cook_stats(ctx)
    sort = a.get("sort") or "title"
    if sort == "newest":
        recipes.sort(key=lambda r: r.created_at or datetime.min, reverse=True)
    elif sort == "rating":
        recipes.sort(key=lambda r: -(r.rating or 0))
    elif sort == "most_cooked":
        recipes.sort(key=lambda r: -stats.get(r.id, (0, None))[0])
    elif sort == "least_recently_cooked":
        recipes.sort(key=lambda r: stats.get(r.id, (0, date.min))[1])
    limit, offset = _int(a, "limit", 50, 1, 200), _int(a, "offset", 0, 0)
    page = recipes[offset:offset + limit]
    return {"total": len(recipes), "offset": offset, "recipes": [summary(ctx, r, stats) for r in page]}


@tool("get_recipe", "Get recipe",
      "The full recipe: ingredient and step lines (numbered from 1 in that order, as edit_recipe_lines expects), "
      "notes, tags, cookbooks, meal parts and game plan, 'serve with' ideas, variations and recent cooking. "
      "Pass servings to also get the ingredients scaled.",
      {"recipe_id": ID, "servings": S("integer", "Optional: scale ingredients to this many servings")},
      ["recipe_id"])
def t_get(ctx: Ctx, a):
    return full(ctx, _recipe(ctx, a["recipe_id"]), _int(a, "servings", lo=1, hi=1000))


@tool("get_recipes", "Get several recipes",
      "Full details of up to 25 recipes at once, e.g. to compare or analyse them.",
      {"recipe_ids": {"type": "array", "items": {"type": "integer"}, "maxItems": 25}}, ["recipe_ids"])
def t_get_many(ctx: Ctx, a):
    ids = a.get("recipe_ids") or []
    if not isinstance(ids, list) or len(ids) > 25:
        raise ToolError("recipe_ids must be a list of at most 25 ids.")
    return {"recipes": [full(ctx, _recipe(ctx, i)) for i in ids]}


@tool("get_recipe_history", "Recipe history",
      "Earlier versions of a recipe (kept before every edit, applied review or twist), newest first, with "
      "their ingredients and steps. Each one is the content just before the change named in 'reason', made by "
      "'changed_by' via 'source' (edit, review, twist, claude, restore). Restore one with restore_recipe_version.",
      {"recipe_id": ID, "limit": S("integer", "Default 10")}, ["recipe_id"])
def t_history(ctx: Ctx, a):
    r = _recipe(ctx, a["recipe_id"])
    vs = ctx.db.scalars(select(RecipeVersion).where(RecipeVersion.recipe_id == r.id)
                        .order_by(RecipeVersion.id.desc()).limit(_int(a, "limit", 10, 1, 50)))
    return {"recipe_id": r.id, "title": r.title, "versions": [{
        "version_id": v.id, "saved_at": v.created_at.isoformat() if v.created_at else None, "reason": v.reason,
        "changed_by": (v.author.name if v.author else None), "source": v.source or None,
        "title": v.title, "servings": v.servings, "ingredients": ing.lines(v.ingredients),
        "steps": ing.lines(v.instructions), "notes": v.notes} for v in vs]}


@tool("get_cooking_log", "Cooking log",
      "What was cooked when and for whom (the cooking calendar), newest first, with notes and ratings. Bakes of "
      "bread recipes also have a 'bake' object (hydration and levain in %, room/dough temperature in °C, bulk, rise, "
      "proof, oven).",
      {"start": S("string", "From date (YYYY-MM-DD)"), "end": S("string", "To date (inclusive)"),
       "recipe_id": S("integer"), "guest": S("string", "Only entries whose guests contain this"),
       "limit": S("integer", "Default 100, max 500")})
def t_log(ctx: Ctx, a):
    stmt = select(CookLog).order_by(CookLog.cooked_on.desc(), CookLog.id.desc())
    if a.get("start"):
        stmt = stmt.where(CookLog.cooked_on >= _date(a, "start"))
    if a.get("end"):
        stmt = stmt.where(CookLog.cooked_on <= _date(a, "end"))
    if a.get("recipe_id"):
        stmt = stmt.where(CookLog.recipe_id == _int(a, "recipe_id"))
    if a.get("guest"):
        stmt = stmt.where(CookLog.served.any(ServedGuest.name_key.contains(str(a["guest"]).strip().lower())))
    rows = ctx.db.scalars(stmt.limit(_int(a, "limit", 100, 1, 500))).all()
    return {"entries": [{"log_id": l.id, "date": l.cooked_on.isoformat(), "recipe_id": l.recipe_id,
                         "title": l.label, "guests": l.guests, "notes": l.notes, "rating": l.rating,
                         "by": l.user.name if l.user else None,
                         **({"bake": bake_values(l)} if bakelog.has_data(l) else {})} for l in rows]}


def bake_values(l: CookLog) -> dict:
    """A bread bake's log (hydration %, temperatures °C, timings, crumb photo) for get_cooking_log."""
    d = {k: v for k, v in bakelog.load(l.bake).items() if k in bakelog.KEYS}
    if l.photo:
        d["has_crumb_photo"] = True
    return d


@tool("get_meal_plan", "Meal plan",
      "Planned meals for a range of days (default: today and the next 6 days).",
      {"start": S("string", "First day (YYYY-MM-DD), default today"), "days": S("integer", "Default 7, max 60")})
def t_plan(ctx: Ctx, a):
    start = _date(a, "start", date.today())
    days = _int(a, "days", 7, 1, 60)
    rows = ctx.db.scalars(select(MealPlan).where(MealPlan.day >= start, MealPlan.day < start + timedelta(days=days))
                          .order_by(MealPlan.day, MealPlan.id)).all()
    rows = sorted(rows, key=lambda e: (e.day, MEALS.index(e.meal) if e.meal in MEALS else 9))
    return {"start": start.isoformat(), "days": days, "today": date.today().isoformat(),
            "entries": [dict(plan_entry(e), warnings=plan_warnings(ctx, e)) for e in rows]}


@tool("get_shopping_list", "Shopping list", "The shopping list (open items; optionally also ticked ones).",
      {"include_checked": S("boolean")})
def t_shopping(ctx: Ctx, a):
    return {"items": shopping_list(ctx, bool(a.get("include_checked")))}


# ---------------------------------------------------------------- write tools

@tool("create_recipe", "Create recipe",
      "Add a new recipe (kind 'standard', or 'meal' made of existing recipes via parts). Bread recipes with a "
      "baker's-percentage table are made in the app.",
      {**RECIPE_FIELDS, "kind": S("string", enum=["standard", "meal"]),
       "variation_of": S("integer", "Optional id of the recipe this is a variation of")},
      ["title"], write=True)
def t_create(ctx: Ctx, a):
    kind = a.get("kind") or "standard"
    if kind not in ("standard", "meal"):
        raise ToolError("kind must be 'standard' or 'meal'.")
    r = Recipe(title="Untitled recipe", kind=kind, created_by_id=ctx.user.id)
    if a.get("variation_of"):
        r.variation_of_id = _recipe(ctx, a["variation_of"]).id
    ctx.db.add(r)
    ctx.db.flush()
    apply_fields(ctx, r, a)
    ctx.db.commit()
    return {"created": True, "recipe": full(ctx, r)}


@tool("update_recipe", "Update recipe",
      "Change fields of a recipe. Only the fields you pass change; lists (ingredients, steps, tags, cookbooks, "
      "parts) replace the whole list. The version before the change is kept in History.",
      {"recipe_id": ID, **RECIPE_FIELDS,
       "change_note": S("string", "Why it changed, shown in History (e.g. 'Less salt, per Claude')")},
      ["recipe_id"], write=True)
def t_update(ctx: Ctx, a):
    r = _recipe(ctx, a["recipe_id"])
    note = str(a.get("change_note") or "").strip()
    with recipe_change(ctx.db, r, note or "Changed from Claude", "claude", ctx.user):
        apply_fields(ctx, r, {k: v for k, v in a.items() if k not in ("recipe_id", "change_note")})
    ctx.db.commit()
    return {"updated": True, "recipe": full(ctx, r)}


@tool("edit_recipe_lines", "Edit recipe lines",
      "Small, precise edits to ingredient or step lines without rewriting the lists. index is the 1-based line "
      "number as returned by get_recipe (insert_after 0 inserts at the start); all indices refer to the lines "
      "before this call. The version before the change is kept in History.",
      {"recipe_id": ID, "edits": {"type": "array", "minItems": 1, "items": {
          "type": "object", "required": ["list", "action", "index"], "properties": {
              "list": S("string", enum=["ingredients", "steps"]),
              "action": S("string", enum=["replace", "insert_after", "remove"]),
              "index": S("integer"), "text": S("string", "New line (replace / insert_after)")}}},
       "change_note": S("string", "Why it changed, shown in History")},
      ["recipe_id", "edits"], write=True)
def t_edit_lines(ctx: Ctx, a):
    r = _recipe(ctx, a["recipe_id"])
    if r.kind == "meal":
        raise ToolError("A meal's lines belong to its dishes. Edit the part recipes instead.")
    raw = a.get("edits") or []
    edits = kitchen.clean_edits(raw, r)
    if len(edits) != len(raw):
        raise ToolError("Some edits were not valid (index out of range, missing text, or ingredient edits on a "
                        "bread recipe). Nothing was changed. Call get_recipe to see the current line numbers.")
    ie, se = kitchen.split(edits)
    note = str(a.get("change_note") or "").strip()
    with recipe_change(ctx.db, r, note or "Changed from Claude", "claude", ctx.user):
        kitchen.set_lines(r, [l.text for l in kitchen.apply_edits(kitchen.ingredient_lines(r), ie)],
                          [l.text for l in kitchen.apply_edits(r.steps, se)])
    ctx.db.commit()
    return {"updated": True, "ingredients": kitchen.ingredient_lines(r), "steps": r.steps}


@tool("restore_recipe_version", "Restore recipe version",
      "Put an earlier version (from get_recipe_history) back. The current version is kept in History too.",
      {"version_id": S("integer")}, ["version_id"], write=True)
def t_restore(ctx: Ctx, a):
    ver = ctx.db.get(RecipeVersion, _int(a, "version_id"))
    if not ver:
        raise ToolError("That version doesn't exist.")
    r = _recipe(ctx, ver.recipe_id)
    with recipe_change(ctx.db, r, "Rolled back to an earlier version", "claude", ctx.user):
        for f in kitchen.VERSION_FIELDS:
            setattr(r, f, getattr(ver, f))
    ctx.db.commit()
    return {"restored": True, "recipe": full(ctx, r)}


@tool("create_cookbook", "Create cookbook", "Add a cookbook (a collection of recipes).",
      {"name": S("string"), "description": S("string")}, ["name"], write=True)
def t_cookbook(ctx: Ctx, a):
    name = str(a.get("name") or "").strip()[:200]
    if not name:
        raise ToolError("name is required.")
    if ctx.db.scalar(select(Cookbook).where(func.lower(Cookbook.name) == name.lower())):
        raise ToolError(f"A cookbook called {name} exists already.")
    b = Cookbook(name=name, description=str(a.get("description") or "").strip())
    ctx.db.add(b)
    ctx.db.commit()
    return {"created": True, "name": b.name}


@tool("log_cooked", "Log a cooked meal",
      "Add an entry to the cooking calendar: what was cooked, when and for whom.",
      {"recipe_id": S("integer", "The recipe, if it is in the cookbook"),
       "title": S("string", "What was cooked, if it is not a recipe here"),
       "date": S("string", "YYYY-MM-DD, default today"), "guests": S("string", "For whom"),
       "notes": S("string"), "rating": S("integer", minimum=1, maximum=5)}, write=True)
def t_log_cooked(ctx: Ctx, a):
    r = _recipe(ctx, a["recipe_id"]) if a.get("recipe_id") else None
    if not r and not str(a.get("title") or "").strip():
        raise ToolError("Pass recipe_id or title.")
    l = CookLog(recipe_id=r.id if r else None, title="" if r else str(a["title"]).strip()[:300],
                cooked_on=_date(a, "date", date.today()), guests=str(a.get("guests") or "").strip()[:500],
                notes=str(a.get("notes") or "").strip(), rating=_int(a, "rating", lo=1, hi=5), user_id=ctx.user.id)
    ctx.db.add(l)
    ctx.db.commit()
    return {"logged": True, "log_id": l.id, "date": l.cooked_on.isoformat(), "title": l.label}


@tool("plan_meal", "Plan a meal", "Put a recipe (or a free-text note like 'Leftovers') on the meal plan.",
      {"day": S("string", "YYYY-MM-DD"), "meal": S("string", enum=MEALS),
       "recipe_id": S("integer"), "note": S("string"), "servings": S("integer"),
       "guests": S("string", "For whom, comma separated (e.g. 'Anna, Tom'); the answer warns about their "
                             "allergies, intolerances and strong likes/dislikes")},
      ["day"], write=True)
def t_plan_add(ctx: Ctx, a):
    r = _recipe(ctx, a["recipe_id"]) if a.get("recipe_id") else None
    note = str(a.get("note") or "").strip()[:300]
    if not r and not note:
        raise ToolError("Pass recipe_id or note.")
    meal = a.get("meal") if a.get("meal") in MEALS else "dinner"
    e = MealPlan(day=_date(a, "day"), meal=meal, recipe_id=r.id if r else None, note=note,
                 servings=_int(a, "servings", lo=1, hi=1000),
                 guests=guests.join_names(guests.split_names(str(a.get("guests") or ""))))
    ctx.db.add(e)
    ctx.db.commit()
    return {"planned": True, "entry": plan_entry(e), "warnings": plan_warnings(ctx, e)}


@tool("update_planned_meal", "Change a planned meal",
      "Move a meal plan entry to another day or slot, change servings or note, or mark it cooked "
      "(marking cooked also logs it in the cooking calendar).",
      {"entry_id": S("integer"), "day": S("string"), "meal": S("string", enum=MEALS),
       "servings": S(["integer", "null"]), "note": S("string"), "recipe_id": S(["integer", "null"]),
       "cooked": S("boolean"), "guests": S("string", "For whom, comma separated")},
      ["entry_id"], write=True)
def t_plan_update(ctx: Ctx, a):
    e = ctx.db.get(MealPlan, _int(a, "entry_id"))
    if not e:
        raise ToolError("That meal plan entry doesn't exist. Use get_meal_plan for entry ids.")
    if a.get("day"):
        e.day = _date(a, "day")
    if a.get("meal") in MEALS:
        e.meal = a["meal"]
    if "servings" in a:
        e.servings = _int(a, "servings", lo=1, hi=1000)
    if "note" in a:
        e.note = str(a["note"] or "").strip()[:300]
    if "recipe_id" in a:
        e.recipe_id = _recipe(ctx, a["recipe_id"]).id if a["recipe_id"] else None
    if "guests" in a:
        e.guests = guests.join_names(guests.split_names(str(a["guests"] or "")))
    if a.get("cooked") and not e.cooked:
        ctx.db.flush()
        ctx.db.refresh(e)
        ctx.db.add(CookLog(recipe_id=e.recipe_id, title="" if e.recipe_id else e.note, cooked_on=e.day,
                           guests=e.guests, user_id=ctx.user.id))
    if "cooked" in a:
        e.cooked = bool(a["cooked"])
    ctx.db.commit()
    ctx.db.refresh(e)
    return {"updated": True, "entry": plan_entry(e), "warnings": plan_warnings(ctx, e)}


@tool("get_guests", "Guest book",
      "People you cook for (from 'for whom' on the cooking log and meal plan) with their food profiles: "
      "allergies, intolerances, likes and dislikes (strong = loves / really dislikes). With name: that one "
      "person, including everything they were ever served.",
      {"name": S("string", "One guest; includes their full history of meals served")})
def t_guests(ctx: Ctx, a):
    if a.get("name"):
        return guest_info(ctx, str(a["name"]).strip(), with_meals=True)
    return {"guests": [guest_info(ctx, n) for n in guests.known_names(ctx.db)],
            "kinds": list(guests.KINDS), "known_groups": list(guests.GROUPS)}


@tool("update_guest", "Update a guest's food profile",
      "Add or remove an allergy, intolerance, like or dislike for someone, or set notes. Allergies and "
      "intolerances always warn when planning for them; likes and dislikes only when strong. Known groups "
      "(Lactose, Gluten, Eggs, Tree nuts, Peanuts, Fish, Shellfish, Sesame, Soy, …) match their ingredients.",
      {"name": S("string"), "add": S("object", "{kind: allergy|intolerance|like|dislike, label, strong?, "
                                               "also_matches?, does_not_count?}"),
       "remove_index": S("integer", "Index from get_guests to remove"), "notes": S("string")},
      ["name"], write=True)
def t_guest_update(ctx: Ctx, a):
    name = " ".join(str(a["name"]).replace(",", " ").split())[:120]
    if not name:
        raise ToolError("Pass a name.")
    g = guests.get_or_create(ctx.db, name)
    traits = g.traits
    if a.get("remove_index") is not None:
        i = _int(a, "remove_index")
        if i is None or not 0 <= i < len(traits):
            raise ToolError("No profile entry with that index. Use get_guests(name) to see them.")
        traits.pop(i)
    if a.get("add"):
        add = a["add"] if isinstance(a["add"], dict) else {}
        t = guests.parse_traits_form({"kind": add.get("kind"), "label": add.get("label", ""),
                                      "strong": add.get("strong"), "words": add.get("also_matches", ""),
                                      "except": add.get("does_not_count", "")})
        if not t:
            raise ToolError("add needs kind (allergy, intolerance, like, dislike) and label.")
        traits = [x for x in traits if not (x.get("kind") == t["kind"] and x.get("label", "").lower() == t["label"].lower())]
        traits.append(t)
    g.set_traits(traits)
    if "notes" in a:
        g.notes = str(a["notes"] or "").strip()[:2000]
    ctx.db.commit()
    return {"updated": True, "guest": guest_info(ctx, g.name)}


@tool("remove_planned_meal", "Remove a planned meal", "Take an entry off the meal plan.",
      {"entry_id": S("integer")}, ["entry_id"], write=True, destructive=True)
def t_plan_remove(ctx: Ctx, a):
    e = ctx.db.get(MealPlan, _int(a, "entry_id"))
    if not e:
        raise ToolError("That meal plan entry doesn't exist.")
    out = plan_entry(e)
    ctx.db.delete(e)
    ctx.db.commit()
    return {"removed": out}


@tool("add_to_shopping_list", "Add to shopping list",
      "Add items as lines like '500 g carrots' or 'milk'. Items with the same name and unit are merged.",
      {"items": STR_LIST, "note": S("string", "Optional, e.g. 'for Sunday lunch'")}, ["items"], write=True)
def t_shop_add(ctx: Ctx, a):
    lines = _lines(a.get("items"), "items")
    for line in lines:
        add_to_shopping(ctx.db, line, 1.0, str(a.get("note") or "").strip()[:300])
    ctx.db.commit()
    return {"added": len(lines), "items": shopping_list(ctx)}


@tool("add_recipe_to_shopping_list", "Shop for a recipe",
      "Add all ingredients of a recipe or meal to the shopping list, scaled to servings.",
      {"recipe_id": ID, "servings": S("integer")}, ["recipe_id"], write=True)
def t_shop_recipe(ctx: Ctx, a):
    r = _recipe(ctx, a["recipe_id"])
    n = add_recipe_to_shopping(ctx.db, r, _int(a, "servings", lo=1, hi=1000))
    ctx.db.commit()
    return {"added_lines": n, "recipe": r.title, "items": shopping_list(ctx)}


@tool("add_meal_plan_to_shopping_list", "Shop for the meal plan",
      "Add the ingredients of every planned recipe in a date range to the shopping list (merged).",
      {"start": S("string", "Default today"), "days": S("integer", "Default 7")}, write=True)
def t_shop_plan(ctx: Ctx, a):
    start = _date(a, "start", date.today())
    days = _int(a, "days", 7, 1, 60)
    rows = ctx.db.scalars(select(MealPlan).where(MealPlan.day >= start, MealPlan.day < start + timedelta(days=days),
                                                 MealPlan.recipe_id.is_not(None), MealPlan.cooked.is_(False),
                                                 MealPlan.leftovers.is_(False))).all()
    n = sum(add_recipe_to_shopping(ctx.db, e.recipe, e.servings) for e in rows)
    ctx.db.commit()
    return {"planned_recipes": len(rows), "added_lines": n, "items": shopping_list(ctx)}


@tool("update_shopping_items", "Tick shopping items", "Tick off (or untick) shopping list items.",
      {"item_ids": {"type": "array", "items": {"type": "integer"}}, "checked": S("boolean")},
      ["item_ids", "checked"], write=True)
def t_shop_check(ctx: Ctx, a):
    ids = [int(i) for i in a.get("item_ids") or []]
    items = ctx.db.scalars(select(ShoppingItem).where(ShoppingItem.id.in_(ids))).all()
    for i in items:
        i.checked = bool(a.get("checked"))
    ctx.db.commit()
    return {"updated": len(items), "items": shopping_list(ctx, True)}


@tool("remove_shopping_items", "Remove shopping items",
      "Remove items from the shopping list: the given ids, or all ticked items with only_checked.",
      {"item_ids": {"type": "array", "items": {"type": "integer"}}, "only_checked": S("boolean")},
      write=True, destructive=True)
def t_shop_remove(ctx: Ctx, a):
    stmt = select(ShoppingItem)
    if a.get("item_ids"):
        stmt = stmt.where(ShoppingItem.id.in_([int(i) for i in a["item_ids"]]))
    elif a.get("only_checked"):
        stmt = stmt.where(ShoppingItem.checked.is_(True))
    else:
        raise ToolError("Pass item_ids, or only_checked: true.")
    items = ctx.db.scalars(stmt).all()
    for i in items:
        ctx.db.delete(i)
    ctx.db.commit()
    return {"removed": len(items), "items": shopping_list(ctx)}


# ---------------------------------------------------------------- JSON-RPC over HTTP

def rpc_error(mid, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}}


def call_tool(user: User, scope: str, base: str, name: str, args: dict) -> dict:
    t = TOOLS.get(name)
    if not t:
        raise KeyError(name)
    if t["write"] and oauth.SCOPE_WRITE not in scope.split():
        return {"content": [{"type": "text", "text": "This connection is read-only. To allow changes, reconnect "
                             "and tick 'Allow changes', or use a token with write access."}], "isError": True}
    with SessionLocal() as db:
        bind_owner(db, user.id)  # the token's owner: tools only see and change that person's cookbook
        ctx = Ctx(db, db.get(User, user.id), base)
        try:
            out = t["fn"](ctx, args or {})
        except ToolError as e:
            db.rollback()
            return {"content": [{"type": "text", "text": str(e)}], "isError": True}
        except OwnershipError:
            db.rollback()
            return {"content": [{"type": "text", "text": "That id is not in your cookbook. Use search_recipes to "
                                 "find ids."}], "isError": True}
        except Exception:  # noqa: BLE001
            db.rollback()
            log.exception("MCP tool %s failed", name)
            return {"content": [{"type": "text", "text": "The cookbook hit an internal error; nothing was saved. "
                                 "See the app's log for details."}], "isError": True}
    if t["write"]:
        log.info("MCP %s by %s: %s", name, user.username, json.dumps(args, ensure_ascii=False)[:300])
    return {"content": [{"type": "text", "text": json.dumps(out, ensure_ascii=False, default=str)}]}


async def handle(msg, user: User, scope: str, base: str) -> dict | None:
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
        return rpc_error(msg.get("id") if isinstance(msg, dict) else None, -32600, "Invalid request")
    mid, method, params = msg.get("id"), msg["method"], msg.get("params") or {}
    if "id" not in msg:  # notification (e.g. notifications/initialized): nothing to answer
        return None
    if method == "initialize":
        asked = params.get("protocolVersion")
        return {"jsonrpc": "2.0", "id": mid, "result": {
            "protocolVersion": asked if asked in PROTOCOLS else PROTOCOLS[0],
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "cookbook", "title": "Cookbook", "version": VERSION},
            "instructions": INSTRUCTIONS}}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": mid, "result": {}}
    if method == "tools/list":
        can_write = oauth.SCOPE_WRITE in scope.split()
        return {"jsonrpc": "2.0", "id": mid, "result": {
            "tools": [t["spec"] for t in TOOLS.values() if can_write or not t["write"]]}}
    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        if not isinstance(args, dict):
            return rpc_error(mid, -32602, "arguments must be an object")
        try:
            result = await run_in_threadpool(call_tool, user, scope, base, name, args)
        except KeyError:
            return rpc_error(mid, -32602, f"Unknown tool: {name}")
        return {"jsonrpc": "2.0", "id": mid, "result": result}
    if method in ("resources/list", "prompts/list"):
        return {"jsonrpc": "2.0", "id": mid, "result": {method.split("/")[0]: []}}
    return rpc_error(mid, -32601, f"Method not found: {method}")


def unauthorized(request: Request, had_token: bool) -> JSONResponse:
    challenge = f'Bearer resource_metadata="{oauth.metadata_url(request)}"'
    if had_token:
        challenge += ', error="invalid_token", error_description="The token is not valid or expired"'
    return JSONResponse({"error": "unauthorized", "message": "Connect with OAuth or a personal access token."},
                        status_code=401, headers={"WWW-Authenticate": challenge})


@router.post("/mcp")
async def mcp_post(request: Request):
    if not config.MCP_ENABLED:
        raise HTTPException(404)
    auth = await run_in_threadpool(oauth.authenticate, request)
    if not auth:
        had = bool(request.headers.get("authorization") or request.query_params.get("token"))
        return unauthorized(request, had)
    user, tok = auth
    try:
        body = json.loads(await request.body())
    except (ValueError, UnicodeDecodeError):
        return JSONResponse(rpc_error(None, -32700, "Parse error"), status_code=400)
    base = oauth.base_url(request)
    if isinstance(body, list):
        out = [r for r in [await handle(m, user, tok.scope, base) for m in body] if r is not None]
        return JSONResponse(out) if out else Response(status_code=202)
    res = await handle(body, user, tok.scope, base)
    return JSONResponse(res) if res is not None else Response(status_code=202)


@router.get("/mcp")
@router.delete("/mcp")
async def mcp_other(request: Request):
    if not config.MCP_ENABLED:
        raise HTTPException(404)
    # No server-initiated stream and no sessions: allowed by the streamable HTTP transport.
    return Response(status_code=405, headers={"Allow": "POST"})
