from datetime import date, datetime

from sqlalchemy import (
    Boolean, Column, Date, DateTime, Float, ForeignKey, Integer, String, Table, Text,
    create_engine, event, func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, sessionmaker

from . import config

connect_args = {"check_same_thread": False} if config.DATABASE_URL.startswith("sqlite") else {}
engine = create_engine(config.DATABASE_URL, pool_pre_ping=True, connect_args=connect_args)
if config.DATABASE_URL.startswith("sqlite"):
    @event.listens_for(engine, "connect")
    def _sqlite_fk(dbapi_conn, _):
        dbapi_conn.execute("PRAGMA foreign_keys=ON")

SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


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
    guests: Mapped[str] = mapped_column(String(500), default="")  # "for whom"
    notes: Mapped[str] = mapped_column(Text, default="")
    rating: Mapped[int | None] = mapped_column(Integer, nullable=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    recipe: Mapped[Recipe | None] = relationship(back_populates="logs")
    user: Mapped[User | None] = relationship()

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
    cooked: Mapped[bool] = mapped_column(Boolean, default=False)

    recipe: Mapped[Recipe | None] = relationship()

    @property
    def label(self) -> str:
        return self.recipe.title if self.recipe else (self.note or "Untitled")


class ShoppingItem(Base):
    __tablename__ = "shopping_items"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(300))
    quantity: Mapped[float | None] = mapped_column(Float, nullable=True)
    unit: Mapped[str] = mapped_column(String(40), default="")
    note: Mapped[str] = mapped_column(String(300), default="")  # e.g. "for: Lasagne"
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


# Columns added after v1.0. create_all() does not alter existing tables, so add them by hand.
NEW_COLUMNS = {
    "users": {
        "google_sub": "VARCHAR(255)",
        "google_email": "VARCHAR(255)",
        "google_scopes": "TEXT",
        "google_refresh_token": "TEXT",
    },
    "recipes": {
        "kind": "VARCHAR(20) NOT NULL DEFAULT 'standard'",
        "bread": "TEXT NOT NULL DEFAULT ''",
        "serve_at": "VARCHAR(5) NOT NULL DEFAULT ''",
        "variation_of_id": "INTEGER REFERENCES recipes(id) ON DELETE SET NULL",
    },
    "recipe_versions": {
        "source": "VARCHAR(20) NOT NULL DEFAULT ''",
        "author_id": "INTEGER REFERENCES users(id) ON DELETE SET NULL",
    },
}


def init_db() -> None:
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


def get_setting(db, key: str, default: str = "") -> str:
    row = db.get(Setting, key)
    return row.value if row else default


def set_setting(db, key: str, value: str) -> None:
    row = db.get(Setting, key)
    if row:
        row.value = value
    else:
        db.add(Setting(key=key, value=value))
