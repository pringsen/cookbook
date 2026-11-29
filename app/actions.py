"""Changes to the cookbook that both the web pages and the Claude connector (mcp_server.py) make, so both go
through the same path: shopping list merging, and recipe edits that keep the earlier version in History."""
from contextlib import contextmanager

from sqlalchemy import func, select

from . import kitchen, meals
from . import ingredients as ing
from .db import Recipe, RecipeReview, ShoppingItem, Twist


def add_to_shopping(db, line: str, factor: float = 1.0, note: str = "") -> None:
    """Add one ingredient line to the shopping list, merged with an open item of the same name and unit."""
    if ing.is_header(line):
        return
    p = ing.parse(line)
    qty, unit = ing.to_base(p.quantity * factor if p.quantity is not None else None, p.unit)
    key = ing.normalize_name(p.name)
    existing = db.scalars(select(ShoppingItem).where(ShoppingItem.checked.is_(False))).all()
    for item in existing:
        if ing.normalize_name(item.name) == key and item.unit == unit and \
                (item.quantity is None) == (qty is None):
            if qty is not None:
                item.quantity = (item.quantity or 0) + qty
            if note and note not in item.note:
                item.note = f"{item.note}, {note}" if item.note else note
            return
    pos = (db.scalar(select(func.max(ShoppingItem.position))) or 0) + 1
    db.add(ShoppingItem(name=p.name, quantity=qty, unit=unit, note=note, position=pos))
    db.flush()


def add_recipe_to_shopping(db, r: Recipe, servings: int | None = None) -> int:
    """All ingredients of a recipe or meal (scaled to servings) onto the shopping list. Returns the line count."""
    n = 0
    if r.kind == "meal":
        for c in meals.chapters(r, servings):
            for line in c.lines:
                if not ing.is_header(line):
                    add_to_shopping(db, line, 1.0, f"{r.title} · {c.r.title}")
                    n += 1
        return n
    if r.kind == "bread":  # amounts already resized by the bread calculator
        all_lines, factor = meals.scaled_lines(r, servings), 1.0
    else:
        all_lines = ing.lines(r.ingredients)
        factor = servings / r.servings if servings and r.servings else 1.0
    for line in all_lines:
        if not ing.is_header(line):
            add_to_shopping(db, line, factor, r.title)
            n += 1
    return n


def drop_stale_suggestions(db, r: Recipe) -> None:
    """The lines changed: review notes and unsaved twists no longer line up, so remove them."""
    for rv in db.scalars(select(RecipeReview).where(RecipeReview.recipe_id == r.id)):
        db.delete(rv)
    for t in db.scalars(select(Twist).where(Twist.recipe_id == r.id, Twist.variation_id.is_(None))):
        db.delete(t)


@contextmanager
def recipe_change(db, r: Recipe, reason: str, source: str = "edit", author=None):
    """Wrap a change to a recipe: afterwards, if the content changed, the version from before is kept in
    History (restorable) with what changed, where from and by whom, and review notes / twists made for the
    old lines are dropped."""
    before, old_basis = kitchen.snapshot(r, reason, source, author), kitchen.basis(r)
    yield
    db.flush()
    if kitchen.content_key(r) != tuple(getattr(before, f) for f in kitchen.VERSION_FIELDS):
        db.add(before)
    if r.kind != "meal" and kitchen.basis(r) != old_basis:
        drop_stale_suggestions(db, r)
