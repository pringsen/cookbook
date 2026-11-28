"""AI recipe extraction (photos or page text) using Claude."""
import base64
import io
import json
import logging

import anthropic
from PIL import Image, ImageOps

from .importer import RecipeDraft

log = logging.getLogger(__name__)

RECIPE_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["found", "title", "description", "servings", "prep_minutes", "cook_minutes",
                 "ingredients", "instructions", "notes", "tags"],
    "properties": {
        "found": {"type": "boolean", "description": "false if no recipe is visible"},
        "title": {"type": "string"},
        "description": {"type": "string"},
        "servings": {"type": ["integer", "null"]},
        "prep_minutes": {"type": ["integer", "null"]},
        "cook_minutes": {"type": ["integer", "null"]},
        "ingredients": {"type": "array", "items": {"type": "string"}},
        "instructions": {"type": "array", "items": {"type": "string"}},
        "notes": {"type": "string"},
        "tags": {"type": "array", "items": {"type": "string"}},
    },
}

SYSTEM = (
    "You transcribe recipes for a personal cookbook app. Copy the recipe faithfully in its original "
    "language; do not translate, invent, or embellish. Rules:\n"
    "- ingredients: one entry per ingredient, formatted 'quantity unit name, preparation' "
    "(e.g. '200 g flour', '2 eggs, beaten'). If the recipe groups ingredients, add the group name "
    "as its own entry ending with a colon (e.g. 'For the sauce:').\n"
    "- instructions: one entry per step, without leading step numbers.\n"
    "- servings / times: numbers only, null if not stated. Times in minutes.\n"
    "- notes: tips, variations, or storage hints that appear in the source; otherwise empty.\n"
    "- tags: up to 5 short tags (cuisine, course, main ingredient), in the recipe's language.\n"
    "- If several photos are given they are pages of the same recipe, in order.\n"
    "- If you cannot find a recipe, set found to false and leave other fields empty."
)


class AIError(Exception):
    pass


def _prepare_image(data: bytes) -> tuple[str, str]:
    """Downscale so the long edge is <= 1568px (what the model uses anyway) and return base64 JPEG."""
    try:
        img = Image.open(io.BytesIO(data))
        img = ImageOps.exif_transpose(img)
        img = img.convert("RGB")
        img.thumbnail((1568, 1568))
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=88)
        return "image/jpeg", base64.standard_b64encode(buf.getvalue()).decode()
    except Exception as e:
        raise AIError(f"Could not read the image: {e}") from e


def _request(api_key: str, model: str, system: str, content: list, schema: dict, max_tokens: int = 16000) -> dict:
    """One structured-output request; returns the parsed JSON object."""
    if not api_key:
        raise AIError("No Anthropic API key configured. Add one under Settings.")
    client = anthropic.Anthropic(api_key=api_key, timeout=180, max_retries=2)
    params = dict(
        model=model,
        max_tokens=max_tokens,
        system=system,
        messages=[{"role": "user", "content": content}],
        output_config={"format": {"type": "json_schema", "schema": schema}},
    )
    try:
        try:
            # If the model declines, let the API retry on a suitable fallback model.
            response = client.beta.messages.create(
                **params, betas=["server-side-fallback-2026-07-01"], fallbacks="default")
        except anthropic.BadRequestError as e:
            # Older/other models may not accept server-side fallbacks; retry without them.
            if "fallback" not in str(e.message).lower():
                raise
            log.info("Retrying without fallbacks: %s", e.message)
            response = client.messages.create(**params)
    except anthropic.AuthenticationError as e:
        raise AIError("The Anthropic API key was rejected. Check it under Settings.") from e
    except anthropic.NotFoundError as e:
        raise AIError(f"Model '{model}' was not found. Check the model name under Settings.") from e
    except anthropic.RateLimitError as e:
        raise AIError("The AI service is rate limiting requests. Try again in a minute.") from e
    except anthropic.APIStatusError as e:
        raise AIError(f"AI request failed ({e.status_code}): {e.message}") from e
    except anthropic.APIConnectionError as e:
        raise AIError("Could not reach the Anthropic API. Check the server's internet access.") from e

    if response.stop_reason == "refusal":
        raise AIError("The AI declined to process this input.")
    if response.stop_reason == "max_tokens":
        raise AIError("The answer was too long for one request.")
    text = "".join(b.text for b in response.content if b.type == "text")
    try:
        return json.loads(text)
    except json.JSONDecodeError as e:
        log.warning("Bad AI JSON: %s", text[:500])
        raise AIError("The AI returned an unreadable answer. Please try again.") from e


def _call(api_key: str, model: str, content: list, system: str = SYSTEM) -> RecipeDraft:
    data = _request(api_key, model, system, content, RECIPE_SCHEMA)
    if not data.get("found"):
        raise AIError("No recipe could be found in the input.")
    return RecipeDraft(
        title=data.get("title", "").strip(),
        description=data.get("description", "").strip(),
        servings=data.get("servings"),
        prep_minutes=data.get("prep_minutes"),
        cook_minutes=data.get("cook_minutes"),
        ingredients=[i.strip() for i in data.get("ingredients", []) if i.strip()],
        instructions=[i.strip() for i in data.get("instructions", []) if i.strip()],
        notes=data.get("notes", "").strip(),
        tags=[t.strip() for t in data.get("tags", []) if t.strip()],
    )


def extract_from_images(api_key: str, model: str, images: list[bytes], hint: str = "") -> RecipeDraft:
    content: list = []
    for i, data in enumerate(images[:6], 1):
        media_type, b64 = _prepare_image(data)
        if len(images) > 1:
            content.append({"type": "text", "text": f"Photo {i}:"})
        content.append({"type": "image", "source": {"type": "base64", "media_type": media_type, "data": b64}})
    prompt = "Transcribe the recipe shown in these photos." if len(images) > 1 else "Transcribe the recipe in this photo."
    if hint:
        prompt += f"\nNote from the user: {hint}"
    content.append({"type": "text", "text": prompt})
    return _call(api_key, model, content)


def extract_from_text(api_key: str, model: str, text: str, url: str = "") -> RecipeDraft:
    content = [{"type": "text", "text": (
        f"Extract the recipe from this web page text (source: {url}).\n\n<page>\n{text}\n</page>")}]
    d = _call(api_key, model, content)
    d.source_url = url
    return d


# ---------------------------------------------------------------- "Serve with" ideas for meals

IDEAS_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["ideas"],
    "properties": {"ideas": {"type": "array", "items": {
        "type": "object", "additionalProperties": False, "required": ["title", "note", "role"],
        "properties": {
            "title": {"type": "string", "description": "dish name, short"},
            "note": {"type": "string", "description": "one short sentence: why it fits"},
            "role": {"type": "string", "enum": ["Side", "Starter", "Sauce", "Salad", "Bread", "Dessert", "Drink"]},
        }}}},
}

IDEAS_SYSTEM = (
    "You are a thoughtful home cook helping plan a meal in a personal cookbook app. Suggest dishes that "
    "would go well with the given dish or meal: balance richness, texture and colour, and prefer dishes "
    "that share oven temperature or can be made ahead. Write in the language of the dish names. "
    "Do not repeat dishes that are already part of the meal or listed as existing ideas."
)

DRAFT_SYSTEM = (
    "You write complete, reliable home-cooking recipes for a personal cookbook app, in the language of the "
    "dish name. Rules:\n"
    "- ingredients: one entry per ingredient, formatted 'quantity unit name, preparation' "
    "(e.g. '800 g carrots, halved'). Metric units.\n"
    "- instructions: one entry per step, without step numbers; give temperatures in °C and times.\n"
    "- servings / times: numbers; times in minutes.\n"
    "- notes: one short tip on timing it with the rest of the meal, if useful.\n"
    "- tags: up to 5 short tags.\n"
    "- Always set found to true."
)


def suggest_pairings(api_key: str, model: str, context: str, existing: list[str], n: int = 3) -> list[dict]:
    text = f"{context}\n\nAlready listed (do not repeat): {', '.join(existing) or 'nothing'}.\n" \
           f"Suggest {n} dishes to serve with it."
    data = _request(api_key, model, IDEAS_SYSTEM, [{"type": "text", "text": text}], IDEAS_SCHEMA, max_tokens=2000)
    out = []
    for i in data.get("ideas", [])[:n]:
        title = str(i.get("title", "")).strip()
        if title:
            out.append({"title": title[:300], "note": str(i.get("note", "")).strip()[:500],
                        "role": i.get("role") or "Side"})
    return out


def draft_recipe(api_key: str, model: str, title: str, note: str, context: str, servings: int | None) -> RecipeDraft:
    text = (f"Write a recipe for “{title}”" + (f" ({note})" if note else "") + f" to serve with this: {context}"
            + (f"\nMake it for {servings} servings." if servings else ""))
    d = _call(api_key, model, [{"type": "text", "text": text}], system=DRAFT_SYSTEM)
    d.title = d.title or title
    return d


# ---------------------------------------------------------------- Kitchen review and twists

_EDIT_PROPS = {
    "list": {"type": "string", "enum": ["ingredients", "steps"]},
    "action": {"type": "string", "enum": ["replace", "insert_after", "remove"]},
    "index": {"type": "integer", "description": "line number as given (I3 -> 3, S2 -> 2); insert_after 0 = at the start"},
    "text": {"type": "string", "description": "the full new line (empty for remove)"},
}

REVIEW_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["verdict", "headline", "biggest_win", "good_points", "tip", "notes"],
    "properties": {
        "verdict": {"type": "string", "enum": ["good", "improve"]},
        "headline": {"type": "string", "description": "one or two honest sentences on the recipe as written"},
        "biggest_win": {"type": "string", "description": "one sentence naming the most valuable change, or empty"},
        "good_points": {"type": "array", "items": {"type": "string"}, "description": "2-4 things it already gets right"},
        "tip": {"type": "string", "description": "one optional serving/technique tip that needs no recipe change, or empty"},
        "notes": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "required": ["title", "why", "impact", "effort", "edits"],
            "properties": {
                "title": {"type": "string", "description": "the change, as a short instruction"},
                "why": {"type": "string", "description": "one or two sentences: what it fixes and why it matters"},
                "impact": {"type": "string", "enum": ["big", "medium", "polish"]},
                "effort": {"type": "string", "description": "2-4 words, e.g. '1 min', 'same price', '+10 min'"},
                "edits": {"type": "array", "items": {
                    "type": "object", "additionalProperties": False,
                    "required": list(_EDIT_PROPS), "properties": _EDIT_PROPS}},
            }}},
    },
}

_EDIT_RULES = (
    "Edits refer to the numbered lines: I3 is ingredient line 3, S2 is step 2. Each edit has list "
    "('ingredients' or 'steps'), index (that line number), action and text:\n"
    "- replace: text is the complete new line.\n"
    "- insert_after: adds text as a new line after that line; index 0 adds it at the start.\n"
    "- remove: deletes that line (text empty).\n"
    "Ingredient lines are formatted 'quantity unit name, preparation' with metric units; steps have no numbers. "
    "Write in the language of the recipe."
)

REVIEW_SYSTEM = (
    "You are an experienced recipe editor and test cook. A home cook asks you to review a recipe from their "
    "personal cookbook. Look for the few low-effort changes that would make the finished dish noticeably "
    "better: technique (browning, blooming spices, resting), order of steps, seasoning and acid, texture, "
    "the right cut or ingredient for the method, timing, and missing quantities or unclear steps.\n"
    "Be honest. If the recipe is already good, say so plainly, set verdict to 'good' and give no notes. Never "
    "invent problems, never pad the list, and skip changes that would only make it different rather than "
    "better. Keep the dish's character and the cook's style. At most 5 notes, ranked by impact for effort; "
    "use impact 'polish' for nice-to-haves. Verdict 'improve' only if at least one note is 'big' or 'medium'.\n"
    "Each note carries the concrete edits that apply it. Notes must be independent: never let two notes edit "
    "the same line, so any subset can be applied.\n" + _EDIT_RULES
)

TWIST_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["twists"],
    "properties": {"twists": {"type": "array", "items": {
        "type": "object", "additionalProperties": False,
        "required": ["title", "angle", "summary", "minutes_delta", "edits"],
        "properties": {
            "title": {"type": "string", "description": "name of the twisted dish"},
            "angle": {"type": "string", "description": "2-4 words, e.g. 'Smoky · pantry', 'Lighter · dairy-free'"},
            "summary": {"type": "string", "description": "one sentence: what changes and how it tastes"},
            "minutes_delta": {"type": "integer", "description": "change in total time, minutes (0 if none)"},
            "edits": {"type": "array", "items": {
                "type": "object", "additionalProperties": False,
                "required": list(_EDIT_PROPS) + ["why"],
                "properties": {**_EDIT_PROPS, "why": {
                    "type": "string", "description": "short reason or shopping hint for notable edits, else empty"}}}},
        }}}},
}

TWIST_SYSTEM = (
    "You are a creative but practical cook. Suggest twists on a recipe from a home cook's personal cookbook: "
    "smart ideas that give the dish a new character while staying cookable on a normal day. Each twist changes "
    "only a few lines, keeps the dish recognisable, and uses ingredients that are easy to get. Make the twists "
    "clearly different from each other (flavour, technique, season, lighter, texture, another cuisine) unless "
    "the cook steers you in one direction, then follow that. Do not repeat twists already listed.\n" + _EDIT_RULES
)


def review_recipe(api_key: str, model: str, recipe_text: str) -> dict:
    text = f"Review this recipe.\n\n{recipe_text}"
    return _request(api_key, model, REVIEW_SYSTEM, [{"type": "text", "text": text}], REVIEW_SCHEMA, max_tokens=6000)


def suggest_twists(api_key: str, model: str, recipe_text: str, existing: list[str], steer: str = "",
                   n: int = 4) -> list[dict]:
    text = (f"{recipe_text}\n\nAlready suggested (do not repeat): {', '.join(existing) or 'nothing'}.\n"
            + (f"The cook's wish: {steer}\n" if steer else "") + f"Suggest {n} twists.")
    data = _request(api_key, model, TWIST_SYSTEM, [{"type": "text", "text": text}], TWIST_SCHEMA, max_tokens=8000)
    return data.get("twists", [])[:n]
