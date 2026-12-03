"""Guest book: who you cook for, what they have been served, and what they can't or love to eat.

Guests are the names written in "for whom" on the cooking log and the meal planner (comma separated, free text).
A Guest row only exists once you write a food profile for someone. A profile is a list of traits:
  allergy, intolerance  always warn
  dislike, like         warn only when marked strong ("really dislikes" / "loves"); mild ones are just noted
Each trait matches ingredient lines by words. Common allergens and intolerances know their ingredients
("Lactose" -> milk, cream, butter, cheese, …, but not coconut milk); anything else matches its own name
("Mushrooms" -> any line with "mushroom"). A like or dislike that names a recipe matches that recipe.
"""
from __future__ import annotations

import calendar as cal
import re
from dataclasses import dataclass, field
from datetime import date

from sqlalchemy import func, select

from . import meals
from . import ingredients as ing
from .db import CookLog, Guest, MealPlan, Recipe

KINDS = ("allergy", "intolerance", "like", "dislike")
KIND_LABEL = {"allergy": "Allergic to", "intolerance": "Intolerant to", "like": "Likes", "dislike": "Dislikes"}
ICON = {"allergy": "⚠", "intolerance": "!", "dislike": "✕", "like": "♥"}
SEVERITY = {"allergy": 0, "intolerance": 1, "dislike": 2, "like": 3}

# name -> (aliases, words that count, phrases that don't count)
GROUPS: dict[str, tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]] = {
    "Lactose": (("lactose", "dairy", "milk", "milk products"),
                ("milk", "cream", "butter", "cheese", "parmesan", "parmigiano", "pecorino", "feta", "mozzarella",
                 "burrata", "ricotta", "mascarpone", "yoghurt", "yogurt", "quark", "crème fraîche", "creme fraiche",
                 "sour cream", "buttermilk", "ghee", "custard", "gruyère", "gruyere", "cheddar", "emmental",
                 "brie", "camembert", "paneer", "kefir", "whey", "ice cream"),
                ("coconut milk", "coconut cream", "oat milk", "oat cream", "soy milk", "soya milk", "almond milk",
                 "rice milk", "peanut butter", "almond butter", "cocoa butter", "nut butter", "butternut",
                 "butter bean", "cream of tartar", "lactose-free", "lactose free", "vegan", "dairy-free")),
    "Gluten": (("gluten", "wheat", "coeliac", "celiac"),
               ("flour", "wheat", "spelt", "rye", "barley", "bread", "pasta", "spaghetti", "linguine", "tagliatelle",
                "penne", "fusilli", "macaroni", "lasagne", "lasagna", "ditalini", "orzo", "noodle", "couscous",
                "bulgur", "semolina", "pastry", "breadcrumb", "panko", "soy sauce", "beer", "malt", "seitan",
                "tortilla", "pita", "naan", "croissant", "brioche", "gnocchi", "dumpling", "biscuit", "cracker"),
               ("gluten-free", "gluten free", "rice flour", "corn flour", "cornflour", "maize flour",
                "almond flour", "buckwheat", "chickpea flour", "gram flour", "coconut flour", "potato flour",
                "tapioca", "rice noodle", "tamari", "corn tortilla")),
    "Eggs": (("egg", "eggs"), ("egg", "mayonnaise", "mayo", "aioli", "meringue", "hollandaise", "brioche"),
             ("eggplant", "egg-free", "egg free", "vegan mayo")),
    "Peanuts": (("peanut", "peanuts"), ("peanut", "satay"), ()),
    "Tree nuts": (("nuts", "nut", "tree nuts", "tree nut"),
                  ("almond", "hazelnut", "walnut", "cashew", "pecan", "pistachio", "macadamia", "brazil nut",
                   "pine nut", "nut", "marzipan", "praline", "nutella", "frangipane"),
                  ("nutmeg", "coconut", "butternut", "peanut", "nutritional yeast", "doughnut", "donut",
                   "water chestnut")),
    "Sesame": (("sesame",), ("sesame", "tahini", "halva", "gomasio", "za'atar", "zaatar"), ()),
    "Fish": (("fish",), ("fish", "salmon", "tuna", "cod", "anchov", "sardine", "mackerel", "trout", "haddock",
                         "halibut", "sea bass", "bream", "pollock", "herring", "worcestershire"), ("shellfish",)),
    "Shellfish": (("shellfish", "crustaceans", "seafood"),
                  ("shrimp", "prawn", "crab", "lobster", "langoustine", "crayfish", "mussel", "clam", "oyster",
                   "scallop", "squid", "calamari", "octopus"), ()),
    "Soy": (("soy", "soya"), ("soy", "soya", "tofu", "edamame", "miso", "tempeh", "tamari"), ()),
    "Celery": (("celery",), ("celery", "celeriac"), ()),
    "Mustard": (("mustard",), ("mustard",), ()),
    "Sulphites": (("sulphites", "sulfites", "sulphite", "sulfite"),
                  ("wine", "vinegar", "dried apricot", "port", "sherry"), ("rice vinegar",)),
    "Fructose": (("fructose",), ("honey", "agave", "apple", "pear", "mango", "dried fruit", "syrup"), ()),
    "Histamine": (("histamine",), ("wine", "aged cheese", "parmesan", "salami", "sauerkraut", "soy sauce",
                                   "vinegar", "tomato", "spinach", "tuna", "anchov"), ()),
}
COMMON_ALLERGIES = ["Peanuts", "Tree nuts", "Eggs", "Fish", "Shellfish", "Sesame", "Soy", "Celery", "Mustard",
                    "Lactose", "Gluten"]
COMMON_INTOLERANCES = ["Lactose", "Gluten", "Fructose", "Histamine", "Sulphites"]

# Swaps suggested next to an ingredient that clashes (by the matched word).
SWAPS = {
    "butter": "olive oil or lactose-free butter", "cream": "oat cream or lactose-free cream",
    "milk": "lactose-free or oat milk", "parmesan": "Aged parmesan is almost lactose-free, or serve it on the side",
    "cheese": "lactose-free cheese", "yoghurt": "lactose-free or soy yoghurt", "yogurt": "lactose-free or soy yogurt",
    "feta": "lactose-free feta or leave it out", "crème fraîche": "lactose-free crème fraîche",
    "creme fraiche": "lactose-free crème fraîche", "sour cream": "lactose-free sour cream",
    "mozzarella": "lactose-free mozzarella", "ricotta": "lactose-free ricotta",
    "flour": "a gluten-free flour blend", "pasta": "gluten-free pasta", "spaghetti": "gluten-free spaghetti",
    "noodle": "rice noodles", "bread": "gluten-free bread", "breadcrumb": "gluten-free breadcrumbs",
    "couscous": "quinoa or rice", "bulgur": "quinoa", "soy sauce": "tamari (gluten-free)",
    "pastry": "gluten-free pastry", "ditalini": "gluten-free pasta", "orzo": "rice",
    "egg": "when baking, 1 tbsp ground flax + 3 tbsp water per egg", "mayonnaise": "egg-free mayo",
    "wine": "stock with a splash of vinegar-free lemon juice", "peanut": "sunflower seeds",
    "hazelnut": "toasted seeds", "walnut": "toasted pumpkin seeds", "almond": "toasted seeds",
}


def split_names(text: str | None) -> list[str]:
    seen, out = set(), []
    for p in (text or "").split(","):
        p = " ".join(p.split())
        if p and p.lower() not in seen:
            seen.add(p.lower())
            out.append(p)
    return out


def join_names(names: list[str]) -> str:
    return ", ".join(split_names(", ".join(names)))[:500]


def has_name(text: str | None, name: str) -> bool:
    return name.lower() in {n.lower() for n in split_names(text)}


def _stem(w: str) -> str:
    w = w.strip().lower()
    if len(w) > 4 and w.endswith("ies"):
        return w[:-3] + "y"
    if len(w) > 4 and w.endswith(("oes", "ches", "shes")):
        return w[:-2]
    if len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
        return w[:-1]
    return w


def group_of(label: str) -> str | None:
    lo = label.strip().lower()
    for name, (aliases, _, _) in GROUPS.items():
        if lo == name.lower() or lo in aliases:
            return name
    return None


def trait_words(t: dict) -> tuple[list[str], list[str]]:
    """The words a trait matches, and the phrases that don't count."""
    g = group_of(t.get("label", ""))
    words: list[str] = []
    excepts: list[str] = []
    if g:
        words += list(GROUPS[g][1])
        excepts += list(GROUPS[g][2])
    else:
        words.append(_stem(t.get("label", "")))
    words += [_stem(w) for w in str(t.get("words", "")).split(",") if w.strip()]
    excepts += [w.strip().lower() for w in str(t.get("except", "")).split(",") if w.strip()]
    return [w for w in words if w], excepts


def _hit(text: str, words: list[str], excepts: list[str]) -> str | None:
    lo = " " + text.lower() + " "
    for e in excepts:
        if e.endswith("free"):  # "gluten-free flour": the qualifier covers the word after it
            lo = re.sub(re.escape(e) + r"\s+[\w'-]+", " ", lo)
        lo = lo.replace(e, " ")
    for w in words:
        if re.search(r"(?<![a-zà-ÿ])" + re.escape(w), lo):
            return w
    return None


@dataclass
class Note:
    guest: str
    kind: str
    label: str
    strong: bool
    line: str = ""      # the ingredient line, or "" when the whole recipe matched
    index: int = -1     # position of that line in the recipe's ingredient list
    word: str = ""

    @property
    def warns(self) -> bool:
        return self.kind in ("allergy", "intolerance") or self.strong

    @property
    def icon(self) -> str:
        return ICON[self.kind] + (ICON[self.kind] if self.kind == "dislike" and self.strong else "")

    @property
    def text(self) -> str:
        what = "this" if self.word == "@" else self.label.lower()
        if self.kind == "like":
            return ("loves " if self.strong else "likes ") + what
        if self.kind == "dislike":
            return ("really dislikes " if self.strong else "dislikes ") + what
        return f"{KIND_LABEL[self.kind].lower()} {what}"

    @property
    def swap(self) -> str:
        if self.kind == "like" or not self.line:
            return ""
        if self.kind == "dislike":
            return "Leave it out or swap it"
        lo = self.line.lower()
        for k, v in SWAPS.items():
            if k in lo:
                return v if v[:1].isupper() else "Try " + v
        return ""


def check(r: Recipe, guests: list[Guest], lines: list[str] | None = None) -> list[Note]:
    """Everything in this recipe that one of these guests can't have, dislikes or loves, most serious first.
    One note per ingredient line and trait; a like or dislike that names the recipe gives one note for it."""
    if lines is None:
        lines = meals.lines_for(r)
    out: list[Note] = []
    title = (r.title or "").lower()
    for g in guests:
        for t in g.traits:
            kind = t.get("kind")
            if kind not in KINDS:
                continue
            label, strong = str(t.get("label", "")).strip(), bool(t.get("strong"))
            if kind in ("like", "dislike") and label.lower() == title:
                out.append(Note(g.name, kind, label, strong, word="@"))
                continue
            words, excepts = trait_words(t)
            found = False
            for i, line in enumerate(lines):
                if ing.is_header(line):
                    continue
                w = _hit(line, words, excepts)
                if w:
                    out.append(Note(g.name, kind, label, strong, line, i, w))
                    found = True
            if not found and kind in ("like", "dislike") and _hit(title, words, excepts):
                out.append(Note(g.name, kind, label, strong, word="title"))
    out.sort(key=lambda n: (SEVERITY[n.kind], not n.strong, n.index))
    return out


def summary(notes: list[Note]) -> list[Note]:
    """One note per guest and trait (the first line it hit), for compact lists."""
    seen, out = set(), []
    for n in notes:
        k = (n.guest.lower(), n.kind, n.label.lower())
        if k not in seen:
            seen.add(k)
            out.append(n)
    return out


def warnings(r: Recipe, guests: list[Guest]) -> list[Note]:
    """What the planner and recipe page show: allergies, intolerances, strong dislikes and loves."""
    return [n for n in summary(check(r, guests)) if n.warns]


def verdict(notes: list[Note]) -> str:
    """no: someone is allergic; swap: an intolerance or strong dislike; love: someone likes it; ok."""
    kinds = {(n.kind, n.strong) for n in notes}
    if any(k == "allergy" for k, _ in kinds):
        return "no"
    if any(k == "intolerance" for k, _ in kinds) or ("dislike", True) in kinds:
        return "swap"
    if any(k == "like" for k, _ in kinds):
        return "love"
    return "ok"


# ---------------------------------------------------------------- looking guests up

def profiles(db, names: list[str]) -> list[Guest]:
    """Guest rows for these names (case-insensitive). Names without a profile are left out."""
    if not names:
        return []
    want = {n.lower() for n in names}
    rows = [g for g in db.scalars(select(Guest)) if g.name.lower() in want]
    order = {n.lower(): i for i, n in enumerate(names)}
    return sorted(rows, key=lambda g: order.get(g.name.lower(), 99))


def get(db, name: str) -> Guest | None:
    lo = name.strip().lower()
    return next((g for g in db.scalars(select(Guest)) if g.name.lower() == lo), None)


def get_or_create(db, name: str) -> Guest:
    g = get(db, name)
    if not g:
        g = Guest(name=" ".join(name.split())[:120], profile="[]")
        db.add(g)
        db.flush()
    return g


def known_names(db) -> list[str]:
    """Everyone in the guest book: names from the cooking log, the planner and the profiles."""
    names: dict[str, str] = {}
    for (text,) in db.execute(select(CookLog.guests).where(CookLog.guests != "")):
        for n in split_names(text):
            names.setdefault(n.lower(), n)
    for (text,) in db.execute(select(MealPlan.guests).where(MealPlan.guests != "")):
        for n in split_names(text):
            names.setdefault(n.lower(), n)
    for g in db.scalars(select(Guest)):
        names[g.name.lower()] = g.name
    return sorted(names.values(), key=str.lower)


def logs_for(db, name: str) -> list[CookLog]:
    """Every meal served to this person, oldest first (all years)."""
    rows = db.scalars(select(CookLog).where(func.lower(CookLog.guests).contains(name.lower()))
                      .order_by(CookLog.cooked_on, CookLog.id)).all()
    return [l for l in rows if has_name(l.guests, name)]


def plans_for(db, name: str, since: date) -> list[MealPlan]:
    rows = db.scalars(select(MealPlan).where(MealPlan.day >= since, MealPlan.cooked.is_(False),
                                             func.lower(MealPlan.guests).contains(name.lower()))
                      .order_by(MealPlan.day, MealPlan.id)).all()
    return [e for e in rows if has_name(e.guests, name)]


@dataclass
class GuestBook:
    name: str
    guest: Guest | None
    logs: list[CookLog]
    years: list[tuple[int, list[tuple[date, list[CookLog]]]]] = field(default_factory=list)
    counts: dict[str, int] = field(default_factory=dict)
    visits: int = 0


def book(db, name: str) -> GuestBook:
    logs = logs_for(db, name)
    by_day: dict[date, list[CookLog]] = {}
    for l in logs:
        by_day.setdefault(l.cooked_on, []).append(l)
    years: dict[int, list] = {}
    for d in sorted(by_day, reverse=True):
        years.setdefault(d.year, []).append((d, by_day[d]))
    counts: dict[str, int] = {}
    for l in logs:
        counts[l.label.lower()] = counts.get(l.label.lower(), 0) + 1
    return GuestBook(name=name, guest=get(db, name), logs=logs, years=sorted(years.items(), reverse=True),
                     counts=counts, visits=len(by_day))


def favourites(logs: list[CookLog], limit: int = 4) -> list[dict]:
    """Dishes they had most often / rated best."""
    agg: dict[str, dict] = {}
    for l in logs:
        a = agg.setdefault(l.label.lower(), {"label": l.label, "recipe": l.recipe, "n": 0, "rating": 0})
        a["n"] += 1
        a["rating"] = max(a["rating"], l.rating or 0)
    rows = [a for a in agg.values() if a["rating"] >= 4 or a["n"] > 1]
    rows.sort(key=lambda a: (-a["rating"], -a["n"], a["label"].lower()))
    return rows[:limit]


def never_served(db, logs: list[CookLog], guest: Guest | None, limit: int = 4) -> list[Recipe]:
    """Well-liked recipes this person hasn't had yet that don't clash with their profile."""
    had = {l.recipe_id for l in logs if l.recipe_id}
    out = []
    for r in db.scalars(select(Recipe).where(Recipe.kind != "meal").order_by(Recipe.rating.desc().nulls_last(),
                                                                              Recipe.favorite.desc(), Recipe.title)):
        if r.id in had:
            continue
        if guest and verdict(check(r, [guest])) in ("no", "swap"):
            continue
        out.append(r)
        if len(out) >= limit:
            break
    return out


def selection(names) -> list[str]:
    """A "Cooked for" selection from query values (str or list, each may hold commas), de-duplicated."""
    if isinstance(names, str):
        names = [names]
    return split_names(", ".join(n for n in (names or []) if n))


def served_any(text: str | None, sel: list[str]) -> bool:
    have = {n.lower() for n in split_names(text)}
    return any(n.lower() in have for n in sel)


@dataclass
class DayState:
    state: str            # "all": every selected person was served that day; "some": only part of them; "none"
    hit: list[str]        # the selected people who were served that day
    missing: list[str]


def day_states(logs: list[CookLog], sel: list[str]) -> dict[date, DayState]:
    """Per day (all meals of the day together), which of the selected people were served."""
    who: dict[date, set[str]] = {}
    for l in logs:
        who.setdefault(l.cooked_on, set()).update(n.lower() for n in split_names(l.guests))
    out = {}
    for d, names in who.items():
        hit = [n for n in sel if n.lower() in names]
        out[d] = DayState("all" if sel and len(hit) == len(sel) else "some" if hit else "none", hit,
                          [n for n in sel if n.lower() not in names])
    return out


def initials(sel: list[str]) -> dict[str, str]:
    """Short labels for the day chips: first letter, or more letters where two people would clash (Oma/Opa)."""
    out = {}
    for n in sel:
        k = 1
        while k < len(n) and any(o != n and o[:k].lower() == n[:k].lower() for o in sel):
            k += 1
        out[n] = n[:k]
    return out


def all_label(sel: list[str]) -> str:
    """Legend text for a day where everyone selected was served."""
    if len(sel) == 1:
        return f"Served to {sel[0]}"
    if len(sel) == 2:
        return "Both were served"
    words = {3: "three", 4: "four", 5: "five", 6: "six"}
    return f"All {words.get(len(sel), len(sel))} were served"


def names_text(sel: list[str], last: str = "and") -> str:
    return sel[0] if len(sel) == 1 else ", ".join(sel[:-1]) + f" {last} " + sel[-1]


# ---------------------------------------------------------------- year at a glance

@dataclass
class Month:
    first: date
    weeks: list[list[date | None]]


def year_view(logs: list[CookLog], guest, year: int) -> dict:
    """Data for the 12-month view. `logs` are all cooking-log rows (any year); `guest` is one name or a list of
    names: days where all of them were served are filled, days with only some of them lightly."""
    sel = selection(guest)
    in_year = [l for l in logs if l.cooked_on.year == year]
    cooked: dict[date, list[CookLog]] = {}
    for l in in_year:
        cooked.setdefault(l.cooked_on, []).append(l)
    states = day_states(in_year, sel) if sel else {}
    hit = {d for d, s in states.items() if s.state == "all"}
    months = []
    c = cal.Calendar(firstweekday=0)
    for m in range(1, 13):
        weeks = [[d if d.month == m else None for d in w] for w in c.monthdatescalendar(year, m)]
        months.append(Month(date(year, m, 1), weeks))
    mine = [l for l in logs if (served_any(l.guests, sel) if sel else True)]
    years = sorted({l.cooked_on.year for l in logs} | {year, date.today().year})
    strip = []
    for y in years:
        ys = [l for l in mine if l.cooked_on.year == y]
        per_month = [0] * 12
        for l in ys:
            per_month[l.cooked_on.month - 1] += 1
        strip.append({"year": y, "days": len({l.cooked_on for l in ys}), "meals": len(ys), "months": per_month,
                      "max": max(per_month) or 1})
    listed = sorted((l for l in in_year if (served_any(l.guests, sel) if sel else True)),
                    key=lambda l: (l.cooked_on, l.id), reverse=True)
    return {"year": year, "months": months, "cooked": cooked, "hit": hit, "states": states, "sel": sel,
            "strip": strip, "list": listed, "days": len({l.cooked_on for l in listed}),
            "n_all": len(hit), "n_some": sum(1 for s in states.values() if s.state == "some")}


def parse_traits_form(form) -> dict | None:
    kind = str(form.get("kind", ""))
    label = " ".join(str(form.get("label", "")).split())[:80]
    if kind not in KINDS or not label:
        return None
    g = group_of(label)
    return {"kind": kind, "label": g or label[:1].upper() + label[1:], "strong": bool(form.get("strong")),
            "words": str(form.get("words", "")).strip()[:300], "except": str(form.get("except", "")).strip()[:300]}
