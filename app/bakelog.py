"""Bake log for bread recipes (v1.18).

A bake is an entry of the cooking calendar (CookLog) with two extra fields: `bake`, a JSON object with the values
below, and `photo`, a picture of the crumb. So every bake also counts as "cooked" and shows in the calendar.

The recipe page lists the bakes as a ledger, newest first, and marks each value that differs from the bake before,
so you can see what you changed. The form to log a bake is filled in from the recipe (hydration, levain) and from
the last bake (everything else). When a bake you rated higher than the others used a different hydration than the
recipe, a tip offers to set the recipe to it (which keeps the old version in History, like any edit).
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field

# key, label, unit, numeric. Numbers are kept as floats; the rest as short free text ("4 h 45", "+60 %").
FIELDS = [
    ("hydration", "Hydration", "%", True),
    ("levain", "Levain", "%", True),
    ("room", "Room", "°C", True),
    ("dough", "Dough", "°C", True),
    ("bulk", "Bulk", "", False),
    ("rise", "Rise in bulk", "", False),
    ("proof", "Proof", "", False),
    ("oven", "Bake", "", False),
]
KEYS = [k for k, *_ in FIELDS]
NUMERIC = {k for k, _, _, n in FIELDS if n}
UNIT = {k: u for k, _, u, _ in FIELDS}
FROM_RECIPE = ("hydration", "levain")   # prefilled from the recipe, the rest from the last bake
OPTIONAL_COLUMNS = ("levain", "oven")   # shown in the ledger only when they ever changed


def num(v) -> float | None:
    try:
        s = str(v if v is not None else "").replace(",", ".").replace("%", "").replace("°C", "").replace("°", "")
        s = s.strip()
        return round(float(s), 1) if s else None
    except ValueError:
        return None


def fmt(key: str, v) -> str:
    """A value as shown: 74 → "74 %", 25.5 → "25.5 °C", text as typed."""
    if v is None or v == "":
        return ""
    if key in NUMERIC:
        n = float(v)
        s = str(int(n)) if n == int(n) else f"{n:g}"
        return f"{s} {UNIT[key]}"
    return str(v)


def load(text: str | None) -> dict:
    try:
        d = json.loads(text) if text else {}
    except (json.JSONDecodeError, TypeError):
        d = {}
    return d if isinstance(d, dict) else {}


def from_form(form) -> dict:
    out = {}
    for k in KEYS:
        raw = str(form.get(k, "") or "").strip()
        if k in NUMERIC:
            v = num(raw)
            if v is not None:
                out[k] = v
        elif raw:
            out[k] = raw[:60]
    return out


def has_data(log) -> bool:
    return bool(log.photo) or any(load(log.bake).get(k) not in (None, "") for k in KEYS)


@dataclass
class Entry:
    log: object
    values: dict
    changed: set = field(default_factory=set)
    best: bool = False

    def show(self, key: str) -> str:
        return fmt(key, self.values.get(key))


def entries(logs) -> list[Entry]:
    """The recipe's bakes, newest first, each with the keys that changed from the bake before it (only between
    bakes that both recorded that value)."""
    ordered = sorted(logs, key=lambda l: (l.cooked_on, l.id))
    out, prev = [], None
    for l in ordered:
        e = Entry(l, load(l.bake))
        if prev is not None:
            for k in KEYS:
                a, b = prev.values.get(k), e.values.get(k)
                if a not in (None, "") and b not in (None, "") and str(a).lower() != str(b).lower():
                    e.changed.add(k)
        if has_data(l):
            prev = e
        out.append(e)
    rated = [e for e in out if e.log.rating]
    if len(rated) >= 2:
        top = max(e.log.rating for e in rated)
        if any(e.log.rating < top for e in rated):
            max(((e.log.cooked_on, e.log.id), e) for e in rated if e.log.rating == top)[1].best = True
    return list(reversed(out))


def columns(es: list[Entry]) -> tuple[list[str], dict]:
    """Optional columns that ever changed (to show), and the values that never did (for the note below)."""
    show, same = [], {}
    for k in OPTIONAL_COLUMNS:
        vals = {str(e.values.get(k)) for e in es if e.values.get(k) not in (None, "")}
        if len(vals) > 1:
            show.append(k)
        elif len(vals) == 1:
            same[k] = fmt(k, next(e.values[k] for e in es if e.values.get(k) not in (None, "")))
    return show, same


def recipe_values(res) -> dict:
    return {"hydration": num(round(res.hydration, 1)), "levain": num(round(res.levain_pct, 1))}


def prefill(es: list[Entry], res) -> dict:
    last = next((e for e in es if any(e.values.get(k) not in (None, "") for k in KEYS)), None)
    vals = {k: v for k, v in (last.values if last else {}).items() if k in KEYS and k not in FROM_RECIPE}
    vals.update({k: v for k, v in recipe_values(res).items() if v is not None})
    return {k: fmt(k, v).replace(f" {UNIT[k]}", "") if k in NUMERIC else v for k, v in vals.items()}


@dataclass
class Tip:
    best: Entry
    recipe_hydration: float
    worse: list[Entry]

    @property
    def target(self) -> float:
        return self.best.values["hydration"]


def tip(es: list[Entry], res) -> Tip | None:
    """Offer the best bake's hydration when it differs from the recipe's. "Best" = the highest rating among bakes
    that recorded a hydration (the latest of equals), and only when some bake was rated lower. "Keep" marks that
    bake (tip_kept), which hides the tip until another bake becomes the best."""
    rated = [e for e in es if e.log.rating and e.values.get("hydration") is not None]
    if len(rated) < 2:
        return None
    top = max(e.log.rating for e in rated)
    if all(e.log.rating == top for e in rated):
        return None
    best = max(((e.log.cooked_on, e.log.id), e) for e in rated if e.log.rating == top)[1]
    current = round(res.hydration, 1)
    if abs(best.values["hydration"] - current) < 0.05:
        return None
    if best.values.get("tip_kept"):
        return None
    worse = [e for e in rated if e.log.rating < top and e.values["hydration"] != best.values["hydration"]]
    worse.sort(key=lambda e: (abs(e.values["hydration"] - best.values["hydration"]), -e.log.rating))
    return Tip(best, current, worse[:2])


def set_hydration(spec: dict, target: float, current: float) -> bool:
    """Change the recipe's water so that the dough's hydration becomes `target` %. The difference goes onto the
    first liquid row called water (else the first liquid). False when the recipe has no liquid to change."""
    liquids = [o for o in spec.get("others") or [] if o.get("liquid")]
    if not liquids:
        return False
    row = next((o for o in liquids if "water" in str(o.get("name", "")).lower()
                or "wasser" in str(o.get("name", "")).lower()), liquids[0])
    new = round(float(row.get("pct") or 0) + (target - current), 2)
    if new < 0:
        return False
    row["pct"] = int(new) if new == int(new) else new
    return True
