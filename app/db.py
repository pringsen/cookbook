import json
from datetime import date, datetime
from pathlib import Path

from sqlalchemy import (
    Boolean, Column, Date, DateTime, Float, ForeignKey, Integer, String, Table, Text,
    create_engine, event, func, select, true,
)
from sqlalchemy.orm import (
    DeclarativeBase, Mapped, Session, mapped_column, relationship, sessionmaker, with_loader_criteria,
)

from . import config

connect_args = {"check_same_thread": False} if config.DATABASE_URL.startswith("sqlite") else {}
engine = create_engine(config.DATABASE_URL, pool_pre_ping=True, connect_args=connect_args)
if config.DATABASE_URL.startswith("sqlite"):
    @event.listens_for(engine, "connect")
    def _sqlite_fk(dbapi_conn, _):
        dbapi_conn.execute("PRAGMA foreign_keys=ON")

SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


def split_guest_names(text: str | None) -> list[str]:
    """"anna,  Tom, anna" -> ["anna", "Tom"]: trimmed, inner spaces collapsed, first spelling of each name kept."""
    seen, out = set(), []
    for p in (text or "").split(","):
        p = " ".join(p.split())[:120]
        if p and p.lower() not in seen:
            seen.add(p.lower())
            out.append(p)
    return out


class GuestNames:
    """CookLog.guests / MealPlan.guests: who was (or will be) at the table, as "Anna, Tom". Assigning a string
    replaces the people. They are stored one per row in served_guests (see ServedGuest); the old text column is
    still written as guests_text so an older image (rolled back) shows the same people. Not a SQL column: comparing
    it in a query raises, use .served.any(...) there."""

    def __get__(self, obj, owner=None):
        if obj is None:
            return self
        return ", ".join(s.name for s in obj.served)

    def __set__(self, obj, value) -> None:
        names = split_guest_names(value if isinstance(value, str) else ", ".join(value or []))
        obj.served = [ServedGuest(position=i, name=n, name_key=n.lower()) for i, n in enumerate(names)]
        obj.guests_text = ", ".join(names)[:500]

    def _not_sql(self, *_):
        raise TypeError("guests is not a column: filter with .served.any(ServedGuest.name_key == name.lower())")

    __eq__ = __ne__ = __lt__ = __gt__ = _not_sql
    __hash__ = object.__hash__


class Base(DeclarativeBase):
    pass


recipe_cookbook = Table(
    "recipe_cookbook",
    Base.metadata,
    Column("recipe_id", ForeignKey("recipes.id", ondelete="CASCADE"), primary_key=True),
    Column("cookbook_id", ForeignKey("cookbooks.id", ondelete="CASCADE"), primary_key=True),
)


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    display_name: Mapped[str] = mapped_column(String(120), default="")
    password_hash: Mapped[str] = mapped_column(String(255))
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    # Sign in with Google (app/google.py). password_hash is "" for people who only use Google.
    google_sub: Mapped[str | None] = mapped_column(String(255), nullable=True)
    google_email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    google_scopes: Mapped[str | None] = mapped_column(Text, nullable=True)
    google_refresh_token: Mapped[str | None] = mapped_column(Text, nullable=True)  # only for future scopes
    # "active", or for Google sign-ups that wait for an admin: "pending" / "declined" (app/google.py).
    status: Mapped[str] = mapped_column(String(20), default="active", server_default="active")
    # May use AI features with the household's Anthropic key. Off for Google sign-ups unless the admin allows it.
    ai_allowed: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())

    @property
    def name(self) -> str:
        return self.display_name or self.username


class Setting(Base):
    __tablename__ = "settings"
    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    value: Mapped[str] = mapped_column(Text, default="")


class Recipe(Base):
    __tablename__ = "recipes"
    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(300), index=True)
    description: Mapped[str] = mapped_column(Text, default="")
    servings: Mapped[int | None] = mapped_column(Integer, nullable=True)
    prep_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cook_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # One ingredient per line; a line ending in ":" is a section header.
    ingredients: Mapped[str] = mapped_column(Text, default="")
    # Steps separated by line breaks.
    instructions: Mapped[str] = mapped_column(Text, default="")
    notes: Mapped[str] = mapped_column(Text, default="")
    tags: Mapped[str] = mapped_column(String(500), default="")  # comma separated
    source_url: Mapped[str] = mapped_column(String(1000), default="")
    image: Mapped[str] = mapped_column(String(300), default="")  # file name in uploads
    # Photo editor (v1.16): the photo as it was pasted or chosen, and the crop/rotate applied to it (JSON, see
    # photos.py). `image` is always the finished picture; these only let the edit be changed later. '' = no edit.
    image_original: Mapped[str] = mapped_column(String(300), default="", server_default="")
    image_edit: Mapped[str] = mapped_column(Text, default="", server_default="")
    rating: Mapped[int | None] = mapped_column(Integer, nullable=True)
    favorite: Mapped[bool] = mapped_column(Boolean, default=False)
    kind: Mapped[str] = mapped_column(String(20), default="standard", server_default="standard")  # standard | bread | meal
    bread: Mapped[str] = mapped_column(Text, default="", server_default="")  # JSON spec, see bread.py
    # Meals only: usual serving time "HH:MM", the start of the game plan.
    serve_at: Mapped[str] = mapped_column(String(5), default="", server_default="")
    # A variation (saved twist or improved copy) points back to the recipe it came from.
    variation_of_id: Mapped[int | None] = mapped_column(
        ForeignKey("recipes.id", ondelete="SET NULL"), nullable=True, index=True)
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    # Whose cookbook this belongs to. Every user has their own; see "Per-user data" at the end of this file.
    owner_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=True, index=True)
    # Share link /s/<share_token>; None = not shared. Who can open it (accounts only or anyone) is in .share.
    share_token: Mapped[str | None] = mapped_column(String(40), nullable=True, unique=True)
    # A copy saved from someone's share link: whose it was (name, kept if they leave) and the original's id.
    shared_by: Mapped[str] = mapped_column(String(120), default="", server_default="")
    shared_from_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())

    cookbooks: Mapped[list["Cookbook"]] = relationship(secondary=recipe_cookbook, back_populates="recipes")
    logs: Mapped[list["CookLog"]] = relationship(back_populates="recipe", order_by="CookLog.cooked_on.desc()")
    # A meal (kind == "meal") is made of parts, each a normal recipe with a role (main, side, ...).
    parts: Mapped[list["MealPart"]] = relationship(
        foreign_keys="MealPart.meal_id", back_populates="meal", order_by="MealPart.position",
        cascade="all, delete-orphan")
    pairings: Mapped[list["Pairing"]] = relationship(
        foreign_keys="Pairing.recipe_id", back_populates="recipe", order_by="Pairing.id",
        cascade="all, delete-orphan")

    variation_of: Mapped["Recipe | None"] = relationship(
        remote_side="Recipe.id", foreign_keys=[variation_of_id], back_populates="variations")
    variations: Mapped[list["Recipe"]] = relationship(
        foreign_keys=[variation_of_id], back_populates="variation_of", order_by="Recipe.title")
    share: Mapped["RecipeShare | None"] = relationship(cascade="all, delete-orphan", uselist=False)

    @property
    def tag_list(self) -> list[str]:
        return [t.strip() for t in self.tags.split(",") if t.strip()]

    @property
    def total_minutes(self) -> int | None:
        if self.prep_minutes is None and self.cook_minutes is None:
            return None
        return (self.prep_minutes or 0) + (self.cook_minutes or 0)

    @property
    def steps(self) -> list[str]:
        return [s.strip() for s in self.instructions.splitlines() if s.strip()]


class RecipeShare(Base):
    """How a recipe's share link (Recipe.share_token) works, v1.19. No row = the v1.11 behaviour: people with an
    account here can open it. public = anyone with the link, no sign-in. The row goes when sharing stops."""
    __tablename__ = "recipe_shares"
    recipe_id: Mapped[int] = mapped_column(ForeignKey("recipes.id", ondelete="CASCADE"), primary_key=True)
    public: Mapped[bool] = mapped_column(Boolean, default=False)
    show_photo: Mapped[bool] = mapped_column(Boolean, default=True)
    show_notes: Mapped[bool] = mapped_column(Boolean, default=False)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    views: Mapped[int] = mapped_column(Integer, default=0)
    last_view_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)

    @property
    def expired(self) -> bool:
        return self.expires_at is not None and self.expires_at <= datetime.now()


ROLES = ["Main", "Side", "Starter", "Sauce", "Salad", "Bread", "Dessert", "Drink"]


class MealPart(Base):
    """One dish of a meal: a link to a normal recipe plus its role and optional servings override."""
    __tablename__ = "meal_parts"
    id: Mapped[int] = mapped_column(primary_key=True)
    meal_id: Mapped[int] = mapped_column(ForeignKey("recipes.id", ondelete="CASCADE"), index=True)
    recipe_id: Mapped[int] = mapped_column(ForeignKey("recipes.id", ondelete="CASCADE"), index=True)
    role: Mapped[str] = mapped_column(String(40), default="Side")
    position: Mapped[int] = mapped_column(Integer, default=0)
    servings: Mapped[int | None] = mapped_column(Integer, nullable=True)  # None = the meal's servings

    meal: Mapped[Recipe] = relationship(foreign_keys=[meal_id], back_populates="parts")
    recipe: Mapped[Recipe] = relationship(foreign_keys=[recipe_id])


class Pairing(Base):
    """'Serve with' idea for a recipe or meal. Either links one of your recipes (side_id) or is only an
    idea (title + note), e.g. suggested by the AI, until you turn it into a recipe."""
    __tablename__ = "pairings"
    id: Mapped[int] = mapped_column(primary_key=True)
    recipe_id: Mapped[int] = mapped_column(ForeignKey("recipes.id", ondelete="CASCADE"), index=True)
    side_id: Mapped[int | None] = mapped_column(ForeignKey("recipes.id", ondelete="CASCADE"), nullable=True)
    title: Mapped[str] = mapped_column(String(300), default="")
    note: Mapped[str] = mapped_column(String(500), default="")
    role: Mapped[str] = mapped_column(String(40), default="Side")
    source: Mapped[str] = mapped_column(String(10), default="mine")  # mine | ai
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    recipe: Mapped[Recipe] = relationship(foreign_keys=[recipe_id], back_populates="pairings")
    side: Mapped[Recipe | None] = relationship(foreign_keys=[side_id])

    @property
    def label(self) -> str:
        return self.side.title if self.side else self.title

    @property
    def is_idea(self) -> bool:
        """An AI idea that has not been turned into a recipe yet (shown faded)."""
        return self.side_id is None


class RecipeReview(Base):
    """The latest AI review of a recipe ("Kitchen review"). data is JSON, see kitchen.py; basis is a hash of the
    ingredients and steps it was made for, so a review of an older version is never applied."""
    __tablename__ = "recipe_reviews"
    id: Mapped[int] = mapped_column(primary_key=True)
    recipe_id: Mapped[int] = mapped_column(ForeignKey("recipes.id", ondelete="CASCADE"), index=True)
    data: Mapped[str] = mapped_column(Text, default="{}")
    basis: Mapped[str] = mapped_column(String(40), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class Twist(Base):
    """An AI idea for giving a recipe a twist: a few line edits on top of the recipe. Saving it as a variation
    creates a new recipe (variation_id); until then it is shown faded below the recipe."""
    __tablename__ = "twists"
    id: Mapped[int] = mapped_column(primary_key=True)
    recipe_id: Mapped[int] = mapped_column(ForeignKey("recipes.id", ondelete="CASCADE"), index=True)
    title: Mapped[str] = mapped_column(String(300), default="")
    angle: Mapped[str] = mapped_column(String(120), default="")      # e.g. "Smoky · pantry"
    summary: Mapped[str] = mapped_column(Text, default="")
    minutes_delta: Mapped[int] = mapped_column(Integer, default=0)
    edits: Mapped[str] = mapped_column(Text, default="[]")            # JSON list, see kitchen.py
    basis: Mapped[str] = mapped_column(String(40), default="")
    variation_id: Mapped[int | None] = mapped_column(ForeignKey("recipes.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    recipe: Mapped["Recipe"] = relationship(foreign_keys=[recipe_id])
    variation: Mapped["Recipe | None"] = relationship(foreign_keys=[variation_id])


class RecipeVersion(Base):
    """A recipe's content just before a change, plus what that change was: reason (shown as "what"), source
    (edit | review | twist | claude | restore; '' for rows from before v1.8) and who made it. History reads the
    rows in order: the content after change k is row k+1's content, or the recipe itself for the newest one."""
    __tablename__ = "recipe_versions"
    id: Mapped[int] = mapped_column(primary_key=True)
    recipe_id: Mapped[int] = mapped_column(ForeignKey("recipes.id", ondelete="CASCADE"), index=True)
    reason: Mapped[str] = mapped_column(String(200), default="")
    source: Mapped[str] = mapped_column(String(20), default="", server_default="")
    author_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    title: Mapped[str] = mapped_column(String(300), default="")
    description: Mapped[str] = mapped_column(Text, default="")
    servings: Mapped[int | None] = mapped_column(Integer, nullable=True)
    prep_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cook_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    ingredients: Mapped[str] = mapped_column(Text, default="")
    instructions: Mapped[str] = mapped_column(Text, default="")
    notes: Mapped[str] = mapped_column(Text, default="")
    bread: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    author: Mapped["User | None"] = relationship()


class Cookbook(Base):
    __tablename__ = "cookbooks"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="")
    color: Mapped[str] = mapped_column(String(20), default="#c2410c")
    # Whose cookbook this belongs to. Every user has their own; see "Per-user data" at the end of this file.
    owner_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    recipes: Mapped[list[Recipe]] = relationship(
        secondary=recipe_cookbook, back_populates="cookbooks", order_by="Recipe.title"
    )


class CookLog(Base):
    """One entry in the cooking calendar: what was cooked, when, for whom."""
    __tablename__ = "cook_logs"
    id: Mapped[int] = mapped_column(primary_key=True)
    recipe_id: Mapped[int | None] = mapped_column(ForeignKey("recipes.id", ondelete="SET NULL"), nullable=True)
    title: Mapped[str] = mapped_column(String(300), default="")  # used when no recipe is linked
    cooked_on: Mapped[date] = mapped_column(Date, index=True)
    guests = GuestNames()  # "for whom": "Anna, Tom", kept one per row in served_guests
    guests_text: Mapped[str] = mapped_column("guests", String(500), default="")  # copy for older app versions
    notes: Mapped[str] = mapped_column(Text, default="")
    rating: Mapped[int | None] = mapped_column(Integer, nullable=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    # Whose cookbook this belongs to. Every user has their own; see "Per-user data" at the end of this file.
    owner_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=True, index=True)
    # Bake log (v1.18): for a bread, how this bake went, as JSON (see bakelog.FIELDS), and a crumb photo.
    bake: Mapped[str] = mapped_column(Text, default="")
    photo: Mapped[str] = mapped_column(String(255), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    recipe: Mapped[Recipe | None] = relationship(back_populates="logs")
    user: Mapped[User | None] = relationship(foreign_keys=[user_id])
    served: Mapped[list["ServedGuest"]] = relationship(order_by="ServedGuest.position", lazy="selectin",
                                                       cascade="all, delete-orphan")

    @property
    def label(self) -> str:
        return self.recipe.title if self.recipe else (self.title or "Untitled")


class MealPlan(Base):
    __tablename__ = "meal_plan"
    id: Mapped[int] = mapped_column(primary_key=True)
    day: Mapped[date] = mapped_column(Date, index=True)
    meal: Mapped[str] = mapped_column(String(20), default="dinner")
    recipe_id: Mapped[int | None] = mapped_column(ForeignKey("recipes.id", ondelete="CASCADE"), nullable=True)
    note: Mapped[str] = mapped_column(String(300), default="")
    servings: Mapped[int | None] = mapped_column(Integer, nullable=True)
    guests = GuestNames()  # "for whom", same as CookLog.guests
    guests_text: Mapped[str] = mapped_column("guests", String(500), default="")  # copy for older app versions
    cooked: Mapped[bool] = mapped_column(Boolean, default=False)
    # Eating a dish cooked on an earlier day (planned by the AI meal plan): nothing to cook or buy.
    leftovers: Mapped[bool] = mapped_column(Boolean, default=False)
    # Whose cookbook this belongs to. Every user has their own; see "Per-user data" at the end of this file.
    owner_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=True, index=True)

    recipe: Mapped[Recipe | None] = relationship()
    served: Mapped[list["ServedGuest"]] = relationship(order_by="ServedGuest.position", lazy="selectin",
                                                       cascade="all, delete-orphan")

    @property
    def label(self) -> str:
        return self.recipe.title if self.recipe else (self.note or "Untitled")


class ServedGuest(Base):
    """One person at the table for a cooking-log entry or a planned meal (exactly one of the two is set).
    Read and written through CookLog.guests / MealPlan.guests; filter in SQL with
    CookLog.served.any(ServedGuest.name_key == name.lower())."""
    __tablename__ = "served_guests"
    id: Mapped[int] = mapped_column(primary_key=True)
    cook_log_id: Mapped[int | None] = mapped_column(ForeignKey("cook_logs.id", ondelete="CASCADE"), nullable=True,
                                                    index=True)
    meal_plan_id: Mapped[int | None] = mapped_column(ForeignKey("meal_plan.id", ondelete="CASCADE"), nullable=True,
                                                     index=True)
    position: Mapped[int] = mapped_column(Integer, default=0)
    name: Mapped[str] = mapped_column(String(120))
    name_key: Mapped[str] = mapped_column(String(120), index=True)  # lower-case name, for matching


class Guest(Base):
    """Someone you cook for, as named in "for whom" on the cooking log and the meal planner. The row only exists
    once you write down something about them: their food profile (allergies, intolerances, likes, dislikes)."""
    __tablename__ = "guests"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    # JSON list of {"kind": allergy|intolerance|like|dislike, "label": str, "strong": bool, "words": str, "except": str}
    profile: Mapped[str] = mapped_column(Text, default="[]")
    notes: Mapped[str] = mapped_column(Text, default="")
    # Whose cookbook this belongs to. Every user has their own; see "Per-user data" at the end of this file.
    owner_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    @property
    def traits(self) -> list[dict]:
        try:
            data = json.loads(self.profile or "[]")
        except ValueError:
            return []
        return [t for t in data if isinstance(t, dict) and t.get("label")]

    def set_traits(self, traits: list[dict]) -> None:
        self.profile = json.dumps(traits, ensure_ascii=False)


class ShoppingItem(Base):
    __tablename__ = "shopping_items"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(300))
    quantity: Mapped[float | None] = mapped_column(Float, nullable=True)
    unit: Mapped[str] = mapped_column(String(40), default="")
    note: Mapped[str] = mapped_column(String(300), default="")  # e.g. "for: Lasagne"
    # Whose cookbook this belongs to. Every user has their own; see "Per-user data" at the end of this file.
    owner_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=True, index=True)
    checked: Mapped[bool] = mapped_column(Boolean, default=False)
    position: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class OAuthClient(Base):
    """An app that may ask for access to the cookbook (e.g. Claude), registered by itself via OAuth Dynamic
    Client Registration. It gets nothing until a signed-in person approves it on the consent page."""
    __tablename__ = "oauth_clients"
    id: Mapped[int] = mapped_column(primary_key=True)
    client_id: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    secret_hash: Mapped[str] = mapped_column(String(64), default="")  # empty = public client (PKCE only)
    name: Mapped[str] = mapped_column(String(200), default="")
    redirect_uris: Mapped[str] = mapped_column(Text, default="[]")  # JSON list
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class OAuthCode(Base):
    """A one-time authorization code (10 minutes), bound to client, redirect URI and PKCE challenge."""
    __tablename__ = "oauth_codes"
    id: Mapped[int] = mapped_column(primary_key=True)
    code_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    client_id: Mapped[str] = mapped_column(String(80))
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    redirect_uri: Mapped[str] = mapped_column(Text, default="")
    challenge: Mapped[str] = mapped_column(String(200), default="")
    scope: Mapped[str] = mapped_column(String(200), default="")
    expires_at: Mapped[datetime] = mapped_column(DateTime)


class ApiToken(Base):
    """A bearer token for the MCP endpoint. kind: access / refresh (from OAuth; one grant = one connected app)
    or personal (made in Settings, the fallback without OAuth). Only a SHA-256 hash of the token is stored."""
    __tablename__ = "api_tokens"
    id: Mapped[int] = mapped_column(primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    kind: Mapped[str] = mapped_column(String(10))
    grant: Mapped[str] = mapped_column(String(40), index=True)
    name: Mapped[str] = mapped_column(String(200), default="")
    hint: Mapped[str] = mapped_column(String(20), default="")  # last characters, to recognise a token
    client_id: Mapped[str] = mapped_column(String(80), default="")
    scope: Mapped[str] = mapped_column(String(200), default="")
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    user: Mapped[User] = relationship()


OWNER_DDL = "INTEGER REFERENCES users(id) ON DELETE CASCADE"

# Columns added between v1.0 and v1.18, before migrations. create_all() does not alter existing tables, so they are
# added by hand at every start (a no-op once there). Frozen: new schema changes go in an Alembic migration in
# app/migrations/versions/ (see README, "Database changes").
NEW_COLUMNS = {
    "users": {
        "google_sub": "VARCHAR(255)",
        "google_email": "VARCHAR(255)",
        "google_scopes": "TEXT",
        "google_refresh_token": "TEXT",
        "status": "VARCHAR(20) NOT NULL DEFAULT 'active'",
        "ai_allowed": "BOOLEAN NOT NULL DEFAULT TRUE",
    },
    "recipes": {
        "kind": "VARCHAR(20) NOT NULL DEFAULT 'standard'",
        "bread": "TEXT NOT NULL DEFAULT ''",
        "serve_at": "VARCHAR(5) NOT NULL DEFAULT ''",
        "variation_of_id": "INTEGER REFERENCES recipes(id) ON DELETE SET NULL",
        "owner_id": OWNER_DDL,
        "share_token": "VARCHAR(40)",
        "shared_by": "VARCHAR(120) NOT NULL DEFAULT ''",
        "shared_from_id": "INTEGER",
        "image_original": "VARCHAR(300) NOT NULL DEFAULT ''",
        "image_edit": "TEXT NOT NULL DEFAULT ''",
    },
    "cookbooks": {"owner_id": OWNER_DDL},
    "cook_logs": {"owner_id": OWNER_DDL, "bake": "TEXT NOT NULL DEFAULT ''",
                  "photo": "VARCHAR(255) NOT NULL DEFAULT ''"},
    "meal_plan": {"owner_id": OWNER_DDL, "guests": "VARCHAR(500) NOT NULL DEFAULT ''",
                  "leftovers": "BOOLEAN NOT NULL DEFAULT FALSE"},
    "shopping_items": {"owner_id": OWNER_DDL},
    "recipe_versions": {
        "source": "VARCHAR(20) NOT NULL DEFAULT ''",
        "author_id": "INTEGER REFERENCES users(id) ON DELETE SET NULL",
    },
}


def init_db() -> None:
    """Bring the database up to date at start-up: create missing tables, add the pre-Alembic columns, mark a
    database from before migrations as the baseline (0001), then run the migrations up to head."""
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import inspect, text
    Base.metadata.create_all(engine)
    insp = inspect(engine)
    with engine.begin() as conn:
        for table, cols in NEW_COLUMNS.items():
            have = {c["name"] for c in insp.get_columns(table)}
            for name, ddl in cols.items():
                if name not in have:
                    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))
        conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS ix_users_google_sub ON users (google_sub)"))
        conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS ix_recipes_share_token ON recipes (share_token)"))
        for table in OWNED_TABLES:
            conn.execute(text(f"CREATE INDEX IF NOT EXISTS ix_{table}_owner_id ON {table} (owner_id)"))
        migrate_to_multi_user(conn)
    cfg = Config()
    cfg.set_main_option("script_location", str(Path(__file__).parent / "migrations"))
    with engine.begin() as conn:
        cfg.attributes["connection"] = conn
        if not insp.has_table("alembic_version"):
            command.stamp(cfg, "0001")
        command.upgrade(cfg, "head")
        backfill_served_guests(conn)


def backfill_served_guests(conn) -> int:
    """Make served_guests rows for entries that only have the old comma text (a database restored from a backup
    made before v1.18, or rows written by an older image after a rollback). Idempotent; returns rows added."""
    from sqlalchemy import insert, text
    added = 0
    for table, fk in (("cook_logs", "cook_log_id"), ("meal_plan", "meal_plan_id")):
        rows = conn.execute(text(
            f"SELECT id, guests FROM {table} WHERE guests <> '' AND id NOT IN "
            f"(SELECT {fk} FROM served_guests WHERE {fk} IS NOT NULL)")).all()
        values = [{fk: rid, "position": i, "name": n, "name_key": n.lower()}
                  for rid, names in rows for i, n in enumerate(split_guest_names(names))]
        if values:
            conn.execute(insert(ServedGuest.__table__), values)
            added += len(values)
    return added


def migrate_to_multi_user(conn) -> None:
    """v1.11: everything made before cookbooks were per user belongs to the first admin (the person who set the
    app up), and so do the settings that are now per user. Runs at every start; a no-op once done."""
    from sqlalchemy import text
    owner = conn.execute(text("SELECT id FROM users ORDER BY is_admin DESC, id LIMIT 1")).scalar()
    if owner is None:
        return
    for table in OWNED_TABLES:
        conn.execute(text(f"UPDATE {table} SET owner_id = :o WHERE owner_id IS NULL"), {"o": owner})
    for key in PER_USER_SETTINGS:
        old = conn.execute(text("SELECT value FROM settings WHERE key = :k"), {"k": key}).scalar()
        if old is None:
            continue
        new_key = user_key(key, owner)
        if conn.execute(text("SELECT 1 FROM settings WHERE key = :k"), {"k": new_key}).scalar() is None:
            conn.execute(text("INSERT INTO settings (key, value) VALUES (:k, :v)"), {"k": new_key, "v": old})
        conn.execute(text("DELETE FROM settings WHERE key = :k"), {"k": key})


def user_key(key: str, user_id: int) -> str:
    """Settings each person has for themselves (pantry staples, kitchen display link) are stored as key:uid."""
    return f"{key}:{user_id}"


def get_setting(db, key: str, default: str = "") -> str:
    row = db.get(Setting, key)
    return row.value if row else default


def set_setting(db, key: str, value: str) -> None:
    row = db.get(Setting, key)
    if row:
        row.value = value
    else:
        db.add(Setting(key=key, value=value))


# ---------------------------------------------------------------- Per-user data
#
# Each person who signs in has their own cookbook: recipes, cookbooks, cooking log, meal plan and shopping list
# carry owner_id. Rows that hang off a recipe (meal parts, pairings, reviews, twists, versions) belong to the
# recipe's owner. A database session is bound to one person with bind_owner(); from then on
#   * every ORM SELECT (also db.get() and lazy loads) only sees that person's rows of the owned tables, and
#   * every flush gives new owned rows that owner and refuses to write anything that belongs to, or points at,
#     someone else's rows.
# So a page or connector tool cannot reach another person's data even where it forgets a filter. A session not
# bound to anyone sees no owned rows at all. Reading someone else's recipe (a share link) needs an explicitly
# unscoped session: SessionLocal(info={"all_owners": True}), used read-only.

OWNED = (Recipe, Cookbook, CookLog, MealPlan, ShoppingItem, Guest)
OWNED_TABLES = ("recipes", "cookbooks", "cook_logs", "meal_plan", "shopping_items", "guests")
PER_USER_SETTINGS = ("pantry_staples", "kiosk_token")
# Rows that point at recipes: class -> columns holding a recipe id.
RECIPE_REFS = {
    Recipe: ("variation_of_id",), CookLog: ("recipe_id",), MealPlan: ("recipe_id",),
    MealPart: ("meal_id", "recipe_id"), Pairing: ("recipe_id", "side_id"), RecipeReview: ("recipe_id",),
    Twist: ("recipe_id", "variation_id"), RecipeVersion: ("recipe_id",), RecipeShare: ("recipe_id",),
}


class OwnershipError(Exception):
    pass


def bind_owner(db, user_id: int) -> None:
    db.info["owner_id"] = user_id


def owner_of(db) -> int | None:
    return db.info.get("owner_id")


@event.listens_for(Session, "do_orm_execute")
def _scope_to_owner(state):
    if not state.is_select or state.session.info.get("all_owners") or state.execution_options.get("all_owners"):
        return  # an explicit read across cookbooks (share links, the admin's people list)
    uid = state.session.info.get("owner_id")
    uid = -1 if uid is None else uid   # not bound to anyone: no owned rows
    state.statement = state.statement.options(
        *(with_loader_criteria(m, m.owner_id == uid, include_aliases=True) for m in OWNED))


@event.listens_for(Session, "before_flush")
def _check_owner(session, flush_context, instances):
    if session.info.get("all_owners"):
        if session.new or session.dirty or session.deleted:
            raise OwnershipError("an unscoped session is read-only")
        return
    uid = session.info.get("owner_id")
    recipe_ids = set()
    for obj in list(session.new) + list(session.dirty) + list(session.deleted):
        if isinstance(obj, OWNED):
            if obj.owner_id is None and obj in session.new and uid is not None:
                obj.owner_id = uid
            if uid is None or obj.owner_id != uid:
                raise OwnershipError(f"{type(obj).__name__} belongs to someone else")
        for col in RECIPE_REFS.get(type(obj), ()):
            rid = getattr(obj, col)
            if rid is not None and not (isinstance(obj, Recipe) and rid == obj.id):
                recipe_ids.add(rid)
    if recipe_ids:
        if uid is None:
            raise OwnershipError("not bound to a cookbook")
        with session.no_autoflush:
            mine = set(session.scalars(select(Recipe.id).where(Recipe.id.in_(recipe_ids))))
        if recipe_ids - mine:
            raise OwnershipError("refers to a recipe in someone else's cookbook")
