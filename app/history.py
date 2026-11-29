"""Recipe history: every version of a recipe with who changed what, tracked changes between versions,
and rolling back or starting a new recipe from any version.

RecipeVersion rows hold the content *before* each change, labelled with that change. For rows r1..rn (oldest
first): version 1 is r1's content (how the recipe started); version k+1 is the content after change k, which is
row k+1's content, or the recipe itself for the newest. Version numbers stay stable because rows are only added.
"""
import difflib
import html
import re
from dataclasses import dataclass, field
from datetime import datetime
from urllib.parse import urlparse

from markupsafe import Markup
from sqlalchemy import select

from . import kitchen
from .db import Recipe, RecipeVersion, User

# where a change came from: label, icon, css class
SOURCES = {
    "created": ("Created", "✎", "you"),
    "import": ("Imported", "↧", "imp"),
    "edit": ("Manual edit", "✎", "you"),  # label = the person's name when known
    "review": ("Kitchen review", "✦", "ai"),
    "twist": ("Twist", "✦", "ai"),
    "claude": ("Claude connector", "◆", "claude"),
    "restore": ("Rolled back", "↺", "rest"),
    "": ("Change", "•", "imp"),
}


@dataclass
class Version:
    number: int
    when: datetime | None
    source: str
    who: str               # person's name, or '' if unknown
    what: str              # one-line description of the change that made this version
    content: dict          # VERSION_FIELDS -> value
    current: bool = False
    changes: list[str] = field(default_factory=list)   # short summary vs the previous version

    @property
    def badge(self) -> tuple[str, str, str]:
        label, icon, cls = SOURCES.get(self.source, SOURCES[""])
        if self.source in ("edit", "created") and self.who:
            label = self.who
        return label or "Change", icon, cls


def _legacy(v: RecipeVersion) -> tuple[str, str]:
    """Rows from before sources were recorded: guess the source from the reason, drop the 'Before ...' wording."""
    reason = v.reason or ""
    low = reason.lower()
    if "kitchen review" in low:
        src = "review"
    elif "twist" in low:
        src = "twist"
    elif "claude" in low:
        src = "claude"
    elif "restor" in low:
        src = "restore"
    elif "edit" in low:
        src = "edit"
    else:
        src = ""
    what = re.sub(r"^before\s+(the\s+)?", "", reason, flags=re.I).strip()
    what = {"editing": "Edited", "restoring an older version": "Rolled back to an earlier version",
            "a change by claude": "Changed from Claude"}.get(what.lower(), what)
    what = re.sub(r"^a change by Claude:\s*", "", what, flags=re.I)
    what = re.sub(r"^restoring an older version \(Claude\)$", "Rolled back to an earlier version", what, flags=re.I)
    return src, (what[:1].upper() + what[1:]) if what else ""


def _content(obj) -> dict:
    return {f: getattr(obj, f) for f in kitchen.VERSION_FIELDS}


def as_recipe(r: Recipe, content: dict) -> Recipe:
    """A detached Recipe carrying a version's content, so the usual helpers (ingredient lines, steps) work."""
    return Recipe(kind=r.kind, **content)


def versions(db, r: Recipe) -> list[Version]:
    """All versions, oldest first; the last one is the recipe as it is now."""
    rows = list(db.scalars(select(RecipeVersion).where(RecipeVersion.recipe_id == r.id).order_by(RecipeVersion.id)))
    names = {u.id: u.name for u in db.scalars(select(User))}
    creator = names.get(r.created_by_id, "")
    if r.source_url:
        host = urlparse(r.source_url).netloc.removeprefix("www.")
        first = Version(1, r.created_at, "import", creator, f"Imported from {host}" if host else "Imported", {})
    else:
        first = Version(1, r.created_at, "created", creator, "First version", {})
    out = [first]
    for i, row in enumerate(rows):
        src, what = (row.source, row.reason) if row.source else _legacy(row)
        out.append(Version(i + 2, row.created_at, src, names.get(row.author_id, ""), what or "Changed", {}))
    contents = [_content(row) for row in rows] + [_content(r)]
    for v, c in zip(out, contents):
        v.content = c
    out[-1].current = True
    for prev, v in zip(out, out[1:]):
        v.changes = summary(r, prev.content, v.content)
        if v.what in ("Edited", "Changed", "") and v.changes:
            # a plain edit says nothing by itself: name it after what changed
            v.what = "; ".join(re.sub(r"^[~+−] ", "", c) for c in v.changes[:2])
            v.changes = v.changes[2:]
    if len(out) > 1 and not out[0].changes:
        n_i, n_s = len(kitchen.ingredient_lines(as_recipe(r, out[0].content))), len(as_recipe(r, out[0].content).steps)
        out[0].changes = [f"{n_i} ingredient{'s' if n_i != 1 else ''}, {n_s} step{'s' if n_s != 1 else ''}"]
    return out


# ------------------------------------------------------------------ summaries and tracked changes

def _lines(r: Recipe, c: dict) -> tuple[list[str], list[str]]:
    x = as_recipe(r, c)
    return kitchen.ingredient_lines(x), x.steps


def _mins(v) -> str:
    return "–" if v is None else f"{v} min"


def summary(r: Recipe, old: dict, new: dict, limit: int = 4) -> list[str]:
    """Short human lines saying what changed from old to new."""
    out: list[str] = []
    if old["title"] != new["title"]:
        out.append(f"Title: {new['title']}")
    if old["servings"] != new["servings"]:
        out.append(f"Serves {old['servings'] or '–'} → {new['servings'] or '–'}")
    for f, lbl in (("prep_minutes", "Prep"), ("cook_minutes", "Cook")):
        if old[f] != new[f]:
            out.append(f"{lbl} {_mins(old[f])} → {_mins(new[f])}")
    oi, os_ = _lines(r, old)
    ni, ns = _lines(r, new)
    sm = difflib.SequenceMatcher(None, oi, ni, autojunk=False)
    for op, a1, a2, b1, b2 in sm.get_opcodes():
        if op == "equal":
            continue
        if op == "replace" and a2 - a1 == 1 and b2 - b1 == 1:
            out.append(f"~ {oi[a1]} → {ni[b1]}")
            continue
        out += [f"− {x}" for x in oi[a1:a2]] + [f"+ {x}" for x in ni[b1:b2]]
    sm = difflib.SequenceMatcher(None, os_, ns, autojunk=False)
    for op, a1, a2, b1, b2 in sm.get_opcodes():
        if op == "equal":
            continue
        if op == "insert":
            out += [f"+ Step {b1 + k + 1}: {ns[b1 + k]}" for k in range(b2 - b1)]
        elif op == "delete":
            out += [f"− Step {a1 + k + 1}: {os_[a1 + k]}" for k in range(a2 - a1)]
        else:
            out += [f"~ Step {b1 + k + 1}: {ns[b1 + k]}" for k in range(b2 - b1)]
            if a2 - a1 > b2 - b1:
                out.append(f"− {a2 - a1 - (b2 - b1)} step(s) removed")
    if old["description"] != new["description"]:
        out.append("Description changed")
    if old["notes"] != new["notes"]:
        out.append("Notes changed")
    if r.kind == "bread" and old["bread"] != new["bread"] and oi == ni:
        out.append("Dough settings changed")
    if len(out) > limit:
        out = out[:limit - 1] + [f"and {len(out) - limit + 1} more"]
    return out


_TOKEN = re.compile(r"\s+|\w+|[^\w\s]", re.UNICODE)


def _words(a: str, b: str) -> Markup:
    """Word-level tracked changes from a to b: removed words struck out, added words marked."""
    ta, tb = _TOKEN.findall(a), _TOKEN.findall(b)
    out = []
    for op, a1, a2, b1, b2 in difflib.SequenceMatcher(None, ta, tb, autojunk=False).get_opcodes():
        if op in ("delete", "replace"):
            out.append(f'<del>{html.escape("".join(ta[a1:a2]))}</del>')
        if op in ("insert", "replace"):
            out.append(f'<ins>{html.escape("".join(tb[b1:b2]))}</ins>')
        if op == "equal":
            out.append(html.escape("".join(ta[a1:a2])))
    return Markup("".join(out))


def track_lines(a: list[str], b: list[str]) -> list[Markup]:
    """Line lists a -> b as one list of tracked-change lines."""
    out: list[Markup] = []
    for op, a1, a2, b1, b2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op == "equal":
            out += [Markup(html.escape(x)) for x in a[a1:a2]]
        elif op == "delete":
            out += [Markup(f'<del>{html.escape(x)}</del>') for x in a[a1:a2]]
        elif op == "insert":
            out += [Markup(f'<ins>{html.escape(x)}</ins>') for x in b[b1:b2]]
        else:
            n = max(a2 - a1, b2 - b1)
            for k in range(n):
                x = a[a1 + k] if a1 + k < a2 else None
                y = b[b1 + k] if b1 + k < b2 else None
                if x is not None and y is not None:
                    out.append(_words(x, y))
                elif x is not None:
                    out.append(Markup(f'<del>{html.escape(x)}</del>'))
                else:
                    out.append(Markup(f'<ins>{html.escape(y)}</ins>'))
    return out


def _val(v) -> str:
    return "" if v is None else str(v)


def tracked(r: Recipe, old: dict, new: dict | None) -> dict:
    """What the history page shows for a version: old with the changes up to new marked (new=None: no marks)."""
    oi, os_ = _lines(r, old)
    if new is None:
        new, ni, ns = old, oi, os_
    else:
        ni, ns = _lines(r, new)
    return {
        "title": _words(old["title"] or "", new["title"] or ""),
        "description": _words(old["description"] or "", new["description"] or ""),
        "servings": _words(_val(old["servings"]), _val(new["servings"])),
        "prep": _words(_val(old["prep_minutes"]), _val(new["prep_minutes"])),
        "cook": _words(_val(old["cook_minutes"]), _val(new["cook_minutes"])),
        "ingredients": track_lines(oi, ni),
        "steps": track_lines(os_, ns),
        "notes": track_lines([x for x in (old["notes"] or "").splitlines() if x.strip()],
                             [x for x in (new["notes"] or "").splitlines() if x.strip()]),
        "changed": old != new,
    }


# ------------------------------------------------------------------ using a version

def roll_back(db, r: Recipe, v: Version, user) -> None:
    """Make version v the current content. The content it replaces becomes a version too (so it can be undone)."""
    from .actions import recipe_change
    with recipe_change(db, r, f"Rolled back to version {v.number}", "restore", user):
        for f, val in v.content.items():
            setattr(r, f, val)
