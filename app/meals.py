"""Meals: a meal is a recipe of kind "meal" made of parts (normal recipes with a role, e.g. main / side).

Helpers here compute what the meal page, cook mode, planner, kitchen display and shopping list need:
scaled ingredient lines per part, the combined step list, the game plan worked out backwards from the
serving time, and the "Serve with" ideas.
"""
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from . import bread
from . import ingredients as ing
from .db import MealPart, Pairing, Recipe


def bread_result(r: Recipe, servings=None, piece_weight=None, total=None):
    """Bread calculation for a recipe, optionally resized (pieces, piece weight or total dough weight)."""
    spec = bread.load(r.bread)
    pw = piece_weight if piece_weight else None
    if pw is None and not total and spec.get("total_weight"):
        # recipe saved with a target total: keep the per-piece weight when only the count changes
        pw = spec["total_weight"] / max(1, spec.get("pieces") or 1)
    return bread.compute(spec, pieces=servings, piece_weight=pw, total_weight=total)


def scaled_lines(r: Recipe, servings: int | None) -> list[str]:
    """Ingredient lines of a normal or bread recipe for the given servings (None = as written)."""
    if r.kind == "bread":
        return ing.lines(bread.ingredients_text(bread_result(r, servings)))
    factor = servings / r.servings if servings and r.servings else 1.0
    return [ing.scale_line(l, factor) for l in ing.lines(r.ingredients)]


def part_servings(p: MealPart, meal_servings: int | None) -> int | None:
    """Servings to cook for one part: its own override, else the meal's, else the recipe's own."""
    if p.servings:
        if meal_servings and p.meal.servings and meal_servings != p.meal.servings:
            return max(1, round(p.servings * meal_servings / p.meal.servings))
        return p.servings
    return meal_servings or p.meal.servings or p.recipe.servings


@dataclass
class Chapter:
    n: int
    part: MealPart
    servings: int | None
    lines: list[str] = field(default_factory=list)

    @property
    def r(self) -> Recipe:
        return self.part.recipe


def chapters(meal: Recipe, servings: int | None = None) -> list[Chapter]:
    out = []
    for n, p in enumerate((p for p in meal.parts if p.recipe), 1):
        s = part_servings(p, servings or meal.servings)
        out.append(Chapter(n, p, s, scaled_lines(p.recipe, s)))
    return out


def meal_lines(meal: Recipe, servings: int | None = None) -> list[str]:
    """All ingredients of a meal as one list, a section header per part (cook mode, kitchen display)."""
    out = []
    for c in chapters(meal, servings):
        out.append(f"{c.n} · {c.part.role}: {c.r.title}:")
        out.extend(l for l in c.lines)
    return out


def meal_steps(meal: Recipe) -> list[str]:
    """All steps of a meal: each part's method under a header, then "Bring it together"."""
    out = []
    for c in chapters(meal):
        out.append(f"{c.n} · {c.part.role}: {c.r.title}:")
        out.extend(c.r.steps)
    if meal.steps:
        out.append("Bring it together:")
        out.extend(meal.steps)
    return out


def lines_for(r: Recipe, servings: int | None = None) -> list[str]:
    return meal_lines(r, servings) if r.kind == "meal" else scaled_lines(r, servings)


def meal_minutes(meal: Recipe) -> tuple[int | None, int | None]:
    """(total, hands-on) minutes of a meal: the longest part sets the total, prep times add up."""
    parts = [p.recipe for p in meal.parts if p.recipe]
    totals = [r.total_minutes for r in parts if r.total_minutes]
    preps = [r.prep_minutes for r in parts if r.prep_minutes]
    return (max(totals) if totals else None, sum(preps) if preps else None)


@dataclass
class PlanStep:
    offset: int            # minutes before serving (positive) – 0 is serving time
    clock: str             # "17:15" if a serving time is known
    who: str               # "1 · Short ribs"
    text: str
    serve: bool = False

    @property
    def rel(self) -> str:
        if not self.offset:
            return ""
        h, m = divmod(self.offset, 60)
        return f"−{h}:{m:02d}"


def parse_time(s: str) -> datetime | None:
    try:
        return datetime.strptime((s or "").strip(), "%H:%M")
    except ValueError:
        return None


def game_plan(meal: Recipe, serve_at: str = "") -> tuple[list[PlanStep], list[str]]:
    """Timeline worked out backwards from serving: each part starts (prep + cook) minutes before serving,
    and goes on the heat `cook` minutes before. Returns the steps and the titles of parts without times."""
    t0 = parse_time(serve_at)
    clock = lambda off: (t0 - timedelta(minutes=off)).strftime("%H:%M") if t0 else ""  # noqa: E731
    steps, missing = [], []
    for c in chapters(meal):
        r = c.r
        who = f"{c.n} · {r.title}"
        prep, cook = r.prep_minutes or 0, r.cook_minutes or 0
        if not prep and not cook:
            missing.append(r.title)
            continue
        first = next((s for s in r.steps if not ing.is_header(s)), "")
        start_txt = f"Start: {first}" if first else "Start."
        if len(start_txt) > 140:
            start_txt = start_txt[:137].rstrip() + "…"
        steps.append(PlanStep(prep + cook, clock(prep + cook), who, start_txt))
        if prep and cook:
            steps.append(PlanStep(cook, clock(cook), who, f"Prep done; cooking time {fmt(cook)} from here."))
    steps.sort(key=lambda s: -s.offset)
    text = "Serve" + (": see “Bring it together”." if meal.steps else ".")
    steps.append(PlanStep(0, t0.strftime("%H:%M") if t0 else "", "Everyone", text, serve=True))
    return steps, missing


def fmt(m: int) -> str:
    h, mi = divmod(int(m), 60)
    return f"{h} h {mi} min" if h and mi else (f"{h} h" if h else f"{mi} min")


def serve_with(r: Recipe) -> list[Pairing]:
    """"Serve with" ideas for a recipe or meal. For a meal, the ideas of its main parts are included too.
    Dishes that are already part of the meal are left out."""
    in_meal = {p.recipe_id for p in r.parts} if r.kind == "meal" else set()
    pool = list(r.pairings)
    if r.kind == "meal":
        for p in r.parts:
            if p.recipe and p.role == "Main":
                pool.extend(p.recipe.pairings)
    seen, out = set(), []
    for pr in pool:
        key = ("r", pr.side_id) if pr.side_id else ("t", pr.title.strip().lower())
        if key in seen or (pr.side_id and pr.side_id in in_meal) or (pr.side_id == r.id):
            continue
        seen.add(key)
        out.append(pr)
    # Your own recipes first, AI ideas after.
    out.sort(key=lambda p: (p.is_idea, p.id))
    return out


def ai_context(r: Recipe) -> str:
    """Short description of a recipe or meal for AI prompts."""
    if r.kind == "meal":
        dishes = "; ".join(f"{p.role}: {p.recipe.title}" + (f" ({p.recipe.description})" if p.recipe.description else "")
                           for p in r.parts if p.recipe)
        oven = []
        for p in r.parts:
            if p.recipe:
                for s in p.recipe.steps:
                    if "°" in s:
                        oven.append(f"{p.recipe.title}: {s}")
                        break
        txt = f"Meal “{r.title}”" + (f" – {r.description}" if r.description else "") + f". Dishes: {dishes}."
        if oven:
            txt += " Oven/heat notes: " + " | ".join(oven)[:600]
        return txt
    txt = f"Dish “{r.title}”" + (f" – {r.description}" if r.description else "") + "."
    lines = ing.lines(r.ingredients)[:20]
    if lines:
        txt += " Ingredients: " + ", ".join(lines) + "."
    return txt
