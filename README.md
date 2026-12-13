# Cookbook: self-hosted family cookbook for TrueNAS / Docker

This README is two things at once:

1. The documentation for the app (install, configure, use).
2. A **complete specification** you can hand to an AI coding assistant (or a developer) to rebuild the
   application from scratch with the same behaviour, data model and deployment. Sections marked **Spec**
   are written for that purpose. To rebuild, use a prompt like:

   > Build the application described in this README exactly as specified. Follow every **Spec** section
   > (tech stack, data model, routes, business rules, AI integration, Docker/TrueNAS deployment). Keep the
   > file layout. When done, run the acceptance tests in section 13 against the Docker Compose stack.

Version described: **1.9** (December 2026): book-like design, tablet mode, e-paper mode, cook mode, kitchen display,
bread recipes with a baker's percentage calculator, sourdough levain calculator, e-paper whole-recipe view sized to the display,
**meals made of several dishes** (main, sides…) with a game plan and "Serve with" ideas (your recipes and AI alternatives),
AI kitchen review and twists, a **Claude connector** (remote MCP server with OAuth) to read and change the cookbook from Claude,
a **recipe history** with tracked changes, who made each change, and roll back or new recipe from any version,
**"What can I cook?"** (search by the ingredients you have, sorted by what's missing) and **quick find** (press `/` on any page).

---

## 1. What it is

A self-hosted web app for recipes where every person has their own cookbook, running as two Docker containers (web app + PostgreSQL),
designed for **TrueNAS SCALE** ("Install via YAML" custom app) but usable on any Docker host. It is used
from desktop and phone browsers on the home network.

### Features

| Feature | What the user can do |
|---|---|
| Recipes | Write, edit, delete recipes with photo, description, servings, prep/cook time, ingredients (with sections), steps, notes, tags, source link, 1–5 star rating, favourite flag. **Photo**: paste a picture straight from the clipboard (Ctrl/⌘+V anywhere on the form; on phones a Paste button, Choose and Camera), drop it or choose a file, then **rotate** (90° left/right), **flip**, **straighten** (±10°) and **crop** (free, 4:3, square or 16:9) right in the form; the original is kept so the crop can be changed later (6.6g). Search, filter by tag/favourite, sort A–Z / newest / best rated. **Quick find**: press `/` (or Ctrl/⌘+K, or the search box in the top bar) on any page for results as you type, grouped by where the words were found, with Enter to open, Shift+Enter for cook mode, and quick actions (plan it, add to the shopping list, what can I cook with it). **What can I cook?** (`/pantry`, "By ingredient"): list what you have as chips; recipes that use them are sorted into *ready to cook*, *missing one thing* and *missing two or three*, with one button to put what's missing on the shopping list. Pantry staples (salt, oil…) are always assumed and editable in Settings. Scale ingredient quantities to any number of servings. Print view. |
| Photo import (AI) | Upload one or more photos (cookbook page, handwritten card, screenshot). Claude (Anthropic API) transcribes them into a recipe draft, which the user reviews in the normal edit form before saving. Optionally keeps the first photo as recipe picture. |
| URL import | Paste a recipe URL. The page's schema.org/Recipe data is parsed (recipe-scrapers, then own JSON-LD parser). If the page has no structured data and AI is configured, Claude reads the page text. Recipe image is downloaded. Result opens as a draft in the edit form. |
| Manual entry | "Write a recipe" form. |
| Bread recipes | A recipe can be of type **Bread**. Instead of an ingredient list it stores a baker's percentage formula (same layout as a bakery spreadsheet): flour blend (each flour as % of total flour), other ingredients as % of flour (water, salt, oil…, liquids marked), levain as % of flour and its composition. Dough size = number of pieces × piece weight, or a target dough weight. The recipe page shows a table with **Recipe / Levain / Final dough** columns (% and grams), total hydration, and lets you resize (e.g. 28 × 75 g) without editing; the table updates live while you type. Live preview while editing. Shopping list and cook mode use the computed grams. |
| Bake log | Bread recipes have a **Bake log** under the method: one row per bake, newest first, with hydration, levain, room / dough temperature, bulk time and rise, proof, oven, a **crumb photo**, stars and notes. Values that changed from the bake before are marked in the accent colour; levain and oven only get a column once they ever changed (otherwise one line says they were the same every time). The best-rated bake is marked "Best so far". **Log today's bake** is filled in from the recipe (hydration, levain) and the last bake (everything else); the photo can be chosen, taken or pasted. Every bake is also a cooking-calendar entry. Edit a bake later (e.g. to add the photo once the loaf has cooled) or delete it. **For the next bake**: when the best bake used another hydration than the recipe, a tip says so (with the lower-rated bakes nearby) and offers **Set recipe to N %** (changes the water; the old version is kept in History) or **Keep**. |
| Levain calculator | For sourdough: build the levain from a starter with a feed ratio starter : water : flour (e.g. 1:3:5) and a **starter hydration** input (e.g. 60 % stiff or 100 % liquid). Shows grams of starter, water and flour, the resulting levain hydration and its total flour/water. Inside a bread recipe it is a switch: the levain's water % then follows from the ratio, and the build amount can include an extra % (leftover in the jar). Stand-alone page at `/levain`; results update live while you type (no Calculate button). |
| Meals | A recipe can be of type **Meal**: several dishes, each a normal recipe from the collection with a **role** (Main, Side, Starter, Sauce, Salad, Bread, Dessert, Drink) and optional own servings. The meal page has a **menu card** (one row per dish: picture, role, name, times, link to its chapter), **Serve with** ideas, a **game plan** (timeline worked out backwards from a serving time using each dish's prep and cook times), one numbered **chapter** per dish (ingredients + method, scaled to the meal's servings) and a "Bring it together" section (the meal's own steps). A sticky jump bar links the sections. Cook mode, planner, shopping list and kitchen display treat a meal as one entry and expand its dishes. |
| Serve with | Every recipe and meal has a "Serve with" row: your own recipes that go with it (add any recipe with a role) and **AI alternatives** ("Suggest more" asks Claude for 3 ideas). AI ideas are shown faded with an "✦ AI" badge until you turn one into a recipe with **Create recipe**: Claude drafts the full recipe, which opens in the normal form; after saving you choose to add it to the meal, replace one of its dishes (the replaced dish stays as an alternative), or only keep it as an alternative, and optionally to suggest it with the meal's main dish everywhere. On a meal, a "Serve with" recipe can be added or swapped in with one click; a meal also shows the ideas of its main dish. "Write a new side dish" opens a blank form that adds the result to the meal. |
| Kitchen review (AI) | "✦ Review" on a recipe asks Claude for an honest review aimed at low-hanging fruit: a short verdict, what the recipe already gets right, and at most 5 notes (each with impact *Big win / Worth it / Polish* and effort, e.g. "1 min"). Each note sits under the line it changes, with the words it changes underlined, and can be included or skipped ("Polish" notes start skipped). If the recipe is already good, the review says so plainly (green verdict, no notes) and offers a twist instead. "Preview N changes" opens your recipe and the improved one **side by side** (deletions struck out on the left, additions highlighted on the right with the reason); then **Update my recipe** (old version kept in History), **Save as a copy** ("<title> (improved)", linked as a variation) or Cancel. |
| Twists (AI) | "✦ Add a twist" asks Claude for 4 smart ideas that give the dish a new character (e.g. smoky, lighter, texture, another cuisine), optionally steered with free text ("spicier", "use the leftover feta"). They show as faded cards in a **Twists** section below the recipe with a one-line summary and how much changes; "Preview side by side" opens the same comparison page with **Save as a variation** (its own recipe, linked back, "A variation of …" on its page), **Apply to my recipe** (old version kept) or Discard. Saved twists stay as normal cards. |
| History | Every edit, applied review or twist, change from Claude and rollback keeps the previous content (title, description, servings, times, ingredients, steps, notes, bread formula) together with **what** changed, **when** and **who or what** made the change (the person's name, Kitchen review, Twist, Claude connector, Rolled back; the first version says Imported from <site> or Created). "↺ History · N" on the recipe page opens the History page: versions newest first on the left (date, what, source badge, a short summary of the change), the chosen version on the right as a recipe with **tracked changes** (struck out / marked): *What this change did*, *Changes since, up to today* or *Just this version*. From any earlier version: **Roll back to this version** (the recipe keeps its place, cookbooks, plans and log; today's version becomes a new version, so a rollback can be undone) or **New recipe from this version** (named, linked as a variation, gets a copy of the photo). Both go through one dialog with the two choices. |
| Cookbooks | User-defined collections (name, description, colour). A recipe can be in several cookbooks. Add/remove recipes from either side. |
| Cooking calendar | Log what was cooked, on which date, **for whom** (free text, comma separated), notes and rating. Month grid view, list of the month, filter by **one or more people** (days where all of them were served filled dark, days with only some of them filled light); **Year view** (12 small months, any year) with the person's days highlighted and a strip of years with visits per month. Each recipe page shows how often and when it was cooked, with history. Entries can be for a recipe or free text ("Leftover stir fry"). |
| Guest book | Everyone you cook for (every name in "for whom"), A–Z with meals and last dish. Per person: **everything they were ever served** (all years, by visit, who else came, notes, ratings, "served 2×"), a Meals / Year toggle, and an **At the table** card: allergies, intolerances, likes and dislikes (a like or dislike can be strong: "loves" / "really dislikes"), plus notes, what is coming up for them, favourites and well-rated dishes they never had. |
| Food warnings | Planned meals have a **for whom**. Allergies and intolerances always warn, strong likes and dislikes too: on the planner entry, in a heads-up after adding, as notes in the margin of the recipe's ingredients (with swaps, e.g. "Try olive oil"), and in "Who's coming?". Common allergens know their ingredients ("Lactose" = milk, cream, butter, cheese…, not coconut milk). |
| Meal planner | Week view (Mon–Sun) with meals breakfast / lunch / dinner / snack. "+ add" opens **Who's coming?** (a side panel on wide screens, a page on phones): pick the people, see what the table needs, then recipes sorted into *They'll love it*, *Fine for everyone*, *Needs a swap*, *Not for this table*; picking a clash asks first and offers better fits. Or add a note ("Eating out"). Mark a planned meal as cooked (creates a calendar entry with the same people). Navigate weeks. |
| AI meal plan | "✦ Plan next 5 days" on the planner opens a **planning sheet** for the next five days (from tomorrow). Each day says how much time it has (≤ 30 min / 1 h / Any time / Skip; workdays default to quick, weekends and **public holidays** (Austria by default, or Germany, Switzerland, none) to any time) and **who's eating** (You + chips from the guest book, or a typed name). Claude picks a dish per day from your cookbook so ingredients bought for one day are used up on another and big pots come back as **leftovers** on busy days, never the same dish more than 2 days in a row, never a guest's allergy or intolerance, dislikes avoided or kept on the side, likes counted in a dish's favour (a little / clearly / a lot). Each day shows the dish, time, portions, notes for the guests (♥ / ✓ / ⇄) and why; **lock** a day or ask for **another** dish; "At the table" lists every guest's needs; "Where the shopping goes" draws one bar per shared ingredient across the days. Free-text wishes ("no fish this week"). "Put in planner" adds the days (with servings and guests; leftover days are marked and skipped by the shopping list). |
| Shopping list | Add ingredients from a recipe (choose which, scaled to servings), or all ingredients of a planned week in one click, or type items. Identical items are merged and quantities summed, with g/kg and ml/l/dl/cl unified. Tick items off (no page reload), remove checked, clear all, plain-text export. Each person has their own. |
| Accounts | First visitor creates the admin account. Admin adds/removes people. Everyone can change their own password. **Every person has their own cookbook** (recipes, cookbooks, calendar, meal plan, shopping list, pantry staples, kitchen display link) and starts with an empty one; nobody sees anyone else's (6.10). Optional **Sign in with Google**: each person links their Google account in Settings, the admin lists allowed Google addresses in `GOOGLE_ALLOWED_EMAILS`, and under **Who can join** chooses whether anyone else with a Google account can join: never, after the admin approves (default), or straight away; new people get AI features only if the admin allows it (6.9). |
| Tablet mode (iPad) | Per-device display mode with large touch targets, bigger text, ingredients pinned next to the steps, planner cards that fit portrait iPads. **Cook mode** shows one step at a time in large type with the ingredients alongside; swipe, arrow keys or big Back/Next buttons; the screen stays on (Wake Lock). |
| E-paper mode | Per-device mode for e-ink readers and displays (Kindle, Kobo, PocketBook, Boox, reMarkable): pure black on white, no colours, shadows, photos in lists, animations or hover effects; thick borders; large serif/sans type. Cook mode shows the **whole recipe on one screen** (ingredients, levain build, method, notes) as one text flow in columns: the bigger the display, the more columns and the larger the type (Kindle portrait: 1 column, 10" panel: 2–3, 13" landscape: 3–4). "One step at a time" switches to the paged mode (plain links, works without JavaScript). On screens ≥ 1100 px wide the recipe page's method also flows into columns. |
| Kitchen display | Read-only `/kitchen` page for a wall tablet or e-paper screen: today's and the next days' meals, the shopping list, recently cooked dishes and, where the screen has room, today's recipe in full ("Cooking today"). On e-paper it shows as many days as fit (3 / 5 / 7 by screen size); auto-refresh every 15 min. Opened with a secret display link (no login) that an admin creates or revokes in Settings. |
| Claude connector (MCP) | A remote MCP server at `/mcp` (streamable HTTP) so the household can use the cookbook from Claude (claude.ai web, desktop and phone apps, Claude Code) as a custom connector. Sign-in is OAuth 2.1 against the cookbook's own accounts: Claude registers itself, the person signs in and presses **Allow** (with an "Allow changes" switch for read-only access). Fallback: personal access tokens from Settings (`Authorization: Bearer cbk_…` or `?token=cbk_…`). 24 tools: overview, search, full recipes (scaled), history, cooking log, meal plan, shopping list, guest book (read / update profiles); create / update recipes and meals, precise line edits, restore versions, cookbooks, log cooked, plan / move / remove meals, shopping list add / from recipe / from plan / tick / remove. Recipe changes go through the same path as the edit form, so the earlier version is kept in History (source *Claude connector*, by the signed-in person). Recipes can't be deleted through it. Settings › Claude connector shows the URL, connected apps and tokens (disconnect any). |
| Sharing a recipe | "Share" on a recipe or meal makes a link (`/s/<token>`). Anyone with an account who opens it (after signing in) sees the recipe read-only with "<name> shared this recipe with you" and **Save to my cookbook**, which puts an independent copy in their own cookbook (a meal brings copies of its dishes; the photo is copied). The copy shows "From <name>'s cookbook". The owner can stop sharing; the link then 404s and saved copies stay. Since v1.19 the owner can also pick **Anyone with the link**: then it opens without an account as a printable recipe card (servings − / +, tick off ingredients), with options for the photo, the notes and how long the link works. |
| Settings | Anthropic API key and model (admin only; env vars override), people, password, JSON export. |
| Backup and restore | Admin: one .zip with every table and every photo; "Back up now", nightly backups (time and how many to keep), download, delete, restore from a kept backup or an uploaded file, with a safety backup first (6.11). Everyone: `/export.json` of their own recipes. |

---

## 2. Spec: tech stack

| Layer | Choice (pinned versions used in v1.0) |
|---|---|
| Language | Python 3.13 (`python:3.13-slim` base image) |
| Web framework | FastAPI 0.165 + Starlette 1.10, served by Uvicorn 0.54 (`uvicorn[standard]`) |
| Templates | Jinja2 3.1, **server-rendered HTML**, no SPA, no build step. Small vanilla JS file for enhancements; every feature must also work without JS. |
| ORM / DB | SQLAlchemy 2.1 (typed `Mapped[]` models), PostgreSQL 17 (`postgres:17-alpine`) via `psycopg[binary]` 3.3. SQLite fallback when `DATABASE_URL` is unset (dev). Tables created with `Base.metadata.create_all()` at start-up; from v1.18 schema changes are **Alembic** 1.20 migrations applied at start-up (section 5). |
| Sessions | Starlette `SessionMiddleware` (signed cookie, needs `itsdangerous`), cookie `cookbook_session`, 60 days, SameSite=Lax, Secure if `SECURE_COOKIES=true`. |
| Forms / uploads | `python-multipart` |
| HTTP client | `httpx` 0.29 |
| Images | Pillow 13 |
| URL import | `recipe-scrapers` 15.14 |
| AI | `anthropic` Python SDK 2.14, model `claude-opus-5-5` by default |
| Validation | pydantic 2.14 (FastAPI dependency) |

`requirements.txt`:

```
fastapi==0.165.0
uvicorn[standard]==0.54.0
SQLAlchemy==2.1.9
psycopg[binary]==3.3.9
Jinja2==3.1.6
python-multipart==0.0.34
itsdangerous==2.2.0
httpx==0.29.0
anthropic==2.14.0
pillow==13.0.0
recipe-scrapers==15.14.0
pydantic==2.14.4
```

---

## 3. Spec: file layout

```
cookbook/
├── README.md                  # this file
├── TRUENAS.md                 # step-by-step TrueNAS install guide (section 11)
├── Dockerfile
├── docker/entrypoint.sh
├── docker-compose.yml         # generic Docker host
├── truenas-app.yaml           # paste into TrueNAS "Install via YAML" (pulls ghcr.io/pringsen/cookbook)
├── truenas-app-local.yaml     # same, for an image built on the NAS (cookbook:local)
├── .env.example
├── .dockerignore              # .git, data, *.pyc, __pycache__, .env
├── requirements.txt
├── alembic.ini                # only for `alembic revision`; the app migrates itself at start-up
├── ruff.toml                  # lint: pyflakes + import order (CI runs `ruff check app tests`)
├── tests/                     # run.py + test_*.py scripts and seeds/ (section 13)
├── .github/workflows/docker-publish.yml   # test, then build & push to ghcr.io on every push to main
└── app/
    ├── __init__.py
    ├── config.py              # env vars, data dirs, secret key
    ├── db.py                  # engine, models, settings helpers
    ├── auth.py                # scrypt password hashing
    ├── ingredients.py         # ingredient-line parser, scaling, unit merging
    ├── importer.py            # URL fetch + schema.org parsing
    ├── ai.py                  # Claude photo/text → recipe, serve-with ideas, recipe drafts
    ├── bread.py               # baker's percentages + levain build (section 6.7)
    ├── meals.py               # meals: parts, game plan, serve-with ideas (section 6.6a)
    ├── kitchen.py             # kitchen review + twists: line edits, side-by-side diff, versions (6.6b)
    ├── history.py             # recipe history: versions, change summaries, tracked changes, roll back (6.6c)
    ├── pantry.py              # "What can I cook?" ingredient matching + quick find results (6.6d)
    ├── guests.py              # guest book, food profiles, matching + warnings, year view (6.6e)
    ├── autoplan.py            # AI meal plan for the next 5 days, public holidays, rule checks (6.6f)
    ├── photos.py              # photo editor: rotate / flip / straighten / crop applied with Pillow (6.6g)
    ├── backup.py              # full backup / restore .zip, nightly scheduler thread (6.11)
    ├── actions.py             # changes shared by web and MCP: shopping merge, recipe_change() versioning
    ├── oauth.py               # OAuth 2.1 server for the Claude connector + bearer token check (6.8)
    ├── google.py              # Sign in with Google (OpenID Connect client) (6.9)
    ├── mcp_server.py          # remote MCP server at /mcp: JSON-RPC, tool definitions (6.8)
    ├── ai_check.py            # `python -m app.ai_check`: every AI feature against the real API, scratch DB
    ├── migrations/            # Alembic: env.py, versions/0001_baseline.py, 0002_served_guests.py (section 5)
    ├── main.py                # FastAPI app: startup, middleware, error pages, includes the routers
    ├── web.py                 # helpers the pages share: templates, render, sign-in, CSRF forms, images, lookups
    ├── routes/                # the pages, one APIRouter per area, included in the order of ROUTERS:
    │                          #   auth, home, recipes, pantry, sharing, serve_with, kitchen_review,
    │                          #   recipe_history, imports, cookbooks, calendar, guest_book, planner,
    │                          #   planner_ai, shopping, settings, backup (6.11), display
    ├── static/  style.css, app.js, icon.svg,
    │            fonts/ (Newsreader + Inter woff2, OFL licences)
    └── templates/
        base.html, _card.html, setup.html, login.html, home.html,
        recipes.html, recipe.html, recipe_form.html, import.html,
        cookbooks.html, cookbook.html, calendar.html, planner.html,
        shopping.html, settings.html, error.html,
        cook.html (step-by-step cook mode), kitchen.html (kitchen display),
        _bread_editor.html (bread form part), _bread_table.html (recipe/levain/final table),
        _bread_lists.html (levain + final dough lists for cook mode), _levain_build.html, levain.html,
        meal.html (meal page), _serve_with.html (Serve with row), _part_row.html (meal editor row),
        _review.html (review verdict), _review_note.html (one note), _twists.html (Twists section),
        compare.html (side-by-side preview for review and twists), oauth_consent.html (connector Allow page),
        history.html (recipe history with tracked changes and the roll back / new recipe dialog),
        pantry.html ("What can I cook?" search by ingredient),
        guests.html (guest book A–Z), guest.html (one person: Meals / Year, At the table card),
        planner_pick.html ("Who's coming?" picker, also served bare with ?partial=1 for the drawer),
        planner_ai.html (AI meal plan: "Plan the next 5 days" sheet),
        _guest.html (macros: warning note, profile pill, 12-month year view), _bare.html (layout without chrome),
        restore.html (restore confirm: backup vs now counts, type RESTORE)
```

---

## 4. Spec: configuration (`app/config.py`)

| Env var | Default | Meaning |
|---|---|---|
| `DATA_DIR` | `/data` | Persistent folder. Contains `uploads/` (recipe photos), `backups/` and `.secret_key`. |
| `BACKUP_DIR` | `$DATA_DIR/backups` | Where backups are written and listed (6.11). Point it at another dataset to keep backups apart from the data. |
| `BACKUP_SCHEDULER` | `true` | `false` turns the nightly backup thread off (tests, or a second app container on the same database). |
| `DATABASE_URL` | `sqlite:///$DATA_DIR/cookbook.db` | e.g. `postgresql+psycopg://cookbook:PASS@db:5432/cookbook` |
| `ANTHROPIC_API_KEY` | empty | If set, overrides the key saved in Settings. |
| `AI_MODEL` | empty → `claude-opus-5-5` | If set, overrides the model saved in Settings. |
| `SECRET_KEY` | generated | If unset, a random `secrets.token_urlsafe(48)` is created once in `$DATA_DIR/.secret_key` (chmod 600) and reused. |
| `SECURE_COOKIES` | `false` | `true` behind HTTPS. |
| `TZ` | `UTC` | Container time zone; "today" uses local date. |
| `PUBLIC_URL` | empty | Public HTTPS address, e.g. `https://cookbook.example.com`. Used in OAuth metadata and the connector URL. Empty = taken from each request (`Host` / `X-Forwarded-Proto`). |
| `MCP_ENABLED` | `true` | `false` turns `/mcp` off (404). |
| `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET` | empty | OAuth client from Google Cloud (type *Web application*). Both set → "Sign in with Google" appears (6.9). |
| `GOOGLE_ALLOWED_EMAILS` | empty | Google accounts that may sign in without linking first, comma separated: `anna@gmail.com=anna` links that address to the existing user `anna`; `ben@gmail.com` or `@example.com` (whole domain) get a new non-admin account on first sign-in (admin if it is the very first account). Empty = only accounts linked in Settings. |
| `MCP_REDIRECT_HOSTS` | empty | Extra hosts (comma separated) an OAuth client may redirect back to. Always allowed: `claude.ai`, `claude.com` (and subdomains), `localhost`, `127.0.0.1`. `*` allows any. |
| `BUILD_NUMBER` / `BUILD_SHA` / `BUILD_DATE` | empty | Set at image build time by CI (Docker build args, see 11 CI), not by you. Shown in the page footer. |
| `PUID` / `PGID` | `568` / `568` | User the app process runs as (TrueNAS `apps` user). Used by the entrypoint. |

On start-up: create `DATA_DIR` and `DATA_DIR/uploads`; call `init_db()` with up to 30 retries, 2 s apart
(the DB container may still be starting); exit with a clear message if it never connects.

---

## 5. Spec: data model (`app/db.py`)

SQLAlchemy 2 declarative models. For SQLite, enable `PRAGMA foreign_keys=ON` on connect.

**users**: `id` PK · `username` str(80) unique, indexed, stored lower-case · `display_name` str(120) default "" ·
`password_hash` str(255) ("" = no password, Google only) · `is_admin` bool · `created_at` datetime server default now ·
`google_sub` str(255) nullable, unique index `ix_users_google_sub` · `google_email` str(255) nullable ·
`google_scopes` text nullable (space separated, as granted) · `google_refresh_token` text nullable (unused until a
feature asks for offline access, see 6.9) · `status` str(20) default `active` (`pending` / `declined` for Google
sign-ups waiting for or refused by the admin; only `active` people can sign in) · `ai_allowed` bool default true
(false → `ai_settings()` returns no key for that person's requests).
Property `name` = display_name or username.

**settings**: `key` str(80) PK · `value` text. Keys used: `anthropic_api_key`, `ai_model` (shared by everyone), and
per person (`user_key(key, uid)` = `key:uid`): `kiosk_token:<uid>` (secret for that person's kitchen display link;
empty = turned off), `pantry_staples:<uid>`.
Helpers `get_setting(db, key, default)` and `set_setting(db, key, value)`.

**recipes**: `id` · `title` str(300) indexed · `description` text · `servings` int null · `prep_minutes` int null ·
`cook_minutes` int null · `ingredients` text (one ingredient per line; a line ending in `:` or starting with `#`
is a section header) · `instructions` text (one step per line; header rule same as ingredients) · `notes` text ·
`tags` str(500) (comma separated) · `source_url` str(1000) · `image` str(300) (file name in uploads) · `image_original` str(300) default "" (v1.16: the photo as pasted or
chosen, kept so the edit can be changed) · `image_edit` text default "" (v1.16: JSON of the edit, 6.6g) ·
`rating` int null (1–5) · `favorite` bool · `kind` str(20) `standard|bread|meal` (default standard) · `bread` text (JSON
bread spec, see 6.7; empty for standard recipes) · `serve_at` str(5) (meals: usual serving time `HH:MM`, default '') ·
For a meal, `ingredients` is empty and `instructions` holds the "Bring it together" steps. · `created_by_id` FK users ON DELETE SET NULL · `created_at` ·
`updated_at` (onupdate now) · `variation_of_id` FK recipes ON DELETE SET NULL, null, indexed (a saved twist or
improved copy points to its original).
Relationships: `variation_of` / `variations` (self-referencing via `variation_of_id`), `cookbooks` (many-to-many), `logs` (CookLog, ordered by cooked_on desc), `parts` (MealPart where
`meal_id` = this recipe, ordered by position, delete-orphan), `pairings` (Pairing where `recipe_id` = this recipe).
Properties: `tag_list`, `total_minutes` (prep+cook, None if both None), `steps` (non-empty instruction lines).

**Migration**: `create_all()` does not add columns to existing tables. `init_db()` therefore checks a
`NEW_COLUMNS` map (`recipes.kind VARCHAR(20) NOT NULL DEFAULT 'standard'`, `recipes.bread TEXT NOT NULL DEFAULT ''`,
`recipes.serve_at VARCHAR(5) NOT NULL DEFAULT ''`,
`recipes.variation_of_id INTEGER REFERENCES recipes(id) ON DELETE SET NULL`)
with `inspect()` and runs `ALTER TABLE … ADD COLUMN` for each missing one, so a v1.2 database upgrades in place.

**meal_parts** (dishes of a meal): `id` · `meal_id` FK recipes CASCADE indexed · `recipe_id` FK recipes CASCADE
indexed (deleting a dish removes it from its meals) · `role` str(40) (one of `ROLES` = Main, Side, Starter, Sauce, Salad,
Bread, Dessert, Drink) · `position` int · `servings` int null (null = the meal's servings).

**pairings** ("Serve with"): `id` · `recipe_id` FK recipes CASCADE (the recipe or meal it belongs to) · `side_id` FK
recipes CASCADE null (a linked recipe; null = only an idea) · `title` str(300) · `note` str(500) (why it fits) ·
`role` str(40) · `source` str(10) `mine|ai` · `created_at`. Properties `label` (side title or title) and `is_idea`
(`side_id` is null → shown faded as "AI alternative").

**recipe_reviews** (latest AI review per recipe): `id` · `recipe_id` FK recipes CASCADE indexed · `data` text (JSON:
`verdict` good|improve, `headline`, `biggest_win`, `good_points[]`, `tip`, `notes[]` each `{id, n, title, why, impact
big|medium|polish, effort, edits[]}`) · `basis` str(40) (fingerprint of the lines it refers to) · `created_at`.

**twists**: `id` · `recipe_id` FK recipes CASCADE indexed · `title` str(300) · `angle` str(120) · `summary` text ·
`minutes_delta` int · `edits` text (JSON list) · `basis` str(40) · `variation_id` FK recipes SET NULL null (the saved
variation) · `created_at`.

**recipe_versions**: `id` · `recipe_id` FK recipes CASCADE indexed · `reason` str(200): what the change that
follows did ("Edited", "Kitchen review: …", "Twist: …", Claude's change note or "Changed from Claude", "Rolled back to
version N"; rows from before 1.8 say "Before editing" etc.) · `source` str(20) default '' (`edit` | `review` | `twist`
| `claude` | `restore`; '' = before 1.8) · `author_id` FK users SET NULL nullable · copies of `title`, `description`,
`servings`, `prep_minutes`, `cook_minutes`, `ingredients`, `instructions`, `notes`, `bread` (the content **before**
the change) · `created_at`. Added to existing databases by `NEW_COLUMNS`.

**oauth_clients**: `id` · `client_id` str(80) unique (`cl_…`) · `secret_hash` str(64) (SHA-256; empty = public
client) · `name` str(200) · `redirect_uris` text (JSON list) · `created_at`.

**oauth_codes**: `id` · `code_hash` str(64) unique · `client_id` · `user_id` FK users CASCADE · `redirect_uri` ·
`challenge` (PKCE S256) · `scope` · `expires_at` (10 min, UTC). Deleted on first use.

**api_tokens**: `id` · `token_hash` str(64) unique (SHA-256 of the token; tokens are never stored readable) · `kind`
`access|refresh|personal` · `grant` str(40) indexed (one OAuth connection = one grant `g_…`; a personal token has
its own `p_…`) · `name` (client name or token name) · `hint` (last 4 chars, personal only) · `client_id` · `scope`
(`cookbook:read` or `cookbook:read cookbook:write`) · `user_id` FK users CASCADE · `expires_at` null (UTC; access 8 h,
refresh 90 days, personal never) · `last_used_at` (updated at most every 5 min) · `created_at`.

**cookbooks**: `id` · `name` str(200) · `description` text · `color` str(20) default `#c2410c` · `created_at`.
Relationship `recipes` ordered by title.

**recipe_cookbook** (association): `recipe_id` FK CASCADE, `cookbook_id` FK CASCADE, composite PK.

**cook_logs** (cooking calendar): `id` · `recipe_id` FK recipes ON DELETE SET NULL, nullable · `title` str(300)
(used when no recipe, and filled with the recipe title when a recipe is deleted) · `cooked_on` date indexed ·
`guests` ("for whom": read and written as "Anna, Tom", stored as `served_guests` rows; the old str(500) column
`guests` is still written as `guests_text` so an older image shows the same people) · `notes` text · `rating` int null · `user_id` FK users
SET NULL · `bake` text default "" (v1.18, JSON, see 6.7a) · `photo` str(255) default "" (v1.18, crumb photo file in
uploads) · `created_at`. Property `label` = recipe title or title or "Untitled".

**recipe_shares** (v1.19, how a share link works; no row = accounts only, as in v1.11): `recipe_id` PK FK recipes
CASCADE · `public` bool (anyone with the link, no sign-in) · `show_photo` bool default true · `show_notes` bool default
false · `expires_at` datetime null · `views` int · `last_view_at` datetime null · `created_at` (when the link was made
or turned public; views count from there). Made by `create_all`, so no column migration. Property `expired`.

**meal_plan**: `id` · `day` date indexed · `meal` str(20) one of `breakfast|lunch|dinner|snack` (default dinner) ·
`recipe_id` FK recipes ON DELETE CASCADE, nullable · `note` str(300) · `servings` int null · `guests` (v1.13,
"for whom", stored like cook_logs.guests) · `cooked` bool · `leftovers` bool default false (v1.15:
eats a dish cooked on an earlier day; `note` says "Leftovers from Saturday"; skipped when adding the planner's or the
connector's meal plan to the shopping list). Property `label` = recipe title or note.

**served_guests** (v1.18, migration 0002): one row per person at the table: `id` · `cook_log_id` FK cook_logs CASCADE
or `meal_plan_id` FK meal_plan CASCADE (exactly one set, both indexed) · `position` int · `name` str(120) (first
spelling kept) · `name_key` str(120) indexed (lower case). Relationship `CookLog.served` / `MealPlan.served`
(selectin, delete-orphan). Names are split on commas, trimmed, inner spaces collapsed, duplicates dropped
(`db.split_guest_names`). Filter in SQL with `CookLog.served.any(ServedGuest.name_key == name.lower())`;
comparing `CookLog.guests` in a query raises `TypeError`.

**guests** (v1.13, owned): `id` · `name` str(120) (matched case-insensitively against the names in `guests` fields) ·
`profile` text, JSON list of `{kind: allergy|intolerance|like|dislike, label, strong: bool, words: "extra, match,
words", except: "phrases, that don't count"}` · `notes` text · `owner_id` · `created_at`. A row exists only once
something was written about the person; the guest book itself is built from the names in the logs and plans.

**shopping_items**: `id` · `name` str(300) · `quantity` float null · `unit` str(40) (canonical unit, see 6) ·
`note` str(300) (e.g. recipe names the item came from) · `checked` bool · `position` int · `created_at`.

**Owner (v1.11).** `recipes`, `cookbooks`, `cook_logs`, `meal_plan`, `shopping_items` (and `guests`, v1.13) also have `owner_id` FK users
ON DELETE CASCADE, indexed (nullable only for the migration). `recipes` also has `share_token` str(40) nullable, unique
index `ix_recipes_share_token` · `shared_by` str(120) default "" (name of the person a copy came from) ·
`shared_from_id` int nullable, indexed, no FK (the original's id, in someone else's cookbook). See 6.10.

### Database changes (Alembic, v1.18)

`init_db()` runs at every start: `create_all()` (missing tables), the pre-Alembic columns in `NEW_COLUMNS` (frozen
at v1.18), the indexes and `migrate_to_multi_user`; a database without an `alembic_version` table is stamped `0001`
(the pre-migration baseline, an empty revision), then `alembic upgrade head` runs on the same connection
(`app/migrations/`, batch mode so SQLite can alter tables). **Every schema change from v1.18 on is a migration** in
`app/migrations/versions/NNNN_what.py` (`DATA_DIR=$(mktemp -d) alembic revision -m "…"` from the repo root makes the
file; write `upgrade()` by hand). Because `create_all()` runs first, a migration that adds a table must skip
`create_table` when it already exists (`sa.inspect(op.get_bind()).has_table(...)`); data copies must be idempotent.
Keep old columns that an older image still reads for at least one release, so rolling back the image works.
Revisions: `0001` baseline · `0002` served_guests (copies the comma text from cook_logs/meal_plan).
`db.backfill_served_guests(conn)` runs after the migrations at every start (and should run after a restore): it
makes the rows for entries that only have the comma text (a pre-v1.18 backup, or entries an older image added
after a rollback). Who was at the table on an existing entry, changed while an older image ran, is not picked up.

---

## 6. Spec: business rules

### 6.1 Ingredient parsing (`app/ingredients.py`)

`parse(line) -> Parsed(quantity: float|None, unit: str, name: str, note: str)`

1. Clean: replace unicode fractions (½ ⅓ ⅔ ¼ ¾ ⅕… ⅛ ⅜ ⅝ ⅞) with `a/b`; `1½` → `1 1/2`; strip leading bullets `- * • ·`.
2. Quantity at the start: integer, decimal with `.` or `,`, fraction `1/2`, mixed `1 1/2`, or a range
   `2-3`, `2–3`, `2 to 3`, `2 bis 3` (for shopping, the **upper** bound is used).
3. Unit directly after the quantity (glued `200g` or spaced, optional trailing `.`, optional `of`), looked up
   case-insensitively in an alias table and mapped to a canonical unit:
   - metric: g, kg, mg, ml, cl, dl, l (gram/grams/gramm, liter/litre…)
   - US: tsp (teaspoon, t), tbsp (tablespoon, tbs, tbl), cup (cups, c), oz, lb (lbs, pound), pint, quart, fl oz
   - German: EL/Essl/Esslöffel → tbsp, TL/Teel/Teelöffel → tsp, Msp/Prise/Prisen → pinch,
     Pck/Päckchen/Packung/Pack → pkg, Stk/Stück/St → pc, Dose/Dosen → can, Bund → bunch,
     Zehe/Zehen → clove, Becher/Tasse/Tassen → cup, Scheibe/Scheiben → slice
   - also: pc/pcs/piece, can, bunch, clove, pinch, dash, slice
   Unknown words are part of the name, not a unit.
4. Text after the first comma becomes `note`; text in parentheses is moved to `note`.
5. `normalize_name()` for merging: lower-case, collapse spaces, simple plural folding
   (`-oes/-ches/-shes/-xes` → drop `es`; trailing `s` dropped unless `ss`; only for names > 3 chars).
6. `fmt_qty()`: integers without decimals; otherwise nearest of halves, thirds, quarters, eighths shown as
   `1 1/2`, `3/4`; else up to 2 decimals.

### 6.2 Scaling

Recipe page has `?servings=N`. If the recipe has `servings`, factor = N / servings. `scale_line()` multiplies
the leading quantity (and both ends of a range) and keeps the rest of the line as written (e.g. `2 EL Olivenöl`
→ `4 EL Olivenöl`). Header lines are untouched. Show "Quantities scaled from X to N servings".

### 6.3 Shopping list merging

`add_to_shopping(db, line, factor=1, note="")`:
- Skip header lines. Parse; multiply quantity by factor.
- Convert to base unit: kg→g ×1000, mg→g ×0.001, l→ml ×1000, dl→ml ×100, cl→ml ×10.
- Find an **unchecked** item with same `normalize_name`, same unit and same "has quantity" state. If found:
  add the quantity, append the note (recipe title) if not already present. Else insert at the end
  (`position = max+1`).
- Display: g ≥ 1000 → kg, ml ≥ 1000 → l (`display_amount()`), e.g. 900 ml + 2 l → **2.9 l milk**.
- From a recipe: checkboxes for each ingredient (all pre-checked), uses current servings.
- From the planner: all ingredients of all planned recipes in the shown week, each scaled by the entry's
  servings ÷ recipe servings. Flash "Added ingredients from N planned meals … duplicates merged".
- Manual add: textarea, one item per line (Enter submits when single-line).

### 6.4 Planner → calendar

"✓ cooked" on a planned entry sets `cooked=True` and creates a CookLog for that day (recipe or note as
title, `guests` copied from the plan entry). Recipe page "Plan this" (with an optional "For whom") adds a MealPlan
entry and redirects to that week, flashing a heads-up if it clashes with someone's profile.

### 6.5 Calendar

Month grid (weeks start Monday) using `calendar.Calendar(0).monthdatescalendar`. Days outside the month are
dimmed; today is outlined. A "Cooked for" tag bar lists every distinct name ever entered in `guests`
(split on commas) plus guest-book names. **Several people can be picked (v1.14):** each chip toggles that person in or
out (✓ on the picked ones, "Clear" resets to "Everyone"); the selection is the repeated query parameter
`?guest=Anna&guest=Tom` (one `guest=` still works; names match exactly and case-insensitively, so "Anna" doesn't match
"Annabel"). With a selection, `guests.day_states()` looks at **each day as a whole** (all its meals together): a day
where *every* picked person was served is filled dark (accent background, light text), a day where only *some* of
them were is filled light (accent-soft) and shows one small chip per picked person, filled for those served and
outlined for those missing (initials; more letters where two names would clash, e.g. Om/Op); days where something
was cooked for none of them stay in the grid, faded. A legend above the grid counts both ("All three were served ·
4 days", "Some of them · 5 days"; with one person only "Served to Anna"). The list below becomes "Served to Anna, Tom
or Lena" (meals with at least one of them). One person → link to their guest page; several → "Guest books: Anna ·
Tom · Lena". Month and year links keep the selection. E-paper: "all" days black with white entry boxes, "some" days
plain white with the black/outlined initials (no grey, no hatching). On phones (< 640 px) entries collapse and the
initials become dots. The log form has a datalist of these names. A Month | Year switch:
`?view=year&year=YYYY[&guest=…]` shows a strip of all years with the log (visits or meals per month as bars), 12 mini
months (days cooked are dotted; with a selection, days with all of them filled, days with some of them lightly
filled; each day links to its month and has the dishes, and who was missing, as tooltip) and that year's list.

### 6.6e Guest book and food warnings (`app/guests.py`)

* Names: `split_names()` (comma separated, trimmed, de-duplicated case-insensitively); `has_name()` exact match.
  `known_names()` = names in cook_logs + meal_plan + guests rows.
* `/guests/{name}`: all logs with that name (all years), grouped by year → visit (day) → dishes; "served N×" when a
  dish was served to them more than once; "with …" lists the other people; notes and stars. Favourites = rated ≥ 4 or
  served more than once; "Never served" = best-rated recipes they haven't had that don't clash with their profile.
  "Coming up" = uncooked plan entries with their name from today, with their warnings. `?view=year` = year view.
* Traits match ingredient lines (headers skipped) by word start, case-insensitive, after removing the trait's
  "doesn't count" phrases (a phrase ending in "free" also removes the next word: "gluten-free flour"). Known
  groups (`GROUPS`, by name or alias): Lactose/dairy/milk, Gluten/wheat, Eggs, Peanuts, Tree nuts/nuts, Sesame,
  Fish, Shellfish, Soy, Celery, Mustard, Sulphites, Fructose, Histamine, each with its words and exceptions
  (eggplant, nutmeg, coconut milk, peanut butter, rice flour, tamari…). Any other label matches itself, singular
  ("Mushrooms" → "mushroom"), plus its own extra words. A like or dislike whose label is the recipe's title
  matches the whole recipe; a like also matches words in the title.
* `check(recipe, guests)` → notes (guest, kind, label, strong, line, index), most serious first;
  `warnings()` keeps one per person and trait that **warns**: allergy, intolerance, strong dislike, strong like.
  `verdict()`: allergy → `no`, intolerance or strong dislike → `swap`, any like → `love`, else `ok`.
* Planner: entries show "for …" (editable inline, POST `/planner/{id}/guests`) and their warnings. "+ add" →
  GET `/planner/pick?day&meal&who&add&drop&q&recipe_id&partial`: chips for the people (drop / add / type a name),
  "This table: no lactose (Tom) · …", recipes grouped by verdict; love/ok rows add at once (POST `/planner/add` with
  `guests`), swap/no rows open the "Before you add this" check with up to 3 better fits and "Plan it anyway".
  On ≥ 760 px app.js loads it with `partial=1` into a right-hand drawer (links and GET forms inside stay in the drawer).
  Any add with a clash flashes "Heads-up for “Dish”: Tom intolerant to lactose; …".
* Recipe page: `?for=Anna,Tom`, else the next uncooked plan entry of this recipe with people → a bar ("Planned
  Sat 05 Dec, dinner · for Anna & Tom" / "Cooking for …") with the warnings, and under each affected ingredient a
  margin note with a swap from `SWAPS` (butter → olive oil, flour → gluten-free blend, egg → flax egg, a dislike →
  "Leave it out or swap it"). With AI on, "Make a version for this table" asks for a twist steered by the
  warnings. `?for=` (empty) hides it; the servings scaler keeps `for`. Panel "Check for guests" sets `for`.

### 6.6f AI meal plan for the next 5 days (`app/autoplan.py`, v1.15)

* GET `/planner/ai` shows the sheet; POST `/planner/ai` with the whole form and `do` = `save` (Update) | `plan`
  (plan / re-plan every unlocked day) | `swap:<i>` (another dish for day i) | `apply` (Put in planner) | `reset`.
  The sheet is per person, JSON in setting `ai_plan:<uid>` (see the module docstring); it starts over when its first
  day has passed and after "Put in planner". `holiday_country:<uid>` (AT default, DE, CH, "") and
  `ai_plan_home:<uid>` (people at home, default 2) are remembered.
* Days: 5 from `start` (≥ today, default tomorrow) for one meal slot (default dinner). Budget per day `quick` (30),
  `hour` (60), `any`, `skip`; defaults quick Mon–Fri, any on Sat/Sun and nationwide public holidays (Easter-based
  dates computed, e.g. AT: Neujahr, Heilige Drei Könige, Ostermontag, Staatsfeiertag, Christi Himmelfahrt,
  Pfingstmontag, Fronleichnam, Mariä Himmelfahrt, Nationalfeiertag, Allerheiligen, Mariä Empfängnis, Christtag,
  Stefanitag). A day that already has an entry in that slot is shown as "Already planned", is passed to the AI as
  fixed (for reuse) and is never written over. Guests per day: checkbox chips of `guests.known_names()` + `more_<i>`.
* Before asking, the server checks every recipe against every day with `guests.check()`: allergy/intolerance hits
  are **blocked**, dislikes and likes listed, recipes longer than the budget marked "only as leftovers" (meal
  minutes = longest part). The prompt lists each recipe (id, title, minutes, servings, tags, up to 18 ingredient
  lines), each day (holiday name, budget, guests, blocked / too long / dislikes / likes, guest notes), what was
  eaten or planned in the 7 days before, the likes weighting and the wishes. Structured output: `summary`,
  `days[{date, recipe_id, leftovers_from, why, notes[{kind love|ok|swap, text}]}]`, `shared[{what, buy, cooked,
  uses[{date, amount}]}]`, `checks[]`.
* The server re-checks each planned day: recipe exists and isn't the one being swapped away, not blocked, fits the
  budget unless it is leftovers (same recipe as an earlier, non-leftover day of the plan, ≤ 3 days before), at most
  2 days in a row. A pick that breaks a rule is replaced by a simple fallback (allowed, fits, not within 2 days,
  most liked) and "Changed N picks that broke a rule" is added to the checks. Swapping a day also re-plans the days
  eating its leftovers; locked days and other days are passed as fixed.
* Portions: people at home + that day's guests; a cooking day adds the portions of the days eating its leftovers.
  "Put in planner" writes one `meal_plan` row per planned day with servings, guests and `leftovers`.

### 6.6g Photo: paste, rotate and crop (`app/photos.py`, `static/app.js`, v1.16)

The Photo box of the recipe form (new, edit, drafts from import). Without JavaScript it is the plain file field.
With JavaScript:
- **No photo**: a dashed box "Paste a picture": Ctrl/⌘+V anywhere on the page, drop a file, or "choose a file"
  (phones, `pointer: coarse`: Paste / Choose / Camera buttons; Paste uses `navigator.clipboard.read()`, and where the
  browser doesn't allow it (plain http, Firefox) says "Long-press inside this box and choose Paste"; the box is
  `contenteditable` on phones only for that menu, typing is blocked). A text paste into a text field stays text; an
  image paste anywhere else (or with no text on the clipboard) becomes the photo. A non-picture says so.
- **A photo is saved**: the picture with "Crop & rotate", "Replace: paste / drop / choose a file" and "Remove photo".
- **Editor** (opens after a paste/drop/choose, or on "Crop & rotate"): status line ("Pasted from clipboard · 900 ×
  1200 px"), the picture on a dark stage (max 600×480; phones full width, 60 % of the screen high) with a crop frame
  (rule-of-thirds grid, corner and edge handles, drag inside to move; pointer events, works with touch), and a panel:
  Rotate Left / Right / Flip, Straighten slider −10…+10° in 0.5° steps, Crop shape chips Free / 4:3 / Square / Wide
  16:9 (a shape takes the largest crop of that shape around the current crop's centre and keeps it while dragging),
  Reset, Remove photo. "Crop & rotate" on a saved photo opens the **kept original with the last edit**.
- The chosen/pasted file goes into the form's `image` file field (DataTransfer); on submit, if anything changed,
  `image_edit` = `{"rot": 0-3, "flip": bool, "angle": deg, "crop": [x, y, w, h]}` (fractions).
- Edit order (browser canvas and server identical): quarter turns clockwise, mirror left-right, straighten about the
  centre zoomed by `max((w·cos+h·sin)/w, (w·sin+h·cos)/h)` so no empty corners show (same frame size), crop.
- Server (`apply_image`): a new file **with** `image_edit` → original stored (long side ≤ 2400 px, JPEG q88) as
  `image_original`, the edited result (≤ 1600 px) as `image`, the edit JSON in `image_edit`; old files deleted. A new
  file **without** it (no JavaScript) → as before, `image_original`/`image_edit` cleared. **No** new file but an edit →
  rendered from `image_original` (or, for a photo from before v1.16, from `image` itself, which becomes the original).
  Remove photo deletes both files. Not an image → 400 "That file doesn't look like an image." Copies (variations,
  share links, "New recipe from this version") copy only the finished photo.

### 6.6 Recipe deletion

Deletes the image file and the kept original; copies the title into its CookLogs (so the calendar keeps the name); meal-plan entries
cascade; cookbook links cascade.

### 6.6a Meals (`app/meals.py`)

- Part servings: the part's own `servings` if set (scaled by the same ratio when the meal page is viewed for a
  different number of servings), else the meal's servings (or the viewed servings), else the recipe's own.
  Ingredient lines are scaled per dish (bread dishes via the bread calculator).
- Meal meta: total = longest dish (prep + cook); hands-on = sum of prep times.
- Game plan: for each dish with times, "Start: <first step>" at −(prep + cook) and, when it has both, "Prep done;
  cooking time X from here." at −cook; sorted earliest first; final row "Serve" at 0. With a serving time
  (`?serve=HH:MM`, else `serve_at`) rows show clock times plus the relative time. Dishes without times are listed
  below the plan.
- Cook mode / kitchen display: ingredients and steps of all dishes in one list, a section header per dish
  ("1 · Main: Short ribs:"), then "Bring it together:" with the meal's steps.
- Shopping: from the meal page (checked items or `all=1`) and from the planner, every dish's scaled lines are added
  with the note "<meal> · <dish>", merged as in 6.3.
- Serve with on a meal: the meal's own pairings plus those of its Main dishes, without dishes already in the meal,
  de-duplicated; own recipes before AI ideas. Using one (`/pairings/{id}/use`): add as a new part, or swap with a
  chosen part (the replaced dish becomes a pairing of the meal; servings override is reset).
- A meal cannot contain meals or itself. Switching a meal to another type removes its parts.

### 6.6b Kitchen review and twists (`app/kitchen.py`)

- Suggestions are **line edits** on the recipe as the AI saw it: `{list: ingredients|steps, action:
  replace|insert_after|remove, index, text, why}`; `index` is the 1-based line number (headers count as lines;
  `insert_after` 0 = at the start). For bread recipes the ingredient lines are the computed dough lines and only step
  edits are allowed (ingredient edits are dropped). Edits pointing at missing lines, or with empty text (other than
  remove), are dropped; a note or twist without valid edits is dropped.
- Applying a set of edits to one list: replacements (last wins) and removals keep the original numbering, inserted
  lines follow their anchor line in order. Review notes are independent: a note that edits a line an earlier note
  already edits is dropped, so any subset of notes can be applied.
- Review verdict is forced to `good` when no remaining note is `big` or `medium`. Notes are numbered in order and
  shown under the first line they change (step notes as an un-numbered list item); replace-edits underline the
  changed words (not on ingredient lines while scaled to other servings).
- `basis` = SHA-1 (16 hex) of `[kind, ingredient lines, steps]`. A review or unsaved twist whose basis differs from
  the recipe's is never shown or applied. Whenever the lines change (edit form, applied review/twist, restore), the
  review and unsaved twists of that recipe are deleted; saved twists stay.
- Side-by-side diff: per changed line a word diff (tokens = word plus trailing space); if less than half of the new
  line is unchanged or there are more than 4 changed pieces, the whole line is shown as replaced. Left column marks
  deletions, right column insertions; the first edit of each review note carries the first sentence of its `why`.
- Update / apply: store a `recipe_versions` snapshot, write the new lines (bread keeps its formula), apply the
  twist's `minutes_delta` to cook time (or prep time if only that is set). Save as copy / variation: new recipe with
  the original's servings, times (+delta), tags, kind, bread formula and cookbooks, no photo, `variation_of_id` set,
  notes extended with "Kitchen review changes: …" or "A twist on “…”: summary".
- Edit form: a snapshot is stored only when one of the version fields actually changed.
- Rolling back: see 6.6c.
- Meals have no review or twists (their dishes do).

### 6.6c Recipe history (`app/history.py`)

- Versions are derived, not stored separately: for `recipe_versions` rows r1…rn of a recipe (by id), version 1 is
  r1's content (how the recipe started; without rows, the recipe itself), version k+1 is the content after change k,
  i.e. row k+1's content, or the recipe itself for the newest (marked *Current*). Change k's time, source, author
  and reason are row k's. Version 1 uses the recipe's `created_at` and `created_by`, "Imported from <host>" when
  `source_url` is set, else "First version". Numbers are stable because rows are only added.
- Rows from before 1.8 (no `source`) get one guessed from the reason (kitchen review / twist / Claude / restore /
  edit) and "Before …" is dropped from the text; their author is unknown ("Manual edit").
- Summary of a change (old → new content): title, serves, prep, cook, ingredient lines (line diff; a single changed
  line shows "old → new", else − / + lines), steps ("~ Step N: …", "+ Step N", "− Step N"), description, notes,
  dough settings; at most 4 lines ("and N more"). A plain "Edited" is named after its first two summary lines.
- Tracked changes: lines are diffed with `difflib.SequenceMatcher`; replaced line pairs get a word diff
  (`<del>` / `<ins>`), extra lines are whole `<del>` / `<ins>`. Applies to title, description, serves, times,
  ingredients, steps and notes.
- Show modes: `change` (previous → this version; default for the current version), `since` (this version → today;
  default for older versions), `clean` (no marks). Version 1 has no `change`, the current version no `since`.
- Roll back to version k: `recipe_change(…, "Rolled back to version k", "restore", user)` and copy the version's
  fields, so today's content becomes a row (undo = roll back again). Rolling back to the current version does nothing.
  Stale review notes and unsaved twists are dropped as with any change.
- New recipe from version k: new recipe with that version's content, the given title (default
  "<title> (version k)"), the original's tags, kind, `source_url` and cookbooks, a copy of the photo file (new name),
  `variation_of_id` = the original, `created_by` = the person. The original is not touched.
- Times are stored in UTC and shown in the container's `TZ`: "Today, 07:42", "Yesterday, 19:10", "27 Nov, 21:03",
  "3 Mar 2025".
- Meals have no history page (their dishes do).

### 6.6d Search by ingredient and quick find (`app/pantry.py`)

- Words: lower case, letters only, plural-folded with `ingredients.normalize_name` per word. A term matches an
  ingredient line when every word of the term is one of the words of the line's parsed name; a term word of 4+
  letters also matches the start of a word ("tomat" → "tomatoes"). Header lines are skipped.
- Terms come from comma/semicolon/newline separated text, de-duplicated, at most 30 (60 chars each).
- Staples: setting `pantry_staples` (comma list; empty = default: salt, black pepper, oil, olive oil, vegetable oil,
  butter, sugar, flour, water, garlic, cumin, paprika, turmeric, curry powder, chili flakes, cinnamon, oregano, thyme,
  bay leaves, baking powder, vinegar). Lines matching a staple never count as missing.
- For each recipe except meals: lines matching a "have" term → *have* (the terms, in order); else staple → ignored;
  else if the line says optional / to serve / to garnish → *optional*; else → *missing* (the full line).
  Recipes with no *have* are left out; more than 3 missing → only counted ("N more recipes … need four or more").
  Tiers: 0 missing, 1, 2–3; inside a tier: most *have* first, then fewer missing, best rating, title.
- `/pantry` remembers the list per device in cookie `cookbook_pantry` (30 days); `?have=` replaces it
  (`?have=` empty clears), `?add=` / `?remove=` change it and redirect to the clean `?have=` URL. Suggestions are
  the cookbook's ingredient names (descriptors like "fresh", "chopped", units like "thumb" dropped, staples left
  out, spelling variants merged, most used first): 8 shown, filtered as you type with JS.
- "+ N to shopping" recomputes the recipe's missing lines and adds each with `add_to_shopping(line, 1, title)`.
- Quick find (`/search.json?q=`): every query word (ILIKE-style substring) must appear in title, tags, ingredients,
  description or notes. Each hit goes in the first group that fits: *In the title* (all words in the title; shows
  3 tags), *In the ingredients* (first line containing the first word), *In the tags*, *In the description or
  notes* (snippet). At most 8 rows overall; `total` counts all. Rows: photo, title, why, total time, "cooked N
  days/weeks/months ago" (latest calendar entry). Actions: "Plan <first hit>" (→ `/recipes/{id}#plan`, which opens
  the Plan panel), "Add <q> to the shopping list" (POST `/shopping/add` via fetch), "What can I cook with <q>?"
  (→ `/pantry?add=q`). Empty query: up to 5 recently cooked recipes.

### 6.7 Bread: baker's percentages and levain (`app/bread.py`)

Spec stored as JSON in `recipes.bread`:
```json
{"flours": [{"name": "Bread flour", "pct": 90, "levain_pct": 100}, {"name": "Whole wheat flour", "pct": 10, "levain_pct": 0}],
 "others": [{"name": "Water", "pct": 70, "levain_pct": 100, "liquid": true}, {"name": "Salt", "pct": 2, "levain_pct": 0, "liquid": false}],
 "levain_pct": 20, "pieces": 2, "piece_weight": 900, "total_weight": null, "piece_name": "loaves",
 "levain_build": {"enabled": false, "starter": 1, "water": 3, "flour": 5, "starter_hydration": 100, "extra_pct": 10}}
```
Number inputs accept `,` as decimal separator and ignore `%`/`g`. Missing keys fall back to the defaults above.
Rows without a name are dropped. If `liquid` is missing, a row counts as liquid when its name contains water/wasser/
milk/milch/beer/bier/juice/saft.

Calculation (`compute(spec, pieces, piece_weight, total_weight)`; URL overrides win over the saved values):
- Total dough T = override total, else saved `total_weight`, else pieces × piece weight. Piece weight shown = T / pieces.
- Total % P = 100 + sum of `others[].pct`. Total flour F = T × 100 / P.
- Each flour: weight = F × pct / 100. Each other row: weight = F × pct / 100.
- Levain weight L = F × levain_pct / 100. Levain flour LF = L × 100 / (100 + sum of `others[].levain_pct`).
  Levain amount of a row = LF × row.levain_pct / 100 (flour rows' levain_pct are shares of the levain flour).
- Final dough = recipe − levain for every row. Hydration = sum of liquid `pct`; levain hydration = sum of liquid `levain_pct`.
- Warnings (shown above the table, never blocking): flours ≠ 100 %, levain flours ≠ 100 % (when levain > 0), any
  final-dough amount < 0 ("The levain needs more X than the whole recipe has"), build enabled but no liquid row.
- Grams are shown with one decimal (`153.5 g`; whole numbers without decimals).
- On save the standard `ingredients` text is filled with the total amounts (`614 g Flour …`, one line per row with
  weight > 0) and `servings` = pieces, so search, shopping list and scaling keep working.

Levain build (`levain_build(target, starter, water, flour, starter_hydration)`):
- parts = s + w + f; unit = target / parts; starter = s × unit, water = w × unit, flour = f × unit.
- Starter flour = starter × 100 / (100 + starter hydration); starter water = starter − starter flour.
- Levain hydration = (water + starter water) / (flour + starter flour) × 100.
- In a bread recipe with the build enabled: the first liquid row's levain % is set to that hydration and other liquid
  rows to 0 (the levain flour split is still taken from the flour rows). Build target = L × (1 + extra_pct / 100).

Worked example (Philipp's "Bread rolls" sheet): 14 × 75 g = 1050 g, water 65 % + salt 3 % + oil 3 % = 171 % → flour 614.0 g;
levain 50 % = 307.0 g at 100 % → 153.5 g flour + 153.5 g water; final dough = recipe − levain.
Levain example: 45 g at 1:3:5 → 5 g starter, 15 g water, 25 g flour; with a 100 % starter the levain holds
27.5 g flour + 17.5 g water = 63.6 % hydration; with a 60 % starter 60 % (28.1 g flour, 16.9 g water).

The JS module `Bread` in `app.js` repeats these formulas for the live preview in the editor and on `/levain`;
the server result is authoritative.

Live updates (all pages still work without JavaScript, e.g. on e-readers): buttons marked `data-js-hide`
(Calculate, Recalculate, Scale) are hidden when JS runs. `/levain` recalculates in the browser on every input and
keeps the URL in sync (`history.replaceState`). On the recipe page the scaler forms (`data-live-form`; servings for
standard recipes, pieces × piece weight for bread) re-fetch the page 250 ms after typing stops and swap the
`data-live-swap` parts (meta line, Start cooking link, bread table + shopping form, ingredient list). Cook mode
accepts `piece_weight` / `total` too, so a resized dough carries into it.

---

### 6.7a Bake log (`app/bakelog.py`, `app/routes/bakelog.py`, `_bake_log.html`, v1.18)

A bake is a CookLog of a bread recipe with `bake` = JSON `{hydration, levain, room, dough}` (numbers: %, %, °C, °C;
"74 %", "25,5" are read as numbers) and `{bulk, rise, proof, oven}` (free text ≤ 60 chars), plus `photo`. Only
`kind == "bread"` recipes show the section and accept the routes (else 400). Ledger = all the recipe's logs, newest
first; a value is *changed* when it differs (case-insensitive) from the previous log that has bake data, and both
have it. *Best so far* = the highest rating, latest of equals, only when some bake is rated lower. Prefill: hydration
and levain from the recipe's computed formula, the rest from the newest bake with data. Tip: among bakes with a
rating and a hydration, the best one (same rule); shown when its hydration differs from the recipe's by ≥ 0.05 and the
bake isn't marked `tip_kept`; lists up to 2 lower-rated bakes at other hydrations, nearest first. **Set** adds the
difference to the first liquid row named water/Wasser (else the first liquid; refused if it would go below 0 or
there is no liquid), recomputes the ingredient text and records a History version "Hydration set to N % from the bake
log" (source edit). **Keep** stores `tip_kept` = that hydration on the bake (kept while that bake's hydration stays).
Photos are stored like uploads (EXIF-rotated, ≤ 1600 px JPEG); replacing, "Remove photo", deleting the bake (here or
in the calendar) delete the file. On phones the ledger turns into one card per bake; e-paper shows it in black and
white (best bake = thick left rule). The connector's `get_cooking_log` returns a `bake` object for bakes.

---

### 6.8 Claude connector: MCP server and OAuth (`app/mcp_server.py`, `app/oauth.py`)

**Transport.** Streamable HTTP, stateless: `POST /mcp` takes one JSON-RPC 2.0 message (or a list) and answers with
`application/json` (notifications → 202, no body). No `Mcp-Session-Id`, no SSE: `GET` / `DELETE /mcp` → 405.
Methods: `initialize` (echo the client's `protocolVersion` if it is one of 2025-11-25, 2025-06-18, 2025-03-26,
2024-11-05, else the newest; capabilities `{tools: {listChanged: false}}`; `instructions` explain the data model),
`ping`, `tools/list`, `tools/call`, empty `resources/list` / `prompts/list`. Tool results are one text item with
JSON; problems the model can fix (unknown id, bread ingredients, missing cookbook) come back as `isError: true`
with a plain sentence, and the transaction is rolled back. Every write call is logged (`cookbook.mcp`).

**Auth.** Every `/mcp` request needs `Authorization: Bearer <token>` (or `?token=`). Without a valid one: 401 with
`WWW-Authenticate: Bearer resource_metadata="<base>/.well-known/oauth-protected-resource/mcp"` (+ `error="invalid_token"`
if one was sent). The session cookie is never accepted on `/mcp`. A token without `cookbook:write` lists only the
read tools and gets `isError` for write tools.

**OAuth 2.1** (the app is its own authorization server; issuer = `PUBLIC_URL` or the request's base URL):
- `/.well-known/oauth-protected-resource[/mcp]` (RFC 9728): `resource` = `<base>/mcp`, `authorization_servers` = [issuer].
- `/.well-known/oauth-authorization-server[/mcp]` (RFC 8414): endpoints below, `code` only, grants
  `authorization_code` + `refresh_token`, PKCE `S256` only, client auth `none` / `client_secret_post` / `client_secret_basic`.
- `POST /oauth/register` (alias `/register`, RFC 7591): JSON metadata; every redirect URI must be https (or http on
  localhost) on an allowed host (see `MCP_REDIRECT_HOSTS`), else 400 `invalid_redirect_uri`. Returns `client_id`
  (+ `client_secret` if a secret auth method was asked for).
- `GET /oauth/authorize` (alias `/authorize`): unknown client or unregistered `redirect_uri` → error page (never a
  redirect). Not signed in → `/login?next=<the full authorize URL, URL-encoded>`. Otherwise the consent page
  `oauth_consent.html`: "Connect <client name>?", signed-in user, an "Allow changes" checkbox (checked unless only
  `cookbook:read` was asked for), Allow / Cancel. `POST` (CSRF-checked) redirects to `redirect_uri?code=…&state=…`
  or `error=access_denied`.
- `POST /oauth/token` (alias `/token`): `authorization_code` checks code (single use, deleted even if a later check
  fails), expiry, client, `redirect_uri`, PKCE verifier; returns `access_token` (8 h), `refresh_token` (90 days),
  `scope`. `refresh_token` rotates: all tokens of the grant are replaced by a new pair.
- `POST /oauth/revoke` (RFC 7009): removes the whole grant.
- CORS `*` (with preflight) on `/mcp`, `/.well-known/*`, token/register/revoke only; these use bearer tokens, not cookies.

**Settings › Claude connector** (`#claude`): the connector URL, "Connected" list (one row per grant or personal
token: name, OAuth or "personal token …abcd", read only / read and change, last used, **disconnect**), and
"Create a personal access token" (name, "Allow changes"). A new token (`cbk_` + 43 chars) is shown once in the
page answering the POST (not via flash/session), with the `?token=` URL and the header form.

**Tools** (annotations: `readOnlyHint` for reads, `destructiveHint` only for the two remove tools):

| Tool | Does |
|---|---|
| `cookbook_overview` | counts by kind, favourites, never cooked, cookbooks with counts, tags with counts, 10 newest, 10 most cooked, open shopping items |
| `search_recipes` | `query` (every word ILIKE in title/tags/ingredients/description/notes), `ingredient`, `tag`, `cookbook`, `kind`, `favorite`, `max_total_minutes`, `sort` (title/newest/rating/most_cooked/least_recently_cooked), `limit` ≤ 200, `offset`; summaries with times cooked and last cooked |
| `get_recipe` / `get_recipes` (≤ 25) | everything: lines as written (1-based, as `edit_recipe_lines` expects), `scaled_ingredients` with `servings`, bread numbers, meal parts with scaled lines and game plan, serve-with, variations, recent cooking, URL |
| `get_recipe_history` | versions newest first with content |
| `get_cooking_log`, `get_meal_plan` (default today + 6 days; entries with `guests` and `warnings`), `get_shopping_list` | reads |
| `get_guests` | everyone in the guest book with profile; with `name`: also every meal ever served to them |
| `update_guest` | `add` {kind, label, strong, also_matches, does_not_count}, `remove_index`, `notes` |
| `create_recipe` | kind `standard` or `meal` (with `parts`), optional `variation_of`; all fields of `update_recipe` |
| `update_recipe` | only passed fields change; lists replace; `cookbooks` by existing name; bread ingredients and meal ingredients refused; `change_note` goes into the version reason "Before a change by Claude: …" |
| `edit_recipe_lines` | `edits` like the kitchen review format (`list`, `action` replace/insert_after/remove, `index`, `text`); all or nothing |
| `restore_recipe_version` | like Restore in the app |
| `create_cookbook`, `log_cooked`, `plan_meal` (`guests` → answer has `warnings`), `update_planned_meal` (cooked → calendar entry with the plan's guests; `guests` changes who it is for), `remove_planned_meal` | |
| `add_to_shopping_list`, `add_recipe_to_shopping_list`, `add_meal_plan_to_shopping_list` (uncooked entries), `update_shopping_items`, `remove_shopping_items` | same merging as the web pages |

Recipe changes use `actions.recipe_change(db, recipe, reason, source, author)` (also used by the edit form with
"Edited", "edit", the person): snapshot before, keep it as a `recipe_versions` row if the content changed, drop stale
review notes / unsaved twists. The connector passes source `claude` and the signed-in person; `get_recipe_history`
returns `changed_by` and `source` with each version.

**Login throttle.** Because the app is reachable from the internet for the connector, `/login` refuses after
10 wrong passwords per client address or 30 per username in 15 minutes (in memory).

### 6.9 Sign in with Google (`app/google.py`)

Enabled when `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET` are set; otherwise no button and `/auth/google*` → 404.
Password sign-in always stays available.

**Flow** (OpenID Connect authorization code flow, Google as identity provider):
- `GET /auth/google?next=<local path>` stores `{state, nonce, PKCE verifier, purpose, next, time}` in the session
  and redirects to `https://accounts.google.com/o/oauth2/v2/auth` with scope `openid email profile`,
  `code_challenge_method=S256`, `include_granted_scopes=true`, `prompt=select_account`. Redirect URI is
  `<PUBLIC_URL or request base URL>/auth/google/callback`.
- `GET /auth/google/callback` checks state (and that the flow is < 10 min old), exchanges the code at
  `https://oauth2.googleapis.com/token` with the client secret and verifier, and reads the ID token's claims. The
  token comes straight from Google over TLS, so its signature is not checked (OIDC Core 3.1.3.7); `iss`
  (accounts.google.com), `aud` (= client id), `exp`, `nonce` are. `email_verified` must be true.
- Who gets in: a user whose `google_sub` matches; else an address in `GOOGLE_ALLOWED_EMAILS` (`addr=username` →
  link to that existing user unless it already has another Google account; bare address or `@domain` → new user
  with username from the address' local part (made unique), display name = given name, `password_hash` "",
  admin only if there were no users yet). Anyone else depends on the setting `signup_mode` (Settings › **Who
  can join**, admins only, POST `/settings/signup` with `mode`, `ai`, `max`):
  - `closed`: "… may not sign in here", back to `/login`, nothing stored.
  - `approval` (default): a user with `status` `pending` is created (username from the address, no password,
    `ai_allowed` = setting `signup_ai`, default off) and the browser goes to `/auth/google/waiting` ("Thanks, Max.
    Your request for a cookbook is with Philipp."); the session only holds `waiting_uid`, never `uid`. Signing in
    again shows the same page; once approved the page forwards to `/auth/google` and they are in. Declined →
    "Sorry … didn't approve". At most 25 requests wait at once; beyond that new ones are turned away.
  - `open`: an `active` user is created and signed in at once ("Welcome, Max! This is your own cookbook."),
    unless `signup_max` (default 10, 0 = no limit) active people already exist; then the request waits as above.
- Admins see waiting requests in Settings › Who can join with **Approve** / **Decline** (POST
  `/settings/signup/{uid}/approve|decline|delete`; declined ones are kept under "Declined" with "Approve after all"
  and "Forget"), and a count badge on the ⚙ icon. People › "AI on / AI off" (POST `/settings/people/{uid}/ai`)
  turns AI features on or off per person. `current_user`, password login and the OAuth consent page treat a
  non-`active` user as signed out.
- `/login` with Google on: **Continue with Google** first, a note for newcomers matching the mode, and the password
  form folded under "Sign in with a username and password" (opened by `?password=1`, which a wrong password adds).
- Home with an empty cookbook (no recipes, plan or log) shows a welcome: "Your cookbook, Max" with three starts
  (from a link, write one, from a photo; the photo card says "Ask Philipp to turn on AI features" when AI is off
  for that person).
- `next` survives the round trip, so the Claude connector's `/oauth/authorize` → `/login?next=…` → Google →
  consent page works unchanged.
- **Linking:** Settings › Your account: "Link Google account" (POST `/settings/google/link`, purpose `link`; any
  Google account, not limited by the allow list; refused if it is linked to someone else). "Unlink" (POST
  `/settings/google/unlink`) only when the person has a password. People without a password can set one there
  without entering a current one.
- The People list shows each person's linked Google address. `/setup` shows "Set up with Google" when
  `GOOGLE_ALLOWED_EMAILS` is set.

**Ready for more Google scopes.** `google.start(request, purpose, next, scopes=[…], offline=True)` asks for extra
scopes with incremental authorization (`access_type=offline`, `prompt=consent`) and the callback saves the granted
scopes and any refresh token on the user. A future shopping-list sync with Google Tasks would call it with
`google.TASKS_SCOPE` (`https://www.googleapis.com/auth/tasks`) from a "Connect Google Tasks" button and use
`users.google_refresh_token`; sign-in itself never asks for more than `openid email profile`.

### 6.10 Per-person cookbooks and sharing (`app/db.py`, `app/routes/sharing.py`)

- **Scoping is enforced in the database layer, not per query.** `bind_owner(db, uid)` binds a session to a person
  (`current_user()` does it for every page, `mcp_server.call_tool` for the token's owner, `/kitchen` for the display
  link's owner). A `do_orm_execute` listener adds `with_loader_criteria(M, M.owner_id == uid)` for every owned model
  to every ORM SELECT, so `db.get()`, joins, aggregates and lazy loads only see that person's rows; an unbound
  session sees no owned rows. A `before_flush` listener gives new owned rows the bound owner and raises
  `OwnershipError` (rendered as 404; an MCP tool error "That id is not in your cookbook") if a write touches
  someone else's row, or if any row points at a recipe that is not the owner's (`RECIPE_REFS`: plan/log
  `recipe_id`, meal parts, pairings, reviews, twists, versions, `variation_of_id`). Child rows of recipes (parts,
  pairings, twists…) are looked up through their recipe (`my_pairing`, `twist_or_404`); recipe ids from forms are
  checked with `my_recipe_id`.
- Explicit reads across cookbooks: `SessionLocal(info={"all_owners": True})` (read-only; flushing raises) or
  `.execution_options(all_owners=True)` on one statement. Used only by share links and the admin's people list.
- **Migration** (`migrate_to_multi_user`, every start, no-op once done): rows with `owner_id IS NULL` go to the
  first admin (lowest id), and the old global `pantry_staples` / `kiosk_token` settings become that admin's, so
  the existing display link keeps working.
- New people (admin adds them, or Google auto-creates them) start with an empty cookbook. Removing a person deletes
  their cookbook (DB cascade), their per-person settings and their photos; the confirm shows how many recipes.
- AI key/model stay global (admin). The kitchen display link is per person (any person can create theirs).
- **Share links**: `share_token = token_urlsafe(16)`. `/s/<token>` needs sign-in (login redirect keeps `next`);
  the owner sees a preview ("This is how others see…"); others see the read-only recipe (meal: each dish as a
  chapter; bread: the dough table) and Save (or "open your copy" / "Save another copy" if they have one, found by
  `shared_from_id`). `copy_recipe` copies content fields, tags, source URL, kind, bread spec, serve time and the photo
  (new file); not rating, favourite, cookbooks, history, pairings, reviews or twists. Meals copy their dishes too.
- **Public links (v1.19)**: the Share panel asks "Who can open the link": *People with an account here* (above) or
  *Anyone with the link*, plus Show the photo, Show my notes (off by default) and Link works until I stop it / 7 /
  30 days (an expired link 404s for everyone; re-saving with "until I stop it" revives it). A public link renders
  `shared_card.html` for everyone (no app menus, `hide_nav`): a recipe card with `?servings=N` − / + links (bread:
  pieces; meals: all dishes), tap-to-tick ingredients (JS only, nothing saved), Print card, and Save to my cookbook
  (signed in: the save form; otherwise a link to `/login?next=/s/<token>`). Copies saved from a public link leave the
  notes out when the owner hides them. Responses carry `X-Robots-Tag: noindex, nofollow`, `Referrer-Policy:
  no-referrer`, `Cache-Control: private, no-store`, and Open Graph tags (title, description, photo if shown) for chat
  previews. Visits by anyone but the owner count as views (not − / + taps); the panel shows "Opened N times since …".
  Stop sharing clears the token and the `recipe_shares` row. Visitors only reach it if the app is reachable from the
  internet (`PUBLIC_URL`, see TRUENAS.md); the link uses `PUBLIC_URL` when set.

### 6.11 Backup and restore (`app/backup.py`, `app/routes/backup.py`, v1.17)

- **Format.** One zip named `cookbook-backup-YYYYMMDD-HHMMSS-<kind>.zip` (kind: `manual`, `nightly`,
  `before-restore`, `uploaded`): `manifest.json` (`format: "cookbook-backup"`, `format_version: 1`, `app_version`,
  `build`, `created_at` local ISO, `kind`, `by` username, `database` dialect, `tables` {name: rows}, `photos`,
  `photo_bytes`), `db/<table>.json` (list of row dicts; date/datetime as ISO text) for **every table in
  `Base.metadata.sorted_tables`** (so new tables are included without a list), and `uploads/<file>` for every file
  in `UPLOAD_DIR` (stored, not deflated). Rows are read in one transaction. Written to a `.tmp-*` file in
  `BACKUP_DIR`, then renamed. Works the same on SQLite and Postgres, so it also moves an install between them.
- **Restore** (admin, from a kept backup): check the manifest (unknown format / newer `format_version` / no users →
  refused with a clear message, nothing changed) and the member names (only `manifest.json`, `db/<name>.json`,
  `uploads/<name>` with `[A-Za-z0-9._-]` names); make a `before-restore` backup; then in one transaction delete
  all tables (reverse dependency order) and insert the backup's rows (dependency order, 500 per batch, values cast
  by the current column type). Columns missing in the backup get their defaults; columns and tables this version
  doesn't have are skipped. Self-references (`recipes.variation_of_id`) are inserted as NULL and set afterwards,
  keeping `updated_at`. On Postgres every serial sequence is moved past the highest id. Then the uploads folder is
  made to match (files not in the backup deleted, the backup's written). The session is cleared and the admin sees
  the login page with "The backup was restored. Sign in again…" naming the safety backup.
- **Upload**: an uploaded file is copied into `BACKUP_DIR` as `…-uploaded.zip` (named by its manifest date; the same
  file twice is kept once), checked, then the restore confirm page opens. Invalid files are deleted again.
- **Confirm page** (`/settings/backups/<name>/restore`): date, kind, who, app version; a table "In the backup / Now"
  for recipes, people, calendar entries, planned meals, shopping items, saved versions, photos; what happens; the
  person types `RESTORE` (case-insensitive) and presses "Replace everything with this backup".
- **Nightly**: settings `backup_nightly` (on/off, default on), `backup_hour` (0-23, default 3, container `TZ`),
  `backup_keep` (1-365, default 14). A daemon thread (started in the FastAPI lifespan) checks every 5 minutes; a
  nightly backup is due once the hour has come and no `-nightly.zip` has today's date. Afterwards only the newest
  `backup_keep` nightly backups are kept; others stay until deleted. Nothing runs before the first account exists.
  Errors are logged and retried next round. One backup or restore at a time (lock).
- **Settings → Backup and restore** (admin only): explanation incl. `BACKUP_DIR`; "Back up now"; nightly form; list
  of backups (date, kind, by, size, counts, app version; Download, Restore…, delete behind a confirm); "Restore from
  a backup file" upload. Non-admins see only "Export your recipes" (`/export.json`).
- Backups contain password hashes, the Anthropic key, Google refresh tokens and connector grants: only admins can
  list, download or restore them, and names are matched against the pattern (no paths).

## 7. Spec: AI integration (`app/ai.py`)

- Key and model: env var wins, else Settings table, else model `claude-opus-5-5`.
- Client: `anthropic.Anthropic(api_key=..., timeout=180, max_retries=2)`. Calls run in a thread pool
  (`run_in_threadpool`) so the server stays responsive.
- Request: `client.beta.messages.create(model, max_tokens=16000, system=SYSTEM, messages=[user content],
  output_config={"format": {"type": "json_schema", "schema": RECIPE_SCHEMA}},
  betas=["server-side-fallback-2026-07-01"], fallbacks="default")`. If that returns a 400 mentioning
  "fallback", retry the same request with `client.messages.create(**params)` without betas/fallbacks.
  No `thinking` or sampling parameters.
- `RECIPE_SCHEMA` (all required, `additionalProperties: false`): `found` bool, `title` str, `description` str,
  `servings` int|null, `prep_minutes` int|null, `cook_minutes` int|null, `ingredients` str[],
  `instructions` str[], `notes` str, `tags` str[].
- System prompt (verbatim):
  > You transcribe recipes for a personal cookbook app. Copy the recipe faithfully in its original language;
  > do not translate, invent, or embellish. Rules:
  > - ingredients: one entry per ingredient, formatted 'quantity unit name, preparation' (e.g. '200 g flour',
  >   '2 eggs, beaten'). If the recipe groups ingredients, add the group name as its own entry ending with a
  >   colon (e.g. 'For the sauce:').
  > - instructions: one entry per step, without leading step numbers.
  > - servings / times: numbers only, null if not stated. Times in minutes.
  > - notes: tips, variations, or storage hints that appear in the source; otherwise empty.
  > - tags: up to 5 short tags (cuisine, course, main ingredient), in the recipe's language.
  > - If several photos are given they are pages of the same recipe, in order.
  > - If you cannot find a recipe, set found to false and leave other fields empty.
- Photos: max 6, total ≤ 60 MB. Each is EXIF-rotated, converted to RGB, downscaled to ≤ 1568 px long edge,
  JPEG q88, sent as base64 `image` blocks. With several photos, a text block "Photo i:" precedes each.
  Final text block: "Transcribe the recipe in this photo." / "…in these photos." plus optional
  "Note from the user: …".
- Page text (URL fallback): visible text of the page (scripts/styles/nav/header/footer removed, max 60 000 chars)
  wrapped in `<page>…</page>` with "Extract the recipe from this web page text (source: URL)."
- Serve-with ideas (`suggest_pairings`): same request pattern with schema `{ideas: [{title, note, role}]}` (role enum
  without Main), max_tokens 2000; the prompt gives the meal/dish context (title, description, dishes with roles, steps
  that mention °C) and the ideas already listed, and asks for 3. Saved as pairings with `source=ai`, `side_id` null.
- Draft from an idea (`draft_recipe`): RECIPE_SCHEMA with a system prompt that **writes** a complete recipe in the
  language of the dish name (metric units, °C, times; one timing tip in notes; `found` always true) for the idea's
  title and note, the meal context and the meal's servings. Without an API key or on an error, the form opens with
  only the title/note and a hint.
- Kitchen review (`review_recipe`): same request pattern, max_tokens 6000, schema `{verdict good|improve, headline,
  biggest_win, good_points[], tip, notes[{title, why, impact big|medium|polish, effort, edits[{list, action, index,
  text}]}]}`. The user text is the recipe with numbered lines (`Title`, `Description`, `Info: serves/prep/cook`,
  `Tags`, `I1. …`, `S1. …`, cook's notes; for bread a line saying to edit steps only). The system prompt asks for an
  experienced recipe editor and test cook who finds the few low-effort changes that make the dish noticeably better
  (technique, order, seasoning and acid, texture, right cut/ingredient, timing, missing quantities), is honest (verdict
  good and no notes if it is already good; never invent problems or suggest changes that only make it different),
  keeps the dish's character, gives at most 5 notes ranked by impact for effort, makes notes independent (no two
  notes edit the same line), and explains the edit format (see 6.6b), metric units, the recipe's language.
- Twists (`suggest_twists`): max_tokens 8000, schema `{twists[{title, angle, summary, minutes_delta, edits[{…, why}]}]}`;
  the prompt asks for 4 twists that change only a few lines, keep the dish recognisable, use easy-to-get ingredients,
  differ from each other unless the cook steers them ("The cook's wish: …"), and do not repeat the listed existing
  twists and variations.
- Response handling: `stop_reason == "refusal"` → "The AI declined…"; `max_tokens` → "too long"; parse the
  text blocks as JSON; `found == false` → "No recipe could be found". Map SDK errors to friendly messages:
  AuthenticationError (key rejected), NotFoundError (model not found), RateLimitError, other APIStatusError,
  APIConnectionError (no internet). All shown as a red flash on the import page.

---

## 8. Spec: URL import (`app/importer.py`)

1. Require `http(s)://`. GET with a browser-like User-Agent, `Accept-Language: en,de;q=0.8`, follow redirects,
   20 s timeout.
2. `recipe_scrapers.scrape_html(html, org_url=url, supported_only=False)`; read title, description, yields,
   prep/cook/total time, ingredient groups (group purpose becomes a `Purpose:` header line), ingredients,
   instructions_list, category + keywords as tags (max 12), image. Each getter wrapped in try/except.
3. If that fails or yields no title + (ingredients or steps): own JSON-LD parser. Scan all
   `<script type="application/ld+json">`, find a node with `@type` Recipe (also inside `@graph`, `mainEntity`,
   `itemListElement`, lists). ISO-8601 durations (`PT1H30M`) → minutes. `recipeInstructions` may be a string,
   HowToStep list, or HowToSection (section name becomes a header line). HTML entities and tags stripped.
4. If still nothing and the user ticked "Let AI read the page" and a key exists → AI page-text extraction.
5. Download the image (≤ 15 MB) and store it like an upload. Render the edit form pre-filled with the draft,
   an info note, and hidden `image_existing` so the photo is attached on save.

---

## 9. Spec: routes (`app/routes/`)

All pages except `/setup`, `/login`, `/healthz`, `/static`, `/media` require login; unauthenticated
requests redirect to `/setup` if there are no users yet, else to `/login?next=<path>`. Every POST form
carries a hidden `csrf` field (or `x-csrf-token` header for fetch) checked against the session token;
mismatch → 400 "Your session expired…". After POST: 303 redirect (PRG) with a flash message stored in the
session. Errors render `error.html` with code and friendly text.

| Method & path | Purpose |
|---|---|
| GET `/healthz` | `{"ok": true}` (Docker healthcheck) |
| GET/POST `/setup` | create first user (admin); only while no users exist; password ≥ 8 chars |
| GET/POST `/login`, POST `/logout` | sign in/out; `next` must be a local path |
| GET `/auth/google?next=`, GET `/auth/google/callback`, POST `/settings/google/link`, POST `/settings/google/unlink` | Sign in with Google and linking (6.9) |
| GET `/` | home: counts (recipes, cookbooks, unchecked shopping items), next 7 days of plan, 8 newest recipes, 6 latest calendar entries |
| GET `/pantry?have=a, b&add=x&remove=y` | "What can I cook?" (6.6d); POST `/pantry/shopping` (`rid`, `have`) puts that recipe's missing lines on the shopping list; POST `/settings/pantry` (`staples`, or `reset`) |
| GET `/search.json?q=` | quick find results as JSON (6.6d) |
| GET `/recipes` | list ("By name / By ingredient" switch next to the title); query `q` (ILIKE on title/tags/ingredients/description), `tag`, `fav`, `kind=bread|meal`, `sort` = title/new/rating; tag bar with "Meals" and "Breads"; meal cards show "Meal · n dishes" |
| GET/POST `/recipes/new` | manual form (`?cookbook=ID` preselects, `?kind=bread` opens the bread editor, `?kind=meal` the meal editor; `?meal=ID&role=Side` writes a dish for a meal, the form then has "After saving: add as <role> / replace <dish> / only keep as alternative" and "Also suggest it with <main>") |
| GET `/recipes/{id}` | detail; `?servings=N` scaling; for bread `?servings=<pieces>&piece_weight=G` or `?total=G` resizes the dough; meals render `meal.html` (`?serve=HH:MM` sets the game plan's serving time) |
| POST `/recipes/{id}/pairings/add` (`side_id`, `role`), `/recipes/{id}/pairings/suggest` (AI) | Serve with: add one of your recipes / ask the AI for ideas |
| POST `/pairings/{id}/delete` (`back`), `/pairings/{id}/use` (`meal_id`, optional `part_id` to swap), `/pairings/{id}/draft` (`meal_id`) | remove/dismiss; put into a meal; AI-draft a recipe from an idea (returns the pre-filled form) |
| POST `/recipes/{id}/review`, `/recipes/{id}/review/clear` | ask the AI for a kitchen review (replaces the previous one) / close it |
| GET `/recipes/{id}/review/preview?note=1&note=2`; POST `/recipes/{id}/review/apply` (`note`…, `mode=update|copy`) | side-by-side preview of the chosen notes; apply them to the recipe or save as "(improved)" copy |
| POST `/recipes/{id}/twists` (`steer`) | ask the AI for 4 twists |
| GET `/twists/{id}`; POST `/twists/{id}/save`, `/apply`, `/delete` | side-by-side preview; save as variation; apply to the recipe; discard |
| GET `/recipes/{id}/history?v=N&show=change|since|clean` | History page (default: the version before the current one) |
| POST `/recipes/{id}/history/{n}` (`action=rollback|copy`, `title`) | roll back to version n, or create a new recipe from it |
| GET `/levain?target=45&s=1&w=3&f=5&h=100` | stand-alone levain calculator (works without JS, live with JS) |
| GET/POST `/recipes/{id}/edit` | edit; image upload / paste / crop+rotate (`image_edit`) / remove / keep |
| POST `/recipes/{id}/delete`, `/favorite`, `/cookbooks`, `/shopping`, `/cooked`, `/plan` | actions from the detail page |
| GET `/recipes/{id}?bake={log_id}`; POST `/recipes/{id}/bakes` (+`log_id` to change), `/recipes/{id}/bakes/{log_id}/delete`, `/recipes/{id}/bakes/{log_id}/hydration` (`action=set|keep`) | bake log of a bread (v1.18) |
| GET `/import?tab=photo|url` | import page |
| POST `/import/url`, `/import/photo` | return the pre-filled recipe form (not saved yet) |
| GET `/cookbooks`, POST `/cookbooks/new` | list + create |
| GET `/cookbooks/{id}`; POST `…/edit`, `…/add`, `…/remove/{rid}`, `…/delete` | cookbook page and actions |
| GET `/calendar?month=YYYY-MM&guest=Name[&guest=Name…]`, `/calendar?view=year&year=YYYY&guest=Name[&guest=…]`; POST `/calendar/new`, `/calendar/{id}/delete` | cooking calendar |
| GET `/guests`, `/guests/{name}[?view=year&year=]`; POST `/guests/new`, `/guests/{name}/traits`, `/guests/{name}/traits/{i}/delete`, `/guests/{name}/notes` | guest book (6.6e) |
| GET `/planner?week=YYYY-MM-DD`, `/planner/pick`; POST `/planner/add` (+`guests`), `/{id}/delete`, `/{id}/move`, `/{id}/cooked`, `/{id}/guests`, `/planner/shopping` | meal planner |
| GET/POST `/planner/ai` | AI meal plan sheet (6.6f) |
| GET `/shopping`, `/shopping.txt`; POST `/shopping/add`, `/{id}/toggle` (JSON if `x-requested-with: fetch`), `/{id}/delete`, `/shopping/clear` (`what=all` clears everything, else checked only) | shopping list |
| GET `/settings`; POST `/settings/ai` (admin), `/settings/password`, `/settings/users/new` (admin), `/settings/users/{id}/delete` (admin, not self) | settings |
| GET `/export.json` | download your recipes as JSON |
| POST `/settings/backups/new`, `/settings/backups/nightly` (`enabled`, `hour`, `keep`), `/settings/backups/upload` (`file`), `/settings/backups/{name}/delete`; GET `/settings/backups/{name}/download`; GET/POST `/settings/backups/{name}/restore` (`confirm=RESTORE`) | backup and restore (admin, 6.11) |
| POST `/settings/tokens/new` (`name`, `write`), `/settings/tokens/{grant}/revoke` | personal access tokens / disconnect an app (own only) |
| POST `/mcp`; GET/DELETE `/mcp` → 405 | Claude connector (6.8) |
| GET `/.well-known/oauth-protected-resource[/mcp]`, `/.well-known/oauth-authorization-server[/mcp]`; POST `/oauth/register`; GET/POST `/oauth/authorize`; POST `/oauth/token`, `/oauth/revoke` | OAuth for the connector (6.8) |
| GET `/display/{standard|tablet|epaper}?next=/path` | set the per-device display mode cookie, redirect back |
| GET `/recipes/{id}/cook?step=N&servings=S` (bread also `&piece_weight=G` or `&total=G`) | cook mode (step 0 = ingredients, 1..n = steps; out-of-range steps are clamped) |
| GET `/kitchen?token=T&display=tablet|epaper&refresh=900&days=3` | kitchen display; allowed when signed in or with a valid token; invalid token → 403; no token and not signed in → login |
| POST `/settings/kiosk` | create a new display link token for yourself (`action=revoke` turns it off); the link shows its owner's meals and list |
| POST `/recipes/{id}/share` (`action=create|settings|stop`, `who=accounts|anyone`, `show_photo`, `show_notes`, `expires=|7|30|keep`) | create the share link (keeps an existing one) / change who can open it and its options / stop sharing |
| GET `/s/{token}?servings=N`, POST `/s/{token}/save` | shared recipe (accounts-only links need sign-in; public links open for anyone as a recipe card) / save a copy in your own cookbook (6.10) |
| `/static/*`, `/media/*` | static files and uploaded images (`DATA_DIR/uploads`) |

Uploaded/imported images: EXIF-rotated, RGB, max 1600 px, saved as `<uuid4hex>.jpg` (JPEG q85). Never accept
`/` or `..` in stored file names.

Passwords: `hashlib.scrypt` (n=2^14, r=8, p=1, 16-byte salt, dklen 32), stored as `scrypt$<salt hex>$<hash hex>`,
compared with `hmac.compare_digest`.

---

## 10. Spec: UI and design

**Design brief: modern, simple, beautiful and minimalistic, almost like a book.** The app should feel like a
well-set printed cookbook rather than a dashboard: warm paper, ink-black serif text, hairline rules instead of
boxes and shadows, small-caps labels, generous white space, one restrained accent colour.

**Typography** (fonts are bundled in `app/static/fonts/`, no external requests, SIL OFL licences included):
- Reading text and headings: **Newsreader** (variable, optical sizes, upright + italic), body 18 px,
  line-height 1.6, old-style numerals (`font-feature-settings: "onum"`). Headings weight 500, slight negative
  tracking; page titles `clamp(2rem, 4.2vw, 3rem)`, recipe titles up to 3.6 rem.
- Controls and labels: **Inter** (variable) at small sizes. Labels, nav, meta and section kickers are
  UPPERCASE, letter-spacing .09–.1 em, ~.72–.8 rem ("small caps" look).
- Descriptions and notes in italic serif. Brand "Cookbook" in italic serif next to a small icon.

**Colour tokens** (CSS custom properties on `:root`, dark variant via `prefers-color-scheme`):
paper `--bg #f7f3ec`, leaf `--surface #fcfaf6`, `--surface2 #efe8dc`, ink `--text #1f1a16`,
`--muted #7a6e62`, hairline `--line #e0d6c7`, accent deep terracotta `--accent #9a3412`
(dark: bg `#171411`, text `#ece4d8`, accent `#e08a5f`). `--radius 6px`, no shadows.

**Components:**
- Top bar = running head: paper background, 1 px bottom rule, nav centred as uppercase text links, active item
  underlined in the accent colour; "+ Add recipe" as an outlined button; ⚙ settings icon.
- Buttons: rectangular (6 px radius), transparent with hairline border; primary = solid ink, turns accent on hover.
- Section heads: serif heading + small uppercase link on the right, 1 px rule underneath.
- Home: greeting, three numbers in a ruled row (serif figures, small-caps captions), ruled lists for
  the next 7 days and recently cooked, recipe grid.
- Recipe cards: portrait 4:5 photo "plate" (or italic initial on tinted paper), serif title caption, small meta
  line; no card box; title underlines on hover. Grid `minmax(230px,1fr)`, 2 columns on phones.
- Recipe page = cookbook page: full-width 16:9 photo, then centred: cookbook name as kicker, large serif title,
  italic description, meta row between two rules with vertical separators, tags, actions (Start cooking,
  Edit, Favourite, Print). Below: two columns (ingredients 1fr / method 2fr; one column under 760 px), each
  opened by a 2 px ink rule and an uppercase heading; ingredients ruled with hairlines and italic section
  headers; steps numbered with large accent serif numerals; notes as italic text with an accent left rule.
  Secondary actions (I cooked this, Plan this, Cookbooks, History, Delete) are a ruled accordion with +/–.
- Cookbooks: book-like tiles with a coloured spine, title set at the bottom. Cookbook page: centred title with a
  short colour bar above.
- Calendar and planner: ruled ledger grids (shared 1 px lines, no gaps); today marked by a 2 px accent line on
  top and a lighter leaf background; entries are plain text with an accent left rule (calendar) or dotted rules
  (planner).
- Shopping list: ruled notepad (2 px ink rule on top, hairlines between items), round tick buttons that fill
  with ink when checked, amounts in small bold sans.
- Forms: hairline inputs on the lighter leaf colour, serif textareas for recipe text, dashed photo drop zone.
- Flash messages: text with a 2 px coloured left rule, no box.
- Print stylesheet hides navigation and panels.
- `app.js`: print button, busy spinner, photo previews, list filter, auto-growing textarea, fetch-based
  shopping toggle (falls back to normal submit), cook-mode swipe/keys/wake lock, quick find palette, pantry
  suggestions as you type, opening a `<details>` panel named in the URL hash. No dialogs/alerts.
- Quick find: search box in the top bar ("⌕ Search recipes  /", icon only under 900 px; without JS it links to
  `/recipes`). Opens a centred 680 px panel over a dimmed page: big serif input, small-caps group labels, rows
  with a 44 px photo, serif title with the words marked (accent-soft underline), sans "why" line and time / last
  cooked on the right; the selected row has an accent left rule. Footer: key hints and "See all N results →"
  (`/recipes?q=`). E-paper: 3 px black frame, no photos, marks are bold underlines.
- What can I cook?: kicker "Recipes · search by ingredient", title, "By name / By ingredient" switch; "I have"
  chips (ink filled, × removes), an underlined serif input, "Add" suggestion chips, the staples line (first 6 +
  "and N more"). Results in ruled tiers (small-caps heading, italic "— you have everything"): 96×72 photo, serif
  title, meta, "✓ have" in green and "need …" in bold accent; actions on the right (Cook now / + N to shopping,
  Open), below the text on phones (64 px photos). The last tier is slightly faded. E-paper: no photos, black text,
  missing items underlined.

The CSS is one file: base styles, then component styles, then mode layers (`.mode-tablet`, `.mode-epaper`),
then the "book design layer", then e-paper/tablet overrides that must win over it.

### 10.1 Display modes (tablet and e-paper)

- Mode is **per device**, stored in cookie `cookbook_display` (`standard` | `tablet` | `epaper`, 5 years,
  SameSite=Lax), set via `/display/{mode}`. A `?display=` query parameter overrides it for one request (used by
  the kitchen display link). Unknown values fall back to `standard`. `render()` passes `mode` to every template;
  `base.html` puts `class="mode-{{ mode }}"` on `<body>`. All mode styling is CSS scoped under
  `.mode-tablet` / `.mode-epaper`; templates differ only where noted.
- Build line: the same footer shows, right-aligned (below on phones), which build is running as a quiet colophon in
  small italic serif, muted: "Cookbook 1.18 · Build 43 · 3f9c2ab · 1 Dec 2026" (`APP_VERSION` in `config.py`, CI run
  number, short commit, build date; hover shows the full UTC time and commit). Without build args: "Cookbook 1.18 ·
  local build". E-paper: upright, full black. Not shown in cook mode or when signed out.
- Switching: a small footer on every signed-in page ("Display: Standard · Tablet · E-paper") and a card picker
  in Settings → "Display mode for this device".
- **Tablet:** base font 18 px; buttons ≥ 48 px high, inputs larger, checkboxes 1.6 rem; nav items larger;
  shopping ticks 2.4 rem; at ≥ 900 px width the recipe ingredients card is `position: sticky` next to the
  steps; planner wraps to 260 px cards below 1100 px; cook-mode buttons ≥ 64 px. `apple-mobile-web-app-capable`
  meta so it can be added to the iPad home screen.
- **E-paper:** override the colour tokens on `body.mode-epaper` to pure black/white (wins over dark mode);
  font 20 px; remove all `box-shadow`, transitions, animations and backdrop filters; underline links;
  non-sticky top bar with a 3 px black rule; active nav and primary buttons are solid black with white text;
  2 px black borders on cards, panels, calendar days, planner days, inputs, tags; recipe photos hidden
  (list thumbnails and the recipe hero) because photos ghost on e-ink; today outlined 4 px; no spinner;
  dimmed states use dotted borders instead of opacity. Theme colour meta becomes white.

### 10.2 Cook mode (`cook.html`)

Full-screen page without the top bar/footer (`hide_nav`). Top: "✕ Close" (back to recipe), title,
"Ingredients" or "Step n of m". Step 0 lists the (scaled) ingredients in two columns with headers. Steps 1..m
show the step text very large (`clamp(1.4rem, 3.2vw, 2.4rem)`) with a round step number and the section name
if the step follows an instruction header line. In tablet mode the ingredient list is shown beside the step.
Bottom bar: "‹ Ingredients/Back", progress dots, "Start/Next ›", and on the last step "Done ✓" linking to
`/recipes/{id}#cooked` (opens the "I cooked this" panel). Navigation is plain links (works on e-readers);
`app.js` adds swipe (> 60 px horizontal), arrow/space/PageUp/PageDown keys and `navigator.wakeLock.request("screen")`
(re-requested on visibility change, silently ignored if unsupported). "Start cooking" button on the recipe page
passes the chosen servings. In the kitchen display, signed-in users get links straight into cook mode.

Two views, `?view=page|steps` (default: `page` in e-paper mode, `steps` otherwise; a "Whole recipe" / "One step at
a time" button in the top bar switches, keeping the size parameters; in e-paper mode the step links carry
`&view=steps`). **Page view** (`.cook.cookwide`, no max width): one `.cookpage` element with CSS multi-column
layout `columns: 16em; column-gap: 2.2em`, font size `clamp(1.05rem, .5rem + .8vw + .35vh, 1.6rem)`, so the
number of columns and the type size follow the screen. Content in order: Ingredients (bread: levain and final
dough lists), "Build the levain" (bread with a levain build: starter/water/flour grams and ratio), Method
(numbered, instruction headers kept), Notes. Headings avoid column breaks after them; list items never split.
Bottom bar: "‹ Recipe" and "Done ✓".

### 10.3 Kitchen display (`kitchen.html`)

No top bar. Header: weekday and date, "Updated HH:MM". Two columns (one on narrow screens): "Meals" for today,
tomorrow and the following day(s) (`days`, 1–7, default 3) with meal labels and struck-through cooked entries,
and "Shopping list (n)" as two-column ☐ checklist with amounts, then the last 3 calendar entries (6 on e-paper).
Days sit in a `.kdays` grid (`repeat(auto-fill, minmax(15rem, 1fr))`). E-paper: `days` defaults to 7 and CSS hides
what doesn't fit (≤ 700 px wide or tall: 3 days; 701–1199 px wide: 5; wider: 7), the page uses the full width
(meals 2fr, lists 1fr). Below, "Cooking today: <recipe>" shows the first uncooked recipe planned for today
(dinner preferred), scaled to the planned servings (bread: computed totals), ingredients and numbered method
in `columns: 16em`; hidden on screens ≤ 700 px wide or tall. `<meta
http-equiv="refresh">` every `refresh` seconds (default 900, minimum 60, 0 = off). Settings shows ready-made
tablet and e-paper links, "Open", "New link" (rotates the token) and "Turn off".

---

## 11. Spec: Docker and TrueNAS deployment

### Dockerfile

```dockerfile
FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 DATA_DIR=/data PUID=568 PGID=568
WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt
COPY app ./app
ARG BUILD_NUMBER="" BUILD_SHA="" BUILD_DATE=""
ENV BUILD_NUMBER=$BUILD_NUMBER BUILD_SHA=$BUILD_SHA BUILD_DATE=$BUILD_DATE
COPY docker/entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh && mkdir -p /data
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=4)" || exit 1
ENTRYPOINT ["/entrypoint.sh"]
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*"]
```

### docker/entrypoint.sh

Starts as root, creates `$DATA_DIR/uploads`, chowns `$DATA_DIR`, `uploads` and anything up to depth 2 not owned
by `PUID` to `PUID:PGID`, then `exec setpriv --reuid=$PUID --regid=$PGID --clear-groups "$@"`. If not root,
just `exec "$@"`.

### docker-compose.yml (generic host)

Project name `cookbook`. Service `db`: `postgres:17-alpine`, env `POSTGRES_DB=cookbook`, `POSTGRES_USER=cookbook`,
`POSTGRES_PASSWORD=${POSTGRES_PASSWORD:?…}`, volume `./data/postgres:/var/lib/postgresql/data`, healthcheck
`pg_isready -U cookbook -d cookbook` every 10 s. Service `app`: `build: .`, `image: cookbook:local`,
`depends_on: db: condition: service_healthy`, env `DATABASE_URL=postgresql+psycopg://cookbook:${POSTGRES_PASSWORD}@db:5432/cookbook`,
`ANTHROPIC_API_KEY`, `AI_MODEL`, `TZ`, `SECURE_COOKIES` from `.env`, volume `./data/app:/data`, port
`${COOKBOOK_PORT:-8080}:8000`. Both `restart: unless-stopped`.

`.env.example`: `POSTGRES_PASSWORD` (letters and digits only, e.g. `openssl rand -hex 24`), `COOKBOOK_PORT=8080`,
`ANTHROPIC_API_KEY=`, `AI_MODEL=`, `TZ=Europe/Berlin`, `SECURE_COOKIES=false`.

### truenas-app.yaml

Same two services, but: absolute host paths `/mnt/tank/apps/cookbook/postgres` and `/mnt/tank/apps/cookbook/data`,
literal password placeholder `CHANGE_ME_DB_PASSWORD` (2 places), app uses `image: ghcr.io/pringsen/cookbook:latest`
with `pull_policy: always` (built by GitHub Actions, see CI below), env `PUID: "568"`, `PGID: "568"`,
`TZ: Europe/Vienna`, `ANTHROPIC_API_KEY: ""`, `SECURE_COOKIES: "false"`, port `8080:8000`.
`truenas-app-local.yaml` is identical except `image: cookbook:local`, `pull_policy: never` (image built on the NAS).

### TrueNAS install (summary; full guide in TRUENAS.md)

1. GitHub: push to `main` → Actions builds `ghcr.io/pringsen/cookbook:latest`. Make the package **public** once
   (Package settings → Change visibility); "Install via YAML" apps cannot use registry credentials. The repository
   itself stays private; the image holds no secrets.
2. Datasets: `tank/apps/cookbook` (Apps preset) with children `data` (Apps) and `postgres` (**Generic** preset, so
   Postgres can chown its folder).
3. Apps → Discover Apps → ⋮ → Install via YAML → name `cookbook` → paste `truenas-app.yaml` with pool name and
   password (`openssl rand -hex 24`) replaced → Save.
4. Open `http://<NAS-IP>:8080`, create the admin account, add the Anthropic key in Settings.
5. Update: wait for the green Actions build, then Stop/Start the app (pulls `latest`). Roll back by pinning a
   `sha-<commit>` tag. Data stays in `data` and `postgres`.
6. Backup: nightly backups in `data/backups` (Settings → Backup and restore) + periodic recursive snapshots of
   `tank/apps/cookbook`; download a backup now and then to keep a copy off the NAS.
7. Without GitHub: copy the code to `tank/apps/cookbook/src`, `sudo docker build -t cookbook:local …/src`, install
   with `truenas-app-local.yaml`.

### CI

`.github/workflows/docker-publish.yml`, two jobs:

- **test** (every push, pull request and manual run): Python 3.13, `pip install -r requirements.txt ruff`,
  `ruff check app tests`, then `python tests/run.py` on SQLite and again on PostgreSQL 17 (service container,
  `TEST_POSTGRES_URL`).
- **build** (`needs: test`, not for pull requests): buildx (GitHub Actions cache), push `ghcr.io/<owner>/<repo>` tags
  `latest` (default branch), `v<APP_VERSION>` (read from `app/config.py`; the newest build of that release) and
  `sha-<short>`, with OCI labels, using `GITHUB_TOKEN` with `packages: write`. Platform linux/amd64. A pushed git tag
  `v*` must equal `v<APP_VERSION>` or the job fails. Build args `BUILD_NUMBER=${{ github.run_number }}`,
  `BUILD_SHA=${{ github.sha }}` and `BUILD_DATE` (UTC ISO time) feed the footer build line.

**Releases and rollback.** Bump `APP_VERSION` in `app/config.py` with every release. TrueNAS normally runs
`:latest`; to pin or roll back, set the app's image to `ghcr.io/pringsen/cookbook:v1.16` (or a `sha-…` tag) and
redeploy. Migrations never drop what the previous release reads, so going back one release keeps working.

---

## 12. Security notes

- Intended for a home network, a VPN, or HTTPS through Cloudflare Tunnel / a reverse proxy (needed for the Claude
  connector). Login is throttled (6.8); URL import can still fetch any URL the server can reach, so it is only
  available to signed-in users.
- Claude connector: OAuth with PKCE S256 only, single-use 10-minute codes, rotating refresh tokens, redirect URIs
  limited to Claude's hosts by default; codes and tokens are stored as SHA-256 hashes; `/mcp` never accepts the
  session cookie; read-only connections are possible; every connection can be disconnected in Settings.
- Sign in with Google: state + nonce + PKCE, verified email required, only linked accounts or addresses in
  `GOOGLE_ALLOWED_EMAILS`; the sign-in asks only for `openid email profile` and stores no Google tokens.
- The kitchen display link contains a random token and works without login (read-only: meals, shopping list,
  recent calendar entries) of the person who made it. Each person creates, rotates or turns off their own.
- Per-person cookbooks are enforced for every ORM query and write of a bound session (6.10), including the Claude
  connector. Share tokens are 22 random URL-safe characters and only work for signed-in people, unless the
  owner made that one link public (v1.19): then anyone with it can read that recipe (or meal and its dishes) and
  nothing else; it is marked noindex, can expire, and stops at once when sharing stops.
- CSRF token on every POST; SameSite=Lax session cookie; scrypt password hashes; secret key kept in the data folder.
- The Anthropic key is stored in the database (Settings) or in the compose env; only admins can change it and
  the UI only shows its first 7 and last 4 characters.

---

## 13. Tests

`python tests/run.py` runs every `tests/test_*.py` in its own process on an empty database (a fresh SQLite
`DATA_DIR`; with `TEST_POSTGRES_URL=postgresql+psycopg://user:pw@host:5432/postgres` a new PostgreSQL database per
script). `python tests/run.py guest photo` runs only matching scripts. Scripts are plain Python with `assert`s
against FastAPI's `TestClient`; a docstring line `# needs: seeds/x.py` runs a seed first on the same database and
`# env: KEY=VALUE` sets extra environment. AI calls are scripted (`ai._request` or the `ai.*` helpers replaced).
Scripts: ai_planner (6.6f), ai_check (the AI check with scripted answers), google + signup (6.9), guest_book (6.6e),
history (6.6c), migrations (0002 from a v1.16-shaped database), multi_guest (calendar filter), multi_user
(the v1.11 upgrade and isolation between people, 6.10), photo_edit (6.6g), smoke (every page, mocked AI flows).

**Real AI check.** The tests never call the API. On a running install, `python -m app.ai_check` (inside the app
container) runs link import, photo import, review, twists, serve-with ideas, a recipe draft and the 5-day plan
against the real API with the configured key and model, on a throwaway SQLite database, and prints ok/FAIL each.

### Acceptance tests (manual, run against `docker compose up`)

1. Fresh start redirects `/` → `/setup`; creating an account logs in and shows "Hello, <name>".
2. POST without/with wrong csrf → 400.
3. Create cookbook "Weeknight"; create recipe "Pancakes" (2 servings) with ingredients
   `200 g flour / 2 eggs / 300 ml milk / 1 ½ tbsp sugar / Topping: / 1 pinch salt`, assign to the cookbook.
4. `/recipes/{id}?servings=4` shows `400 g flour`, `4 eggs`, `3 tbsp sugar` and the "scaled" note; "Topping" is a header.
5. Add first three ingredients at 4 servings to shopping → "Added 3 items".
6. Log cooked on 2026-11-20 for "Anna, Tom" → visible in `/calendar?month=2026-11` and with `&guest=Anna`.
7. Plan the recipe for a day; add a note "Eating out"; planner shows both.
8. "Add this week's ingredients" → flour merged to **600 g**; adding "2 l milk" to existing 900 ml shows **2.9 l milk**.
9. `/shopping.txt` lists unchecked items; fetch toggle returns `{"checked": true}`.
10. URL import of a page with schema.org JSON-LD (`@graph`, HowToStep list) pre-fills title, `150 g guanciale, diced`
    and steps.
11. Without an API key the photo tab shows "needs an Anthropic API key"; with a mocked AI the draft form shows the
    transcribed recipe and saving keeps the photo.
12. Admin can add a user; `/export.json` contains the recipe; unknown recipe → 404 page; deleting a recipe flashes "Deleted".
13. Logged-out client is redirected to `/login`. After `docker compose down && up`, data persists.
14. `/recipes/{id}/cook` shows "Ingredients"; `?step=2&servings=8` shows "Step 2 of 4" with doubled amounts;
    `?step=99` is clamped to the last step.
15. `/display/tablet?next=/recipes/2` returns the page with `body.mode-tablet`; `/display/epaper` gives `mode-epaper`.
16. Admin creates a display link; an anonymous client opens `/kitchen?token=…&display=epaper` (200, e-paper mode,
    shopping list, refresh meta); a wrong token gives 403; no token redirects to login.
17. Create a bread recipe "Bread rolls": 14 pieces × 75 g; flours Bread flour 90 % (levain 100 %), Whole wheat 10 %
    (levain 0 %); others Water 65 % (levain 100 %, liquid), Salt 3 %, Olive oil 3 %; levain 50 %
    (total 171 %). The page shows flour **614 g**, levain **307 g** (153.5 g flour + 153.5 g water), final water
    245.6 g, hydration 65 %. `?servings=28&piece_weight=75` shows total 2100 g. "Add to shopping list" adds grams.
18. `/levain?target=45&s=1&w=3&f=5&h=100` shows 5 g starter, 15 g water, 25 g flour, 63.6 % hydration;
    `h=60` shows 60 %. In a browser, typing a new hydration updates the result without a button. Enabling the build in a bread recipe sets the levain water to the build hydration.
19. Starting a v1.2 database with v1.3 adds `recipes.kind` and `recipes.bread`; existing recipes open as standard.
    Starting a v1.4 database with v1.5 adds `recipes.serve_at` and the tables `meal_parts` and `pairings`.
20. E-paper mode: `/recipes/{id}/cook` shows the whole recipe (`cookpage`, "One step at a time"); `?step=2&view=steps`
    shows "Step 2 of n" and its links keep `view=steps`. Standard mode: `/recipes/{id}/cook` is step 0 with a
    "Whole recipe" button; `?view=page` shows the whole recipe. Kitchen display at 1650 × 1240 px in e-paper mode
    shows 7 days and "Cooking today"; at 600 × 800 px 3 days and no "Cooking today".
21. Meals: create "Short ribs" (4 servings, prep 30, cook 180), "Potato purée" (prep 10, cook 25) and "Baked beans"
    (6 servings, prep 10, cook 60), then a meal "Short-rib Sunday" (serves 4, serve at 18:30) with Main = Short ribs,
    Side = Potato purée, Side = Baked beans. The meal page shows the menu with 3 dishes, total 3 h 30, the game plan
    starting "15:00 · 1 · Short ribs" and ending "18:30 Serve", and chapters 1–3; the beans chapter is scaled to 4.
    "Add all to shopping list" adds the lines of all three dishes with notes "Short-rib Sunday · <dish>".
    Planned in the planner, the entry lists the three dishes; "Add this week's ingredients" expands them.
    Cook mode lists all dishes' steps under their headers.
22. Serve with: on Short ribs add "Coleslaw" as Side; the meal page shows it with "Add to the meal / Instead of …";
    "Use" with "Instead of Baked beans" swaps them (Baked beans becomes an alternative). An AI idea (mocked) is shown
    faded; "Create recipe" opens the form with "After saving"; saving with "Add" adds it to the meal and links the idea.
    Deleting a dish removes it from the meal.

23. Kitchen review (mocked AI): "Review" on a recipe shows the verdict and notes under their lines; skipping one changes
    the button to "Preview 2 changes"; the preview shows both columns; "Update my recipe" changes the steps, removes the
    review and adds a version with source Kitchen review to History. A recipe the AI calls good shows the green verdict and no notes.
    With `?servings=8` the notes still show. "Add a twist" shows 3 faded cards (a twist pointing at a missing line is
    dropped); "Save as a variation" opens the new recipe with "A variation of …" and the twist becomes a normal card.
    Rolling back in History brings the old steps back and removes the unsaved twists. Starting a v1.5 database adds
    `recipes.variation_of_id` and the tables `recipe_reviews`, `twists`, `recipe_versions`.

24. Claude connector: `POST /mcp` without a token → 401 with `resource_metadata`; the full OAuth flow (register with
    `https://claude.ai/api/mcp/auth_callback`, authorize → login → consent → code, token with PKCE) works; a wrong
    verifier fails and burns the code; registering `https://evil.example/cb` → 400. With the token: `initialize`,
    22 tools listed; `edit_recipe_lines` changes a line and History shows it with the Claude connector badge and the change note;
    `restore_recipe_version` brings it back; a meal can be created from parts; plan → shop for the plan → tick →
    remove; marking a plan entry cooked logs it. Refresh rotates (old access and refresh tokens stop working). A
    read-only personal token lists 8 tools and gets `isError` on writes; disconnecting it in Settings → 401.

25. History: edit a recipe twice, then open "↺ History · 3": three versions, newest *Current*, each with the
    person's name and a summary; version 2 shows struck-out / marked words for "Changes since"; "What this change
    did" on the current version marks the last edit. "Roll back to this version" → dialog (works without JavaScript,
    `#use`) → the recipe has version 2's content and History has 4 versions, the newest "Rolled back to version 2";
    rolling back to version 3 undoes it. "New recipe from this version" with a name creates that recipe ("A variation
    of …", own copy of the photo); the original is unchanged. Starting a 1.7 database adds `recipe_versions.source`
    and `author_id`; old rows show with a guessed source.

26. What can I cook?: on `/pantry` add tomatoes, eggs, feta, onion, spinach (Enter after each); typing "lem" offers
    "lemon". Shakshuka (needs red peppers) is under "Missing one thing"; Greek salad needs "1 cucumber, Kalamata
    olives"; garlic and salt never show as missing. "+ 2 to shopping" on Greek salad adds both lines with the note
    "Greek salad". Removing a chip reloads without it; opening `/pantry` again keeps the list (cookie).
    Quick find: on a recipe page press `/`, type "tomat": "In the title" lists Roasted tomato soup and Tomato tarte
    tatin, "In the ingredients" the recipes with tomatoes (line shown, word marked); ↓↓ Enter opens the third,
    Ctrl+K "feta" Shift+Enter opens cook mode; "Add lentils to the shopping list" adds it without leaving the page;
    `/recipes/3#plan` opens the Plan panel.
27. Sign in with Google (Google's token endpoint mocked): with `GOOGLE_ALLOWED_EMAILS="philipp@gmail.com=philipp,
    @family.example"`, `/login` shows "Sign in with Google"; signing in as philipp@gmail.com links the existing
    admin and returns to `next`; anna.b@family.example gets a new non-admin `anna.b` without a password (Settings
    says "Set password", Unlink is disabled until one is set); stranger@gmail.com is refused; a wrong state, nonce
    or audience, or an unverified email, signs nobody in; `next=//evil.com` lands on `/`. Linking an unlisted
    Google account in Settings lets it sign in; linking one that belongs to someone else is refused. The Claude
    connector flow (authorize → login with Google → consent → token → `tools/list`) still works. Without the env
    vars the button is gone and `/auth/google` is 404. Starting an older database adds the four `users.google_*` columns.
28. Who can join (Google mocked): by default (approval) max.huber@gmail.com gets the waiting page, is not signed in,
    and appears once (also after a second try) under "Waiting for you · 1" with a badge on ⚙, not under People.
    A non-admin gets 403 on approve and on saving the mode. After Approve, Google sign-in lands on the welcome page
    with the photo card saying "Ask Philipp to turn on AI features"; "AI on" for Max removes it. Decline → "didn't
    approve" page and "Declined · 1"; Forget deletes the request. Open with "At most 3": the 3rd person gets in at
    once, the 4th waits. Open with AI ticked → new people have `ai_allowed`. Closed → refused, nothing stored, no
    "New here?" note. With the cap at 2 waiting requests the next is turned away. A wrong password reopens the
    password form. Max's cookbook is empty. An older database gains `users.status` and `users.ai_allowed`.
29. Guest book (v1.13, `guest-book/test_guest_book.py` in the project files): Anna's page lists a meal from two
    years ago; "Annabel" is not Anna. Anna: really dislikes mushrooms, loves pumpkin, allergic to hazelnuts; Tom:
    lactose intolerant; Lena: allergic to eggs. Mushroom risotto planned for "Anna, Tom, anna" is stored as "Anna,
    Tom", the planner shows "really dislikes mushrooms" and "intolerant to lactose" (50 g parmesan), the heads-up is
    flashed. "Who's coming?" for Anna & Tom puts Pumpkin soup (coconut milk) under "They'll love it" and the risotto
    under "Needs a swap"; picking it asks first. For Lena the chocolate cake is "Not for this table". The risotto's
    page shows the planned bar and 3 margin notes. Eggplant, nutmeg, gluten-free flour and oat milk never warn.
    Marking cooked logs "Anna, Tom". Year view: 12 months, Anna's days filled. Another user sees none of it. The
    connector's `plan_meal` with guests returns the warnings; `get_guests(name)` returns every meal served.
    Starting a v1.12 database adds `meal_plan.guests` and the `guests` table (SQLite and Postgres 16).
30. Several guests in the calendar (v1.14, `calendar-filter-proposals/test_multi_guest.py` in the project files):
    November with Anna, Tom and Lena on the 1st, Tom on the 5th, Anna at lunch and Tom & Lena at dinner on the 7th,
    "Annabel" on the 12th, nobody on the 14th, Anna & Lena on the 20th. Picking Anna + Tom + Lena: 1st and 7th dark,
    5th and 20th light with chips (5th: T filled, A and L outlined), 12th and 14th faded; legend "All three were
    served · 2 days", "Some of them · 2 days"; Tom's chip link removes Tom, Oma's adds Oma; the list has the 5 meals
    for them. `?guest=anna` alone: "Served to Anna · 3 days", no light days. Year view counts the same; Anna's guest
    page year view still works. Renders in e-paper and tablet mode.
31. AI meal plan (v1.15, `ai-planner/test_ai_planner.py` in the project files, AI scripted): AT holidays (8 Dec
    Mariä Empfängnis, Ostermontag, Fronleichnam) and DE ones; Mon quick, Sat and 8 Dec any time. Anna (hazelnut
    allergy) on day 2 and Oma (gluten) on day 5: an AI pick of the hazelnut cake and the puff-pastry pie is replaced,
    the prompt lists blocked recipes, likes and dislikes and the wishes; a 210-min stew on a quick day, three dals in
    a row and leftovers of a different dish are replaced; a stew on day 3 with leftovers on day 4 cooks 4 portions.
    Lock + "other" keeps the locked day and re-plans the leftovers day. Skip day and an already planned day are left
    alone; "Put in planner" writes 3 entries (servings 2 / 5 / leftovers for Oma) and the shopping list adds the stew
    once (1500 g beef). No API key: a clear message. Another person's sheet and guest book stay separate. Starting a
    v1.14 database adds `meal_plan.leftovers` (SQLite and Postgres 16).
32. Photo paste and edit (v1.16, `photo-paste/test_photo_edit.py` in the project files): quarter turn, flip, crop and
    a 10° straighten (no empty corners) give the expected pixels; a pasted 800×600 picture cropped to the right half
    saves a 400×600 photo and keeps the 800×600 original; cropping again later works from the original and deletes
    the old photo; saving without touching keeps all; a plain upload clears the original; a pre-v1.16 photo becomes
    the original when edited; Remove photo and deleting the recipe delete both files; a non-image → 400. In the
    browser (Playwright): paste on the page opens the editor, rotate + −3° + square + dragged handles → the saved
    photo matches the crop on screen pixel for pixel; reopening shows the original with the last crop; on a phone
    the Paste button reads the clipboard. Starting a v1.15 database adds the two columns (SQLite and Postgres 16).
33. Backup and restore (v1.17, `tests/test_backup.py`): a non-admin can't back up (403) and sees only the export; a
    backup has every table and both photos; after renaming a recipe, deleting a person, emptying the list and
    swapping photos, restoring (typed RESTORE; anything else changes nothing) gives every row back unchanged
    (also a variation whose original has a higher id, and `updated_at`) and exactly the backed-up photos; new rows
    get fresh ids; a before-restore backup with the changed state exists. Uploading a downloaded backup opens the
    confirm page and twice keeps one copy; not a zip / no manifest / newer format / a `../` member are refused and
    leave no temp files. An older backup (missing columns, an unknown table) restores with defaults and reports the
    skipped table. Nightly: due from the set hour, once a day, off when disabled; three nights with keep 2 leave the
    two newest nightly backups and all others. Passes on SQLite and Postgres 16.
34. Bake log (v1.18, `tests/test_bake_log.py`): a new bread shows "Nothing logged yet" with hydration 72 prefilled;
    a soup has no bake log and `/bakes` → 400. Four bakes (70 ★3, 72 ★4 + photo, 74 ★5 + photo, 76 ★3) are four
    calendar entries; the newest marks hydration, bulk and rise as changed; 29 Nov is "Best so far"; levain and oven
    are one line; the form has the recipe's 72 and the last bulk "4 h 30"; the tip offers "Set recipe to 74 %" and
    mentions 76 % ★★★. Changing a bake keeps its photo. Keep hides the tip; Set makes the formula 74 % and adds a
    History version. Another person gets 404 on changing or deleting. Deleting removes the bake and its photo.
35. Public share links (v1.19, `tests/test_public_share.py`): an accounts-only link sends a visitor to sign in;
    switching to Anyone keeps the same link and opens it without an account (noindex header, og:image, no notes,
    no app menu, Save links to sign in); `?servings=6` shows 600 g / 375 g. A visitor's open counts (− / + don't, the
    owner's don't) and the panel says "Opened 1 time". Notes on / photo off show up. A signed-in friend saves a copy
    without the hidden notes; they get 404 changing the share. 7 days sets an expiry, "keep" keeps it, an expired
    link 404s, "until I stop it" revives it. Stop removes token and row. Bread (Makes 3) and meals work publicly;
    deleting a recipe removes its share row. Passes on SQLite and Postgres 16.

---

## 14. Known limitations / ideas for later

- English UI only (German translation is easy to add: all text is in the templates).
- Only additive migrations (new columns via `NEW_COLUMNS`); add Alembic before changing existing columns.
- No drag-and-drop in the planner, no nutrition data, no offline mode / PWA.
- E-paper mode targets e-readers with a web browser. Displays that only show images (e.g. TRMNL, Inkplate)
  would need a server-rendered PNG of `/kitchen`, which is not included.
- Screen wake lock needs HTTPS on most browsers except on `localhost`; over plain HTTP on the LAN the iPad may
  still dim (set Auto-Lock to "Never" while cooking, or use HTTPS via a reverse proxy).
- Review and twist edits refer to line numbers; if the AI miscounts, an edit can land on the wrong line. The
  side-by-side preview is there to catch that before anything is saved.
- The Claude connector has no server-initiated messages (no SSE stream); it isn't needed for tools. Recipes,
  photos and bread formulas can't be deleted or uploaded through it. Only tested with a scripted client in the
  build environment, not yet with claude.ai itself.
- The AI features are tested with scripted answers only; run `python -m app.ai_check` on the NAS to check them
  against the real API. Link import from real recipe sites is covered by sample pages only.
