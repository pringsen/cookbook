from datetime import date, timedelta

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse

from .. import ai, autoplan, guests
from ..db import set_setting, user_key
from ..web import MEALS, ai_settings, current_user, db_session, flash, go, read_form, render, to_int, week_start

router = APIRouter()


def ai_plan_page(request: Request, db, user, st: dict):
    country = autoplan.country_of(db, user.id)
    days = autoplan.views(db, st, country)
    return render(request, "planner_ai.html", {
        "st": st, "days": days, "budgets": autoplan.BUDGETS, "weights": autoplan.WEIGHTS,
        "countries": autoplan.COUNTRIES, "country": country, "people": guests.known_names(db),
        "table": autoplan.table(db, st), "flow": autoplan.flow(st), "meals": MEALS,
        "can_apply": any(d.recipe and not d.planned and d.budget != "skip" for d in days),
        "min_start": date.today().isoformat()}, user=user)


@router.get("/planner/ai", response_class=HTMLResponse)
def planner_ai(request: Request):
    with db_session() as db:
        user = current_user(request, db)
        return ai_plan_page(request, db, user, autoplan.load(db, user.id, date.today()))


@router.post("/planner/ai")
async def planner_ai_post(request: Request):
    form = await read_form(request)
    do = str(form.get("do") or "save")
    with db_session() as db:
        user = current_user(request, db)
        today = date.today()
        country = str(form.get("country", ""))
        if "country" in form and country in autoplan.COUNTRIES:
            set_setting(db, user_key(autoplan.COUNTRY_KEY, user.id), country)
        country = autoplan.country_of(db, user.id)
        if do == "reset":
            st = autoplan.new_state(today + timedelta(days=1), country,
                                    autoplan.load(db, user.id, today).get("home") or 2)
            autoplan.save(db, user.id, st)
            db.commit()
            return go("/planner/ai")
        st = autoplan.read_form(form, autoplan.load(db, user.id, today), country, today)
        if do == "apply":
            added = autoplan.apply(db, st, country)
            autoplan.save(db, user.id, autoplan.new_state(today + timedelta(days=1), country, st["home"], st["meal"]))
            db.commit()
            flash(request, f"Added {len(added)} meal{'s' if len(added) != 1 else ''} to the planner"
                           + (f", {added[0].day.strftime('%a %d %b')} to {added[-1].day.strftime('%a %d %b')}."
                              if added else "."))
            first = date.fromisoformat(st["start"])
            return go(f"/planner?week={week_start(first).isoformat()}")
        if do == "plan" or do.startswith("swap:"):
            key, model = ai_settings(db)
            only, avoid = None, {}
            if do.startswith("swap:"):
                i = to_int(do[5:], -1)
                if 0 <= i < autoplan.DAYS:
                    only = {i}
                    if st["days"][i].get("recipe_id"):
                        avoid[i] = st["days"][i]["recipe_id"]
                    st["days"][i]["locked"] = False
            try:
                st = await run_in_threadpool(autoplan.plan, db, st, country, key, model, only, avoid)
            except ai.AIError as e:
                flash(request, str(e), "error")
        autoplan.save(db, user.id, st)
        db.commit()
    return go("/planner/ai")
