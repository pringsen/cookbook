"""AI meal plan for the next five days ("Plan the next 5 days" on the meal planner).

You say how much time each day has (workdays default to quick, weekends and public holidays to any time), who is
eating, and anything else you want. The AI picks dishes from your cookbook so that ingredients bought for one day
get used up on another (and a big pot can come back as leftovers), never serves the same dish more than two days
in a row, never gives a guest something they are allergic or intolerant to, avoids their dislikes and counts their
likes in a dish's favour. The server checks every rule again and replaces any pick that breaks one.

The sheet is kept per person in the settings table (key ai_plan:<uid>) as JSON:
  {"start": "2026-12-04", "meal": "dinner", "home": 2, "weight": "clearly", "wishes": "",
   "days": [{"day": "2026-12-04", "budget": "quick", "guests": ["Anna"], "locked": false, "recipe_id": 7,
             "leftovers_from": "", "why": "...", "notes": [{"kind": "love|ok|swap", "text": "..."}]}, ...],
   "shared": [{"what": "Mushrooms", "buy": "500 g", "cooked": false, "uses": [{"day": "...", "amount": "200 g"}]}],
   "checks": ["..."], "summary": "...", "planned": true}
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date, timedelta

from sqlalchemy import select

from . import ai
from . import guests as gb
from . import meals
from . import ingredients as ing
from .db import CookLog, Guest, MealPlan, Recipe, get_setting, set_setting, user_key

DAYS = 5
MAX_IN_A_ROW = 2
REHEAT_MINUTES = 10
STATE_KEY = "ai_plan"
COUNTRY_KEY = "holiday_country"
HOME_KEY = "ai_plan_home"

# budget -> (label, minutes; None = any time, 0 = not cooking that day)
BUDGETS = {"quick": ("≤ 30 min", 30), "hour": ("1 h", 60), "any": ("Any time", None), "skip": ("Skip", 0)}
WEIGHTS = {
    "little": ("A little", "Count a guest's likes only as a tie-breaker."),
    "clearly": ("Clearly", "Prefer dishes a guest likes when they are eating, as long as the other rules allow."),
    "lot": ("A lot", "Build the days with guests around what they like whenever the other rules allow."),
}
COUNTRIES = {"AT": "Austria", "DE": "Germany", "CH": "Switzerland", "": "No public holidays"}
WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


# ---------------------------------------------------------------- public holidays

def easter(year: int) -> date:
    """Easter Sunday (Gregorian calendar, anonymous algorithm)."""
    a, b, c = year % 19, year // 100, year % 100
    d, e = b // 4, b % 4
    g = (8 * b + 13) // 25
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 19 * l) // 433
    month = (h + l - 7 * m + 90) // 25
    return date(year, month, (h + l - 7 * m + 33 * month + 19) % 32)


def holidays(year: int, country: str) -> dict[date, str]:
    """Nationwide public holidays (days off work) for a country."""
    if country not in ("AT", "DE", "CH"):
        return {}
    e = easter(year)
    d = lambda m, day: date(year, m, day)  # noqa: E731
    if country == "AT":
        return {d(1, 1): "Neujahr", d(1, 6): "Heilige Drei Könige", e + timedelta(1): "Ostermontag",
                d(5, 1): "Staatsfeiertag", e + timedelta(39): "Christi Himmelfahrt", e + timedelta(50): "Pfingstmontag",
                e + timedelta(60): "Fronleichnam", d(8, 15): "Mariä Himmelfahrt", d(10, 26): "Nationalfeiertag",
                d(11, 1): "Allerheiligen", d(12, 8): "Mariä Empfängnis", d(12, 25): "Christtag",
                d(12, 26): "Stefanitag"}
    if country == "DE":
        return {d(1, 1): "Neujahr", e - timedelta(2): "Karfreitag", e + timedelta(1): "Ostermontag",
                d(5, 1): "Tag der Arbeit", e + timedelta(39): "Christi Himmelfahrt", e + timedelta(50): "Pfingstmontag",
                d(10, 3): "Tag der Deutschen Einheit", d(12, 25): "1. Weihnachtstag", d(12, 26): "2. Weihnachtstag"}
    return {d(1, 1): "Neujahr", e - timedelta(2): "Karfreitag", e + timedelta(1): "Ostermontag",
            e + timedelta(39): "Auffahrt", e + timedelta(50): "Pfingstmontag", d(8, 1): "Bundesfeier",
            d(12, 25): "Weihnachten", d(12, 26): "Stephanstag"}


def holiday(day: date, country: str) -> str:
    return holidays(day.year, country).get(day, "")


def default_budget(day: date, country: str) -> str:
    return "any" if day.weekday() >= 5 or holiday(day, country) else "quick"


def country_of(db, uid: int) -> str:
    c = get_setting(db, user_key(COUNTRY_KEY, uid), "AT")
    return c if c in COUNTRIES else "AT"


# ---------------------------------------------------------------- the sheet's state

def new_state(start: date, country: str, home: int = 2, meal: str = "dinner") -> dict:
    return {"start": start.isoformat(), "meal": meal, "home": home, "weight": "clearly", "wishes": "",
            "days": [{"day": (start + timedelta(i)).isoformat(), "budget": default_budget(start + timedelta(i), country),
                      "guests": [], "locked": False, "recipe_id": None, "leftovers_from": "", "why": "", "notes": []}
                     for i in range(DAYS)],
            "shared": [], "checks": [], "summary": "", "planned": False}


def load(db, uid: int, today: date) -> dict:
    """This person's sheet, or a fresh one starting tomorrow. A sheet whose days have passed starts over."""
    country = country_of(db, uid)
    try:
        st = json.loads(get_setting(db, user_key(STATE_KEY, uid)) or "null")
    except ValueError:
        st = None
    if not isinstance(st, dict) or len(st.get("days") or []) != DAYS or st.get("start", "") < today.isoformat():
        home = int(get_setting(db, user_key(HOME_KEY, uid), "2") or 2)
        st = new_state(today + timedelta(1), country, home)
    return st


def save(db, uid: int, st: dict) -> None:
    set_setting(db, user_key(STATE_KEY, uid), json.dumps(st, ensure_ascii=False))
    set_setting(db, user_key(HOME_KEY, uid), str(st.get("home") or 1))


def clean_names(names) -> list[str]:
    return gb.split_names(", ".join(str(n) for n in names if n))


def read_form(form, st: dict, country: str, today: date) -> dict:
    """Apply the sheet's form fields (times, guests, locks, wishes, start day...) to the state."""
    start = st["start"]
    try:
        new_start = date.fromisoformat(str(form.get("start") or start))
    except ValueError:
        new_start = date.fromisoformat(start)
    new_start = max(new_start, today)
    meal = str(form.get("meal") or st.get("meal") or "dinner")
    try:
        home = max(1, min(20, int(form.get("home") or st.get("home") or 2)))
    except ValueError:
        home = st.get("home") or 2
    if new_start.isoformat() != start:
        st = new_state(new_start, country, home, meal)
    st["meal"] = meal if meal in ("breakfast", "lunch", "dinner", "snack") else "dinner"
    st["home"] = home
    w = str(form.get("weight") or st.get("weight") or "clearly")
    st["weight"] = w if w in WEIGHTS else "clearly"
    if "wishes" in form:
        st["wishes"] = str(form.get("wishes") or "").strip()[:1000]
    for i, d in enumerate(st["days"]):
        b = str(form.get(f"budget_{i}") or d["budget"])
        d["budget"] = b if b in BUDGETS else d["budget"]
        if f"seen_{i}" in form:   # the day's card was on the page, so its checkboxes count
            d["guests"] = clean_names(list(form.getlist(f"guests_{i}")) + [str(form.get(f"more_{i}") or "")])
            d["locked"] = bool(form.get(f"lock_{i}")) and bool(d.get("recipe_id"))
    return st


# ---------------------------------------------------------------- what the sheet shows

@dataclass
class DayView:
    i: int
    day: date
    name: str
    kind: str               # workday | weekend | holiday
    holiday: str
    budget: str
    guests: list[str]
    locked: bool
    recipe: Recipe | None
    leftovers_from: date | None
    why: str
    notes: list[dict]
    servings: int
    planned: list[MealPlan]   # already in the planner for this slot
    reuses: bool = False
    minutes: int | None = None


def servings_for(st: dict) -> dict[str, int]:
    """Portions to cook each day: people at home + that day's guests, plus the portions of days that eat its
    leftovers. Leftover days cook nothing."""
    home = int(st.get("home") or 1)
    eat = {d["day"]: home + len(d["guests"]) for d in st["days"]}
    cook = {d["day"]: (0 if d.get("leftovers_from") else eat[d["day"]]) for d in st["days"]}
    for d in st["days"]:
        src = d.get("leftovers_from")
        if src and src in cook:
            cook[src] += eat[d["day"]]
    return cook


def views(db, st: dict, country: str) -> list[DayView]:
    by_id = {}
    ids = [d["recipe_id"] for d in st["days"] if d.get("recipe_id")]
    if ids:
        by_id = {r.id: r for r in db.scalars(select(Recipe).where(Recipe.id.in_(ids)))}
    start = date.fromisoformat(st["start"])
    planned = existing(db, start, st["meal"])
    first_use = {}
    for s in st.get("shared") or []:
        days_ = sorted(u.get("day") for u in s.get("uses") or [])
        for dd in days_[1:]:
            first_use[dd] = True
    serv = servings_for(st)
    out = []
    for i, d in enumerate(st["days"]):
        day = date.fromisoformat(d["day"])
        hol = holiday(day, country)
        r = by_id.get(d.get("recipe_id"))
        lf = date.fromisoformat(d["leftovers_from"]) if d.get("leftovers_from") else None
        mins = REHEAT_MINUTES if lf else (minutes(r) if r else None)
        out.append(DayView(i, day, WEEKDAYS[day.weekday()], "holiday" if hol else ("weekend" if day.weekday() >= 5
                           else "workday"), hol, d["budget"], d["guests"], bool(d.get("locked")), r, lf,
                           d.get("why", ""), d.get("notes") or [], serv.get(d["day"], 0), planned.get(day, []),
                           reuses=bool(first_use.get(d["day"]) or lf), minutes=mins))
    return out


def existing(db, start: date, meal: str) -> dict[date, list[MealPlan]]:
    out: dict[date, list[MealPlan]] = {}
    for e in db.scalars(select(MealPlan).where(MealPlan.day >= start, MealPlan.day < start + timedelta(DAYS),
                                               MealPlan.meal == meal)):
        out.setdefault(e.day, []).append(e)
    return out


def table(db, st: dict) -> list[dict]:
    """'At the table this week': each guest with a food profile, the days they come and what matters."""
    when: dict[str, list[str]] = {}
    for d in st["days"]:
        for n in d["guests"]:
            when.setdefault(n, []).append(WEEKDAYS[date.fromisoformat(d["day"]).weekday()][:3])
    out = []
    for g in gb.profiles(db, list(when)):
        t = g.traits
        pick = lambda *kinds: [x["label"] + (" (strong)" if x.get("strong") and x["kind"] == "dislike" else "")  # noqa
                               for x in t if x.get("kind") in kinds]
        out.append({"name": g.name, "days": when.get(g.name) or next(
            (v for k, v in when.items() if k.lower() == g.name.lower()), []),
            "avoid": [x["label"] + " " + ("allergy" if x["kind"] == "allergy" else "intolerance")
                      for x in t if x.get("kind") in ("allergy", "intolerance")],
            "dislikes": pick("dislike"), "likes": pick("like")})
    names_with_profile = {g["name"].lower() for g in out}
    for n in when:
        if n.lower() not in names_with_profile:
            out.append({"name": n, "days": when[n], "avoid": [], "dislikes": [], "likes": [], "empty": True})
    return out


def flow(st: dict) -> list[dict]:
    """'Where the shopping goes': each shared ingredient as a bar from the first to the last day it is used."""
    idx = {d["day"]: i for i, d in enumerate(st["days"])}
    out = []
    for s in st.get("shared") or []:
        uses = {idx[u["day"]]: u.get("amount", "") for u in s.get("uses") or [] if u.get("day") in idx}
        if len(uses) < 2:
            continue
        a, b = min(uses), max(uses)
        out.append({"what": s.get("what", ""), "buy": s.get("buy", ""), "cooked": bool(s.get("cooked")),
                    "start": a, "end": b, "cells": [uses.get(i) for i in range(a, b + 1)]})
    return out


# ---------------------------------------------------------------- planning

def minutes(r: Recipe) -> int | None:
    if r.kind == "meal":
        return meals.meal_minutes(r)[0]
    return r.total_minutes


@dataclass
class Fit:
    """How one recipe fits one day."""
    blocked: list[str] = field(default_factory=list)    # allergy / intolerance: never
    dislikes: list[str] = field(default_factory=list)
    likes: list[str] = field(default_factory=list)
    too_long: bool = False


def fits(db, recipes: list[Recipe], st: dict) -> dict[tuple[int, str], Fit]:
    """(recipe id, day) -> Fit for every recipe and every day being planned."""
    people = {}
    for d in st["days"]:
        people[d["day"]] = gb.profiles(db, d["guests"])
    out = {}
    lines = {r.id: meals.lines_for(r) for r in recipes}
    for r in recipes:
        mins = minutes(r)
        for d in st["days"]:
            f = Fit()
            limit = BUDGETS[d["budget"]][1]
            f.too_long = bool(limit and mins and mins > limit)
            for n in gb.summary(gb.check(r, people[d["day"]], lines[r.id])):
                txt = f"{n.guest} {n.text}"
                if n.kind in ("allergy", "intolerance"):
                    f.blocked.append(txt)
                elif n.kind == "dislike":
                    f.dislikes.append(txt)
                else:
                    f.likes.append(txt)
            out[(r.id, d["day"])] = f
    return out


SYSTEM = (
    "You plan the next days of home cooking for one household from their own cookbook. Pick one dish per day "
    "from the recipe list (by id). Rules, most important first:\n"
    "1. Never pick a recipe listed as blocked for that day (a guest's allergy or intolerance).\n"
    "2. Respect each day's time budget (total minutes). A day can instead eat leftovers of a dish cooked on an "
    "earlier day of this plan (set leftovers_from to that day and use the same recipe_id); reheating takes "
    f"{REHEAT_MINUTES} minutes, so leftovers suit busy days. Only plan leftovers for dishes that keep (stews, "
    "curries, soups, bakes), at most 2 days later.\n"
    f"3. Never serve the same recipe on more than {MAX_IN_A_ROW} days in a row (leftovers count), and avoid "
    "repeating what was eaten in the last days.\n"
    "4. Reduce food waste: prefer combinations where an ingredient bought for one day is used up on another "
    "(half a bunch of herbs, the rest of a cream, a big pack of mushrooms, a cooked dish as leftovers).\n"
    "5. Avoid a guest's dislikes; if a dish with a mild dislike is still the best pick, say how to handle it "
    "(e.g. on the side). Count a guest's likes in a dish's favour as the weighting says.\n"
    "6. Follow the cook's wishes when the rules above allow.\n"
    "Days marked fixed are already decided: keep them exactly, but use them for ingredient reuse. Days marked skip "
    "need no dish. For each planned day write 'why' as one short, friendly sentence in the cook's language and up "
    "to 3 notes for the people eating: kind 'love' for a guest's like, 'ok' for how a dislike or need is handled, "
    "'swap' when you changed a dish because of a guest. In 'shared' list the ingredients (or cooked dishes, "
    "cooked=true) that are used on two or more days, with what to buy and the amount used each day. "
    "In 'checks' give 2-4 very short confirmations of the rules you kept."
)

SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["summary", "days", "shared", "checks"],
    "properties": {
        "summary": {"type": "string", "description": "one sentence about the plan"},
        "days": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "required": ["date", "recipe_id", "leftovers_from", "why", "notes"],
            "properties": {
                "date": {"type": "string", "description": "YYYY-MM-DD"},
                "recipe_id": {"type": "integer"},
                "leftovers_from": {"type": "string", "description": "YYYY-MM-DD of the day it was cooked, or empty"},
                "why": {"type": "string"},
                "notes": {"type": "array", "items": {
                    "type": "object", "additionalProperties": False, "required": ["kind", "text"],
                    "properties": {"kind": {"type": "string", "enum": ["love", "ok", "swap"]},
                                   "text": {"type": "string"}}}},
            }}},
        "shared": {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["what", "buy", "cooked", "uses"],
            "properties": {
                "what": {"type": "string"}, "buy": {"type": "string", "description": "e.g. '500 g', '1 bunch'"},
                "cooked": {"type": "boolean", "description": "true for a cooked dish eaten again as leftovers"},
                "uses": {"type": "array", "items": {
                    "type": "object", "additionalProperties": False, "required": ["date", "amount"],
                    "properties": {"date": {"type": "string"}, "amount": {"type": "string"}}}},
            }}},
        "checks": {"type": "array", "items": {"type": "string"}},
    },
}


def candidates(db) -> list[Recipe]:
    return list(db.scalars(select(Recipe).order_by(Recipe.title)))


def recent(db, start: date) -> list[str]:
    """What was eaten or planned in the week before the plan starts."""
    since = start - timedelta(7)
    out = []
    for l in db.scalars(select(CookLog).where(CookLog.cooked_on >= since, CookLog.cooked_on < start)):
        out.append(f"{l.cooked_on.isoformat()}: {l.label}")
    for e in db.scalars(select(MealPlan).where(MealPlan.day >= since, MealPlan.day < start)):
        out.append(f"{e.day.isoformat()}: {e.label} (planned)")
    return sorted(set(out))


def prompt(db, st: dict, recipes: list[Recipe], fit: dict, country: str, only: set[int], avoid: dict) -> str:
    planned = existing(db, date.fromisoformat(st["start"]), st["meal"])
    out = ["Recipes (id. title | total minutes | serves | tags | ingredients):"]
    for r in recipes:
        mins = minutes(r)
        lines = [l for l in meals.lines_for(r) if not ing.is_header(l)][:18]
        out.append(f"{r.id}. {r.title} | {str(mins) + ' min' if mins else 'time unknown'} | "
                   f"{r.servings or '?'} | {r.tags or '-'} | " + "; ".join(lines))
    out.append(f"\nPlanning {st['meal']} for {len(st['days'])} days. People at home: {st['home']}.")
    out.append("Weighting of guests' likes: " + WEIGHTS[st["weight"]][1])
    for i, d in enumerate(st["days"]):
        day = date.fromisoformat(d["day"])
        hol = holiday(day, country)
        head = f"\n{d['day']} {WEEKDAYS[day.weekday()]}" + (f" (public holiday: {hol})" if hol else "")
        if planned.get(day):
            out.append(head + " — fixed, already in the planner: " + ", ".join(e.label for e in planned[day]))
            continue
        if d["budget"] == "skip":
            out.append(head + " — skip, no cooking")
            continue
        if i not in only and d.get("recipe_id"):
            r = next((x for x in recipes if x.id == d["recipe_id"]), None)
            if r:
                out.append(head + f" — fixed: recipe {r.id} {r.title}" +
                           (f" (leftovers from {d['leftovers_from']})" if d.get("leftovers_from") else ""))
                continue
        lim = BUDGETS[d["budget"]][1]
        out.append(head + f" — time budget: {'up to %d min' % lim if lim else 'any time'}"
                   + (f"; guests: {', '.join(d['guests'])}" if d["guests"] else "; no guests"))
        blocked = [f"{r.id} ({'; '.join(fit[(r.id, d['day'])].blocked)})" for r in recipes
                   if fit[(r.id, d["day"])].blocked]
        if blocked:
            out.append("  blocked: " + ", ".join(blocked))
        too_long = [str(r.id) for r in recipes if fit[(r.id, d["day"])].too_long]
        if too_long:
            out.append("  too long to cook that day (only as leftovers): " + ", ".join(too_long))
        for kind, label in (("dislikes", "dislikes"), ("likes", "likes")):
            hits = [f"{r.id} ({'; '.join(getattr(fit[(r.id, d['day'])], kind))})" for r in recipes
                    if getattr(fit[(r.id, d["day"])], kind)]
            if hits:
                out.append(f"  {label}: " + ", ".join(hits))
        for g in gb.profiles(db, d["guests"]):
            if g.notes:
                out.append(f"  about {g.name}: {g.notes[:300]}")
        if i in avoid:
            out.append(f"  The cook wants something other than recipe {avoid[i]} this time.")
    rec = recent(db, date.fromisoformat(st["start"]))
    if rec:
        out.append("\nEaten or planned in the last days: " + "; ".join(rec))
    if st.get("wishes"):
        out.append(f"\nThe cook's wishes: {st['wishes']}")
    out.append("\nReturn every non-skip day that is not 'fixed, already in the planner', including the fixed days "
               "unchanged.")
    return "\n".join(out)


def plan(db, st: dict, country: str, api_key: str, model: str, only: set[int] | None = None,
         avoid: dict | None = None) -> dict:
    """Ask the AI for dishes (for the days in `only`, default: every unlocked day), check them, store them."""
    recipes = candidates(db)
    if not recipes:
        raise ai.AIError("Your cookbook has no recipes yet to plan with.")
    if only is None:
        only = {i for i, d in enumerate(st["days"]) if not d.get("locked")}
    avoid = avoid or {}
    # a day that eats the leftovers of a day being re-planned has to be re-planned too
    changed = {st["days"][i]["day"] for i in only}
    only |= {j for j, d in enumerate(st["days"]) if d.get("leftovers_from") in changed}
    for i in only:   # days to (re)plan start empty
        st["days"][i]["locked"] = False
        st["days"][i].update(recipe_id=None, leftovers_from="", why="", notes=[])
    fit = fits(db, recipes, st)
    start = date.fromisoformat(st["start"])
    st["_recent_ids"] = list(db.scalars(select(MealPlan.recipe_id).where(
        MealPlan.day >= start - timedelta(2), MealPlan.day < start, MealPlan.recipe_id.is_not(None))))
    data = ai._request(api_key, model, SYSTEM,
                       [{"type": "text", "text": prompt(db, st, recipes, fit, country, only, avoid)}], SCHEMA,
                       max_tokens=8000)
    answer = {str(x.get("date")): x for x in data.get("days") or []}
    for i in sorted(only):
        d = st["days"][i]
        x = answer.get(d["day"])
        if x:
            d["recipe_id"] = x.get("recipe_id")
            d["leftovers_from"] = str(x.get("leftovers_from") or "")
            d["why"] = str(x.get("why") or "")[:300]
            d["notes"] = [{"kind": n.get("kind") if n.get("kind") in ("love", "ok", "swap") else "ok",
                           "text": str(n.get("text") or "")[:200]} for n in (x.get("notes") or [])[:3] if n.get("text")]
    st["shared"] = data.get("shared") or []
    for s in st["shared"]:
        s["uses"] = [{"day": str(u.get("date") or u.get("day") or ""), "amount": str(u.get("amount") or "")}
                     for u in s.get("uses") or []]
    st["checks"] = [str(c)[:160] for c in (data.get("checks") or [])[:4]]
    st["summary"] = str(data.get("summary") or "")[:300]
    fixes = enforce(db, st, recipes, fit, only, avoid)
    if fixes:
        st["checks"] = st["checks"][:3] + [f"Changed {fixes} pick{'s' if fixes > 1 else ''} that broke a rule"]
    st.pop("_recent_ids", None)
    st["planned"] = True
    return st


def enforce(db, st: dict, recipes: list[Recipe], fit: dict, only: set[int], avoid: dict) -> int:
    """Check every rule again on the days just planned; replace what breaks one. Returns how many were changed."""
    by_id = {r.id: r for r in recipes}
    planned = existing(db, date.fromisoformat(st["start"]), st["meal"])
    days = st["days"]
    fixes = 0
    for i in sorted(only):
        d = days[i]
        day = date.fromisoformat(d["day"])
        if d["budget"] == "skip" or planned.get(day):
            d.update(recipe_id=None, leftovers_from="", why="", notes=[])
            continue
        if not ok(st, i, by_id, fit, avoid):
            fixes += bool(d.get("recipe_id"))
            d.update(recipe_id=None, leftovers_from="", notes=[])
            pick = fallback(st, i, recipes, fit, avoid)
            if pick:
                d["recipe_id"] = pick.id
                d["why"] = "Picked to fit the day's time and the people eating."
                d["notes"] = [{"kind": "love", "text": t} for t in fit[(pick.id, d["day"])].likes[:2]]
            else:
                d["why"] = "Nothing in your cookbook fits this day. Try more time or fewer limits."
    # shared ingredients only on days that kept their dish
    kept = {d["day"] for d in days if d.get("recipe_id")}
    for s in st.get("shared") or []:
        s["uses"] = [u for u in s["uses"] if u["day"] in kept]
    st["shared"] = [s for s in st.get("shared") or [] if len(s["uses"]) >= 2]
    return fixes


def run_length(days: list[dict], i: int) -> int:
    rid = days[i].get("recipe_id")
    n, j = 1, i - 1
    while j >= 0 and days[j].get("recipe_id") == rid:
        n, j = n + 1, j - 1
    j = i + 1
    while j < len(days) and days[j].get("recipe_id") == rid:
        n, j = n + 1, j + 1
    return n


def ok(st: dict, i: int, by_id: dict, fit: dict, avoid: dict) -> bool:
    d = st["days"][i]
    r = by_id.get(d.get("recipe_id"))
    if not r or avoid.get(i) == r.id:
        return False
    f = fit[(r.id, d["day"])]
    if f.blocked:
        return False
    src = d.get("leftovers_from")
    if src:
        prev = next((x for x in st["days"] if x["day"] == src), None)
        if not prev or prev["day"] >= d["day"] or prev.get("recipe_id") != r.id or prev.get("leftovers_from"):
            return False
        if (date.fromisoformat(d["day"]) - date.fromisoformat(src)).days > 3:
            return False
    elif f.too_long:
        return False
    return run_length(st["days"], i) <= MAX_IN_A_ROW


def fallback(st: dict, i: int, recipes: list[Recipe], fit: dict, avoid: dict) -> Recipe | None:
    """The best recipe for a day by simple rules: allowed, fits the time, not used nearby, liked, not disliked."""
    d = st["days"][i]
    used = {x.get("recipe_id") for j, x in enumerate(st["days"]) if j != i and abs(j - i) <= 2}
    used |= set(st.get("_recent_ids") or []) if i < 2 else set()
    best, score = None, None
    for r in recipes:
        f = fit[(r.id, d["day"])]
        if f.blocked or f.too_long or r.id in used or avoid.get(i) == r.id:
            continue
        s = len(f.likes) * 2 - len(f.dislikes) * 3 + (1 if minutes(r) else 0)
        if score is None or s > score:
            best, score = r, s
    return best


# ---------------------------------------------------------------- into the planner

def apply(db, st: dict, country: str) -> list[MealPlan]:
    """Write the plan into the meal planner (days already filled in that slot are left alone)."""
    planned = existing(db, date.fromisoformat(st["start"]), st["meal"])
    serv = servings_for(st)
    out = []
    for d in st["days"]:
        day = date.fromisoformat(d["day"])
        if not d.get("recipe_id") or planned.get(day) or d["budget"] == "skip":
            continue
        note, left = "", bool(d.get("leftovers_from"))
        if left:
            note = "Leftovers from " + WEEKDAYS[date.fromisoformat(d["leftovers_from"]).weekday()]
        eat = int(st.get("home") or 1) + len(d["guests"])
        e = MealPlan(day=day, meal=st["meal"], recipe_id=d["recipe_id"], note=note, leftovers=left,
                     servings=eat if left else (serv.get(d["day"]) or None), guests=gb.join_names(d["guests"]))
        db.add(e)
        out.append(e)
    return out
