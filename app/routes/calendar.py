import calendar as cal
from datetime import date, datetime, timedelta
from urllib.parse import quote

from fastapi import APIRouter, Query, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import select

from .. import guests
from ..db import CookLog, Recipe
from ..web import current_user, db_session, render

router = APIRouter()


@router.get("/calendar", response_class=HTMLResponse)
def calendar_view(request: Request, month: str = "", guest: list[str] = Query(default=[]), view: str = "",
                  year: int | None = None):
    """Cooking calendar. `guest` may repeat (?guest=Anna&guest=Tom): days where all of them were served are
    filled dark, days where only some of them were are filled lighter."""
    with db_session() as db:
        user = current_user(request, db)
        people = guests.known_names(db)
        canon = {p.lower(): p for p in people}
        sel = [canon.get(n.lower(), n) for n in guests.selection(guest)]
        recipes = db.scalars(select(Recipe).order_by(Recipe.title)).all()
        ctx = {"people": people, "sel": sel, "recipes": recipes, "chips": _guest_chips(people, sel),
               "gq": _guest_query(sel), "short": guests.initials(sel), "all_label": guests.all_label(sel),
               "sel_text": guests.names_text(sel) if sel else "", "sel_or": guests.names_text(sel, "or") if sel else "", "guest": sel[0] if len(sel) == 1 else ""}
        if view == "year":
            all_logs = db.scalars(select(CookLog).order_by(CookLog.cooked_on, CookLog.id)).all()
            y = year or date.today().year
            ctx.update({"view": "year", "yv": guests.year_view(all_logs, sel, y), "first": date(y, 1, 1),
                        "profile": guests.get(db, sel[0]) if len(sel) == 1 else None})
            return render(request, "calendar.html", ctx, user=user)
        try:
            first = datetime.strptime(month, "%Y-%m").date() if month else date.today().replace(day=1)
        except ValueError:
            first = date.today().replace(day=1)
        days_in = cal.monthrange(first.year, first.month)[1]
        last = first.replace(day=days_in)
        month_logs = db.scalars(select(CookLog).where(CookLog.cooked_on >= first, CookLog.cooked_on <= last)
                                .order_by(CookLog.cooked_on, CookLog.id)).all()
        by_day: dict[date, list] = {}
        for l in month_logs:
            by_day.setdefault(l.cooked_on, []).append(l)
        states = guests.day_states(month_logs, sel) if sel else {}
        logs = [l for l in month_logs if not sel or guests.served_any(l.guests, sel)]
        weeks = cal.Calendar(firstweekday=0).monthdatescalendar(first.year, first.month)
        prev_m = (first - timedelta(days=1)).replace(day=1)
        next_m = last + timedelta(days=1)
        ctx.update({"view": "month", "first": first, "weeks": weeks, "by_day": by_day, "logs": logs, "states": states,
                    "n_all": sum(1 for x in states.values() if x.state == "all"),
                    "n_some": sum(1 for x in states.values() if x.state == "some"),
                    "prev_m": prev_m, "next_m": next_m})
        return render(request, "calendar.html", ctx, user=user)


def _guest_query(sel: list[str]) -> str:
    """'&guest=Anna&guest=Tom' for links that keep the selection."""
    return "".join("&guest=" + quote(n) for n in sel)


def _guest_chips(people: list[str], sel: list[str]) -> list[dict]:
    """One chip per person; its link toggles that person in or out of the selection."""
    low = {n.lower() for n in sel}
    out = []
    for p in people:
        on = p.lower() in low
        nxt = [n for n in sel if n.lower() != p.lower()] if on else sel + [p]
        out.append({"name": p, "on": on, "q": _guest_query(nxt)})
    return out
