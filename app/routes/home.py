from datetime import date, timedelta

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import func, select

from .. import google
from ..db import Cookbook, CookLog, MealPlan, Recipe, ShoppingItem
from ..web import MEALS, current_user, db_session, render, week_start

router = APIRouter()


@router.get("/", response_class=HTMLResponse)
def home(request: Request):
    with db_session() as db:
        user = current_user(request, db)
        today = date.today()
        ws = week_start(today)
        plan = db.scalars(select(MealPlan).where(MealPlan.day >= today, MealPlan.day < today + timedelta(days=7))
                          .order_by(MealPlan.day)).all()
        recent = db.scalars(select(Recipe).order_by(Recipe.created_at.desc()).limit(8)).all()
        cooked = db.scalars(select(CookLog).order_by(CookLog.cooked_on.desc(), CookLog.id.desc()).limit(6)).all()
        counts = {
            "recipes": db.scalar(select(func.count(Recipe.id))),
            "cookbooks": db.scalar(select(func.count(Cookbook.id))),
            "shopping": db.scalar(select(func.count(ShoppingItem.id)).where(ShoppingItem.checked.is_(False))),
        }
        plan_sorted = sorted(plan, key=lambda p: (p.day, MEALS.index(p.meal) if p.meal in MEALS else 9))
        return render(request, "home.html", {"admin_name": google.admin_name(db), "plan": plan_sorted, "recent": recent, "cooked": cooked,
                                             "counts": counts, "week": ws}, user=user)
