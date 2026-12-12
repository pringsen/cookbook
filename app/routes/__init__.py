"""The web pages, one router per area. app.main includes them in this order (it matters for routes
like /recipes/new vs /recipes/{rid})."""
from . import (
    auth,
    backup,
    bakelog,
    calendar,
    cookbooks,
    display,
    guest_book,
    home,
    imports,
    kitchen_review,
    pantry,
    planner,
    planner_ai,
    recipe_history,
    recipes,
    serve_with,
    settings,
    sharing,
    shopping,
)

ROUTERS = [auth.router, home.router, recipes.router, pantry.router, sharing.router, serve_with.router, kitchen_review.router, recipe_history.router, bakelog.router, imports.router, cookbooks.router, calendar.router, guest_book.router, planner.router, planner_ai.router, shopping.router, settings.router, backup.router, display.router]
