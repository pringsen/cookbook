from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from sqlalchemy import select

from .. import ingredients as ing
from ..actions import add_to_shopping
from ..db import ShoppingItem
from ..web import current_user, db_session, go, read_form, render

router = APIRouter()


@router.get("/shopping", response_class=HTMLResponse)
def shopping(request: Request):
    with db_session() as db:
        user = current_user(request, db)
        items = db.scalars(select(ShoppingItem).order_by(ShoppingItem.checked, ShoppingItem.position)).all()
        return render(request, "shopping.html", {"items": items}, user=user)


@router.post("/shopping/add")
async def shopping_add(request: Request):
    form = await read_form(request)
    with db_session() as db:
        current_user(request, db)
        for line in ing.lines(str(form.get("text", ""))):
            add_to_shopping(db, line)
        db.commit()
    return go("/shopping")


@router.post("/shopping/{iid}/toggle")
async def shopping_toggle(request: Request, iid: int):
    await read_form(request)
    with db_session() as db:
        current_user(request, db)
        it = db.get(ShoppingItem, iid)
        if it:
            it.checked = not it.checked
            db.commit()
        if request.headers.get("x-requested-with") == "fetch":
            return JSONResponse({"checked": bool(it and it.checked)})
    return go("/shopping")


@router.post("/shopping/{iid}/delete")
async def shopping_delete(request: Request, iid: int):
    await read_form(request)
    with db_session() as db:
        current_user(request, db)
        it = db.get(ShoppingItem, iid)
        if it:
            db.delete(it)
            db.commit()
    return go("/shopping")


@router.post("/shopping/clear")
async def shopping_clear(request: Request):
    form = await read_form(request)
    with db_session() as db:
        current_user(request, db)
        stmt = select(ShoppingItem)
        if form.get("what") != "all":
            stmt = stmt.where(ShoppingItem.checked.is_(True))
        for it in db.scalars(stmt):
            db.delete(it)
        db.commit()
    return go("/shopping")


@router.get("/shopping.txt")
def shopping_text(request: Request):
    with db_session() as db:
        current_user(request, db)
        items = db.scalars(select(ShoppingItem).where(ShoppingItem.checked.is_(False))
                           .order_by(ShoppingItem.position)).all()
        text = "\n".join(f"- {' '.join(x for x in [ing.display_amount(i.quantity, i.unit), i.name] if x)}" for i in items)
        return Response(text + "\n", media_type="text/plain; charset=utf-8")
