from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import select

from ..db import Cookbook, Recipe
from ..web import cookbook_or_404, current_user, db_session, flash, go, read_form, render, to_int

router = APIRouter()


@router.get("/cookbooks", response_class=HTMLResponse)
def cookbook_list(request: Request):
    with db_session() as db:
        user = current_user(request, db)
        books = db.scalars(select(Cookbook).order_by(Cookbook.name)).all()
        return render(request, "cookbooks.html", {"books": books}, user=user)


@router.post("/cookbooks/new")
async def cookbook_create(request: Request):
    form = await read_form(request)
    with db_session() as db:
        current_user(request, db)
        name = str(form.get("name", "")).strip()
        if not name:
            flash(request, "Give the cookbook a name.", "error")
            return go("/cookbooks")
        b = Cookbook(name=name[:200], description=str(form.get("description", "")).strip(),
                     color=str(form.get("color") or "#c2410c")[:20])
        db.add(b)
        db.commit()
        return go(f"/cookbooks/{b.id}")


@router.get("/cookbooks/{bid}", response_class=HTMLResponse)
def cookbook_view(request: Request, bid: int):
    with db_session() as db:
        user = current_user(request, db)
        b = cookbook_or_404(db, bid)
        in_book = {r.id for r in b.recipes}
        others = [r for r in db.scalars(select(Recipe).order_by(Recipe.title)).all() if r.id not in in_book]
        return render(request, "cookbook.html", {"b": b, "others": others}, user=user)


@router.post("/cookbooks/{bid}/edit")
async def cookbook_update(request: Request, bid: int):
    form = await read_form(request)
    with db_session() as db:
        current_user(request, db)
        b = cookbook_or_404(db, bid)
        b.name = str(form.get("name", b.name)).strip()[:200] or b.name
        b.description = str(form.get("description", "")).strip()
        b.color = str(form.get("color") or b.color)[:20]
        db.commit()
    flash(request, "Cookbook updated.")
    return go(f"/cookbooks/{bid}")


@router.post("/cookbooks/{bid}/add")
async def cookbook_add(request: Request, bid: int):
    form = await read_form(request)
    with db_session() as db:
        current_user(request, db)
        b = cookbook_or_404(db, bid)
        ids = [to_int(x) for x in form.getlist("recipe")]
        for r in db.scalars(select(Recipe).where(Recipe.id.in_([i for i in ids if i]))):
            if r not in b.recipes:
                b.recipes.append(r)
        db.commit()
    return go(f"/cookbooks/{bid}")


@router.post("/cookbooks/{bid}/remove/{rid}")
async def cookbook_remove(request: Request, bid: int, rid: int):
    await read_form(request)
    with db_session() as db:
        current_user(request, db)
        b = cookbook_or_404(db, bid)
        b.recipes = [r for r in b.recipes if r.id != rid]
        db.commit()
    return go(f"/cookbooks/{bid}")


@router.post("/cookbooks/{bid}/delete")
async def cookbook_delete(request: Request, bid: int):
    await read_form(request)
    with db_session() as db:
        current_user(request, db)
        b = db.get(Cookbook, bid)
        if b:
            db.delete(b)
            db.commit()
    flash(request, "Cookbook deleted. Its recipes are still in your collection.")
    return go("/cookbooks")
