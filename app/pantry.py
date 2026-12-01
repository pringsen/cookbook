"""Search by ingredient ("What can I cook?") and the quick find palette.

Pantry: the person lists what they have; every recipe that uses at least one of those things is sorted into
"ready to cook" (nothing missing), "missing one thing" and "missing two or three". Staples (salt, oil, ...) are
always assumed. Matching is by words, with plurals folded, so "tomato" matches "400 g chopped tomatoes".
"""
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date

from sqlalchemy import func, select

from . import ingredients as ing
from .db import CookLog, Recipe, Setting, owner_of, user_key

STAPLES_KEY = "pantry_staples"
DEFAULT_STAPLES = ("salt, black pepper, oil, olive oil, vegetable oil, butter, sugar, flour, water, garlic, "
                   "cumin, paprika, turmeric, curry powder, chili flakes, cinnamon, oregano, thyme, bay leaves, "
                   "baking powder, vinegar")
# Lines that never count as missing.
OPTIONAL_RE = re.compile(r"\b(optional|to serve|for serving|to garnish|for garnish|nach belieben|optional)\b", re.I)
# Words that describe an ingredient rather than name it; dropped for suggestions.
_DESCRIBERS = {"fresh", "chopped", "large", "small", "medium", "ripe", "finely", "roughly", "dried", "ground",
               "frisch", "frische", "frischer", "gehackt", "a", "of", "the", "thumb", "head", "sheet", "tin",
               "handful", "pinch", "bunch"}
MAX_MISSING = 3


def _word(w: str) -> str:
    return ing.normalize_name(w)


def words(text: str) -> list[str]:
    return [_word(w) for w in re.findall(r"[^\W\d_]+", text.lower()) if w]


def terms_from(raw: str) -> list[str]:
    """'Tomatoes, eggs,  feta' -> ['tomatoes', 'eggs', 'feta'] (lower case, de-duplicated, order kept)."""
    out: list[str] = []
    for t in re.split(r"[,;\n]+", raw or ""):
        t = re.sub(r"\s+", " ", t).strip().lower()
        if t and t not in out and words(t):
            out.append(t[:60])
    return out[:30]


def staples(db) -> list[str]:
    """This person's pantry staples (setting pantry_staples:<uid>), or the defaults."""
    s = db.get(Setting, user_key(STAPLES_KEY, owner_of(db) or 0))
    return terms_from(s.value if s and s.value.strip() else DEFAULT_STAPLES)


def line_name(line: str) -> str:
    return ing.parse(line).name


def _matches(term_words: list[str], line_words: set[str]) -> bool:
    """Every word of the term is in the line; a word of 4+ letters also matches the start of one ("tomat")."""
    return bool(term_words) and all(
        w in line_words or (len(w) >= 4 and any(lw.startswith(w) for lw in line_words)) for w in term_words)


@dataclass
class Match:
    recipe: Recipe
    have: list[str] = field(default_factory=list)      # the person's terms this recipe uses
    missing: list[str] = field(default_factory=list)   # ingredient lines they still need
    optional: list[str] = field(default_factory=list)  # optional lines they don't have

    @property
    def tier(self) -> int:
        return min(len(self.missing), 2)  # 0 ready, 1 one thing, 2 two or three


def match_recipe(r: Recipe, have: list[list[str]], have_labels: list[str], staple_words: list[list[str]]) -> Match:
    m = Match(r)
    for line in ing.lines(r.ingredients):
        if ing.is_header(line):
            continue
        lw = set(words(line_name(line)))
        if not lw:
            continue
        hit = [have_labels[i] for i, tw in enumerate(have) if _matches(tw, lw)]
        if hit:
            for h in hit:
                if h not in m.have:
                    m.have.append(h)
            continue
        if any(_matches(sw, lw) for sw in staple_words):
            continue
        (m.optional if OPTIONAL_RE.search(line) else m.missing).append(line)
    return m


def cook_from(db, have_terms: list[str]) -> tuple[list[list[Match]], int]:
    """Recipes that use at least one of the terms, as three tiers. Returns (tiers, count of recipes needing more)."""
    tiers: list[list[Match]] = [[], [], []]
    if not have_terms:
        return tiers, 0
    have = [words(t) for t in have_terms]
    staple_words = [words(s) for s in staples(db)]
    more = 0
    for r in db.scalars(select(Recipe).where(Recipe.kind != "meal")).all():
        m = match_recipe(r, have, have_terms, staple_words)
        if not m.have:
            continue
        if len(m.missing) > MAX_MISSING:
            more += 1
            continue
        tiers[m.tier].append(m)
    for t in tiers:
        t.sort(key=lambda m: (-len(m.have), len(m.missing), -(m.recipe.rating or 0), m.recipe.title.lower()))
    return tiers, more


def vocabulary(db, limit: int = 400) -> list[tuple[str, int]]:
    """Ingredient names used in the cookbook, most used first: suggestions for the "I have" box."""
    c: Counter = Counter()
    shown: dict[str, Counter] = {}  # folded name -> spellings seen ("onion", "onions")
    staple_words = [words(s) for s in staples(db)]
    for text in db.scalars(select(Recipe.ingredients).where(Recipe.kind != "meal")):
        seen = set()
        for line in ing.lines(text):
            if ing.is_header(line):
                continue
            name = " ".join(w for w in re.findall(r"[^\W\d_]+", line_name(line).lower()) if w not in _DESCRIBERS)
            key = " ".join(words(name))
            if not name or len(name.split()) > 3 or key in seen or \
                    any(_matches(sw, set(key.split())) for sw in staple_words):
                continue
            seen.add(key)
            c[key] += 1
            shown.setdefault(key, Counter())[name] += 1
    return [(shown[k].most_common(1)[0][0], n) for k, n in c.most_common(limit)]


# ---------------------------------------------------------------- quick find

def last_cooked(db) -> dict[int, date]:
    return dict(db.execute(select(CookLog.recipe_id, func.max(CookLog.cooked_on))
                           .where(CookLog.recipe_id.is_not(None)).group_by(CookLog.recipe_id)).all())


def ago(d: date | None, today: date) -> str:
    if not d:
        return "never cooked"
    n = (today - d).days
    if n <= 0:
        return "cooked today"
    if n == 1:
        return "cooked yesterday"
    if n < 14:
        return f"cooked {n} days ago"
    if n < 60:
        return f"cooked {n // 7} weeks ago"
    return f"cooked {n // 30} months ago"


def _fmt_min(m: int | None) -> str:
    if not m:
        return ""
    h, mm = divmod(m, 60)
    return f"{h} h {mm} min" if h and mm else f"{h} h" if h else f"{mm} min"


def quick_find(db, q: str, today: date, limit: int = 8) -> dict:
    """Grouped results for the quick find palette: where the words were found, plus a few things to do."""
    q = re.sub(r"\s+", " ", (q or "")).strip()
    cooked = last_cooked(db)

    def item(r: Recipe, why: str) -> dict:
        meta = [x for x in (_fmt_min(r.total_minutes), ago(cooked.get(r.id), today) if cooked.get(r.id) else "") if x]
        return {"id": r.id, "title": r.title, "why": why, "meta": meta, "url": f"/recipes/{r.id}",
                "cook_url": f"/recipes/{r.id}/cook", "kind": r.kind,
                "image": f"/media/{r.image}" if r.image else ""}

    if not q:
        recent = sorted(cooked.items(), key=lambda kv: kv[1], reverse=True)[:5]
        rs = [db.get(Recipe, rid) for rid, _ in recent]
        return {"q": "", "total": 0, "groups": [{"label": "Recently cooked",
                "items": [item(r, ", ".join(r.tag_list[:3])) for r in rs if r]}] if rs else [], "actions": []}

    qw = q.lower().split()
    groups: dict[str, list[dict]] = {"title": [], "ingredients": [], "tags": [], "text": []}
    for r in db.scalars(select(Recipe).order_by(Recipe.title)).all():
        hay = " ".join([r.title, r.tags, r.ingredients, r.description, r.notes]).lower()
        if not all(w in hay for w in qw):
            continue
        tl = r.title.lower()
        if all(w in tl for w in qw):
            groups["title"].append(item(r, " · ".join(r.tag_list[:3]) or r.description[:80]))
            continue
        line = next((l for l in ing.lines(r.ingredients) if not ing.is_header(l) and qw[0] in l.lower()), None)
        if line:
            groups["ingredients"].append(item(r, line.strip()))
            continue
        tag = next((t for t in r.tag_list if any(w in t.lower() for w in qw)), None)
        if tag:
            groups["tags"].append(item(r, "Tagged " + ", ".join(r.tag_list[:4])))
            continue
        groups["text"].append(item(r, _snippet(r.description + " " + r.notes, qw[0])))
    total = sum(len(v) for v in groups.values())
    labels = {"title": "In the title", "ingredients": "In the ingredients", "tags": "In the tags",
              "text": "In the description or notes"}
    out, left = [], limit
    for k, label in labels.items():
        if groups[k] and left > 0:
            out.append({"label": label, "items": groups[k][:left]})
            left -= len(out[-1]["items"])
    first = next((g["items"][0] for g in out), None)
    actions = []
    if first:
        actions.append({"icon": "＋", "html": ["Plan ", first["title"], " for a day this week"],
                        "url": first["url"] + "#plan"})
    actions.append({"icon": "≡", "html": ["Add ", q, " to the shopping list"], "post": "/shopping/add", "text": q})
    actions.append({"icon": "⌕", "html": ["What can I cook with ", q, "?"], "url": "/pantry?add=" + q})
    return {"q": q, "total": total, "groups": out, "actions": actions}


def _snippet(text: str, w: str, width: int = 70) -> str:
    i = text.lower().find(w)
    if i < 0:
        return text[:width]
    start = max(0, i - width // 2)
    return ("…" if start else "") + text[start:start + width].strip() + ("…" if start + width < len(text) else "")
