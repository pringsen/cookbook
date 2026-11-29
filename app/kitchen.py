"""Kitchen review and twists: AI suggestions expressed as small line edits on a recipe.

An edit is {"list": "ingredients"|"steps", "action": "replace"|"insert_after"|"remove", "index": n, "text": str,
"why": str}. index is the 1-based line number the AI saw (insert_after 0 = at the start). Review notes are
independent sets of edits, so any subset can be applied; twists are one set each.
"""
import difflib
import hashlib
import json
import re
from dataclasses import dataclass, field

from . import bread
from . import ingredients as ing
from .db import Recipe, RecipeReview, RecipeVersion, Twist

IMPACT_LABEL = {"big": "Big win", "medium": "Worth it", "polish": "Polish"}


# ---------------------------------------------------------------- recipe content

def ingredient_lines(r: Recipe) -> list[str]:
    if r.kind == "bread":
        return ing.lines(bread.ingredients_text(bread.compute(bread.load(r.bread))))
    return ing.lines(r.ingredients)


def basis(r: Recipe) -> str:
    """Fingerprint of the lines suggestions refer to; a suggestion made for other lines is never applied."""
    raw = json.dumps([r.kind, ingredient_lines(r), r.steps], ensure_ascii=False)
    return hashlib.sha1(raw.encode()).hexdigest()[:16]


def ai_text(r: Recipe) -> str:
    """The recipe with numbered lines, as the AI sees it."""
    out = [f"Title: {r.title}"]
    if r.description:
        out.append(f"Description: {r.description}")
    meta = []
    if r.servings:
        meta.append(f"serves {r.servings}")
    if r.prep_minutes:
        meta.append(f"prep {r.prep_minutes} min")
    if r.cook_minutes:
        meta.append(f"cook {r.cook_minutes} min")
    if meta:
        out.append("Info: " + ", ".join(meta))
    if r.tags:
        out.append(f"Tags: {r.tags}")
    out.append("\nIngredients:")
    out += [f"I{i}. {l}" for i, l in enumerate(ingredient_lines(r), 1)]
    out.append("\nSteps:")
    out += [f"S{i}. {s}" for i, s in enumerate(r.steps, 1)]
    if r.notes:
        out.append(f"\nCook's notes: {r.notes}")
    if r.kind == "bread":
        out.append("\nThis is a bread recipe: ingredient amounts come from a baker's-percentage table, so do not "
                   "edit ingredient lines; suggest step edits only.")
    return "\n".join(out)


def clean_edits(raw, r: Recipe) -> list[dict]:
    """Keep only well-formed edits that point at existing lines."""
    n = {"ingredients": len(ingredient_lines(r)), "steps": len(r.steps)}
    out = []
    for e in raw or []:
        lst, act = e.get("list"), e.get("action")
        if lst not in n or act not in ("replace", "insert_after", "remove"):
            continue
        if lst == "ingredients" and r.kind == "bread":
            continue
        try:
            idx = int(e.get("index"))
        except (TypeError, ValueError):
            continue
        lo = 0 if act == "insert_after" else 1
        text = str(e.get("text") or "").strip()
        if not lo <= idx <= n[lst] or (act != "remove" and not text):
            continue
        out.append({"list": lst, "action": act, "index": idx, "text": text[:500],
                    "why": str(e.get("why") or "").strip()[:300]})
    return out


# ---------------------------------------------------------------- applying edits

@dataclass
class Line:
    text: str
    orig: int | None = None      # 1-based original line number, None for inserted lines
    changed: bool = False
    why: str = ""


def apply_edits(lines: list[str], edits: list[dict]) -> list[Line]:
    """Apply one list's edits (all referring to the original numbering)."""
    replace, removed, inserts, whys = {}, set(), {}, {}
    for e in edits:
        i = e["index"]
        if e["action"] == "replace":
            replace[i] = e["text"]
            if e.get("why"):
                whys[i] = e["why"]
        elif e["action"] == "remove":
            removed.add(i)
        else:
            inserts.setdefault(i, []).append(Line(e["text"], None, True, e.get("why", "")))
    out = list(inserts.get(0, []))
    for i, text in enumerate(lines, 1):
        if i not in removed:
            new = replace.get(i)
            if new is not None and new != text:
                out.append(Line(new, i, True, whys.get(i, "")))
            else:
                out.append(Line(text, i))
        out += inserts.get(i, [])
    return out


def split(edits: list[dict]) -> tuple[list[dict], list[dict]]:
    return [e for e in edits if e["list"] == "ingredients"], [e for e in edits if e["list"] == "steps"]


# ---------------------------------------------------------------- side-by-side diff

_TOK = re.compile(r"\S+\s*|\s+")


def word_diff(old: str, new: str) -> tuple[list, list]:
    """Segments for the old line (deletions marked) and the new line (insertions marked): [(kind, text)]."""
    a, b = _TOK.findall(old), _TOK.findall(new)
    left, right = [], []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op == "equal":
            left.append(("", "".join(a[i1:i2])))
            right.append(("", "".join(b[j1:j2])))
        else:
            if i2 > i1:
                left.append(("del", "".join(a[i1:i2])))
            if j2 > j1:
                right.append(("ins", "".join(b[j1:j2])))
    # mostly rewritten or scattered changes: show the whole line as replaced, easier to read than confetti
    same = sum(len(t) for k, t in right if not k and t.strip())
    pieces = sum(1 for k, _ in left + right if k)
    if same < 0.5 * len(new.strip()) or pieces > 4:
        return [("del", old)], [("ins", new)]
    return left, right


@dataclass
class Side:
    ings: list = field(default_factory=list)    # [(segments, why, is_header)]
    steps: list = field(default_factory=list)


def compare(r: Recipe, edits: list[dict]) -> tuple[Side, Side, list[str], list[str]]:
    """Left (original, deletions marked) and right (new, insertions marked), plus the new line lists."""
    left, right = Side(), Side()
    new_lists = []
    for name, orig, eds in (("ings", ingredient_lines(r), split(edits)[0]), ("steps", r.steps, split(edits)[1])):
        new = apply_edits(orig, eds)
        kept = {l.orig for l in new if l.orig}
        changed = {l.orig: l for l in new if l.orig and l.changed}
        lrows = []
        for i, text in enumerate(orig, 1):
            if i not in kept:
                lrows.append(([("del", text)], "", ing.is_header(text)))
            elif i in changed:
                lrows.append((word_diff(text, changed[i].text)[0], "", ing.is_header(text)))
            else:
                lrows.append(([("", text)], "", ing.is_header(text)))
        rrows = []
        for l in new:
            if l.orig is None:
                segs = [("ins", l.text)]
            elif l.changed:
                segs = word_diff(orig[l.orig - 1], l.text)[1]
            else:
                segs = [("", l.text)]
            rrows.append((segs, l.why, ing.is_header(l.text)))
        setattr(left, name, lrows)
        setattr(right, name, rrows)
        new_lists.append([l.text for l in new])
    return left, right, new_lists[0], new_lists[1]


def count_changes(edits: list[dict]) -> tuple[int, int]:
    """Changed lines per list: replaced/removed lines plus inserted ones."""
    def n(es):
        return len({e["index"] for e in es if e["action"] != "insert_after"}) + \
            sum(1 for e in es if e["action"] == "insert_after")
    i, s = split(edits)
    return n(i), n(s)


# ---------------------------------------------------------------- reviews

def store_review(r: Recipe, data: dict) -> dict:
    notes = []
    for n, raw in enumerate(data.get("notes") or [], 1):
        edits = clean_edits(raw.get("edits"), r)
        if not edits:
            continue
        impact = raw.get("impact") if raw.get("impact") in IMPACT_LABEL else "medium"
        notes.append({"id": n, "title": str(raw.get("title", "")).strip()[:200],
                      "why": str(raw.get("why", "")).strip()[:600], "impact": impact,
                      "effort": str(raw.get("effort", "")).strip()[:40], "edits": edits})
    # notes must not touch the same line; drop later ones that do
    used, kept = set(), []
    for note in notes:
        keys = {(e["list"], e["index"]) for e in note["edits"] if e["action"] != "insert_after"}
        if keys & used:
            continue
        used |= keys
        kept.append(note)
    for i, note in enumerate(kept, 1):
        note["n"] = i
    verdict = data.get("verdict") if data.get("verdict") in ("good", "improve") else "improve"
    if not any(n["impact"] in ("big", "medium") for n in kept):
        verdict = "good"
    return {"verdict": verdict, "headline": str(data.get("headline", "")).strip()[:800],
            "biggest_win": str(data.get("biggest_win", "")).strip()[:300] if kept else "",
            "good_points": [str(g).strip()[:200] for g in (data.get("good_points") or [])[:4] if str(g).strip()],
            "tip": str(data.get("tip", "")).strip()[:300], "notes": kept}


def review_data(rv: RecipeReview | None, r: Recipe) -> dict | None:
    """The review to show, or None if there is none or it was made for different lines."""
    if not rv or rv.basis != basis(r):
        return None
    try:
        return json.loads(rv.data)
    except ValueError:
        return None


def notes_at(review: dict | None) -> dict:
    """Where each note is shown on the recipe page: under the first line it changes."""
    out = {}
    for note in (review or {}).get("notes", []):
        e = note["edits"][0]
        key = ("i" if e["list"] == "ingredients" else "s", max(1, e["index"]) - 1)
        out.setdefault(key, []).append(note)
    return out


def marks(review: dict | None, r: Recipe, scaled: bool) -> dict:
    """Underline the words a replace-edit changes, on the recipe page: {("i"|"s", index0): segments}."""
    out = {}
    lists = {"ingredients": ingredient_lines(r), "steps": r.steps}
    for note in (review or {}).get("notes", []):
        for e in note["edits"]:
            if e["action"] != "replace" or (e["list"] == "ingredients" and scaled):
                continue
            old = lists[e["list"]][e["index"] - 1]
            segs = [("mark" if k == "del" else "", t) for k, t in word_diff(old, e["text"])[0]]
            out[("i" if e["list"] == "ingredients" else "s", e["index"] - 1)] = segs
    return out


def selected_edits(review: dict, ids: list[int]) -> list[dict]:
    """The edits of the chosen notes; each note's first edit carries the note's title as its reason."""
    out = []
    for n in review["notes"]:
        if n["id"] in ids:
            for k, e in enumerate(n["edits"]):
                reason = re.split(r"(?<=[.!?])\s", n["why"].strip(), maxsplit=1)[0] if n["why"] else n["title"]
                out.append({**e, "why": e.get("why") or (reason if k == 0 else "")})
    return out


# ---------------------------------------------------------------- twists

def twist_edits(t: Twist) -> list[dict]:
    try:
        return json.loads(t.edits)
    except ValueError:
        return []


def twist_valid(t: Twist) -> bool:
    return t.basis == basis(t.recipe)


def twist_change_label(t: Twist) -> str:
    i, s = count_changes(twist_edits(t))
    parts = []
    if i:
        parts.append(f"{i} ingredient{'s' if i != 1 else ''}")
    if s:
        parts.append(f"{s} step{'s' if s != 1 else ''}")
    txt = " and ".join(parts) + " change" if parts else "Small change"
    if t.minutes_delta:
        txt += f" · {'+' if t.minutes_delta > 0 else '−'}{abs(t.minutes_delta)} min"
    return txt


# ---------------------------------------------------------------- versions

VERSION_FIELDS = ("title", "description", "servings", "prep_minutes", "cook_minutes", "ingredients",
                  "instructions", "notes", "bread")


def snapshot(r: Recipe, reason: str, source: str = "", author=None) -> RecipeVersion:
    """The recipe's content right now, labelled with the change that is about to happen (see RecipeVersion)."""
    return RecipeVersion(recipe_id=r.id, reason=reason[:200], source=source,
                         author_id=getattr(author, "id", None), **{f: getattr(r, f) for f in VERSION_FIELDS})


def content_key(r: Recipe) -> tuple:
    return tuple(getattr(r, f) for f in VERSION_FIELDS)


def set_lines(r: Recipe, ingredients: list[str], steps: list[str]) -> None:
    """Write new ingredient and step lines (bread recipes keep their dough table)."""
    if r.kind != "bread":
        r.ingredients = "\n".join(ingredients)
    r.instructions = "\n".join(steps)
