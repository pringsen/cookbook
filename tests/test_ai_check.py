"""python -m app.ai_check (the real-API check for the NAS), run here with a scripted AI answer per schema.
# env: ANTHROPIC_API_KEY=test-key
"""
from app import ai, ai_check, autoplan


def fake_request(api_key, model, system, content, schema, max_tokens=0):
    assert api_key == "test-key"
    if schema is ai.RECIPE_SCHEMA:
        return {"found": True, "title": "Lemon garlic pasta", "servings": 2, "description": "", "notes": "", "tags": [],
                "ingredients": ["200 g spaghetti", "2 garlic cloves", "1 lemon", "30 g butter"],
                "instructions": ["Cook.", "Toss."]}
    if schema is ai.REVIEW_SCHEMA:
        return {"verdict": "small_fixes", "headline": "", "biggest_win": "", "good_points": [], "tip": "", "notes": []}
    if schema is ai.TWIST_SCHEMA:
        return {"twists": [{"title": "Smoky", "angle": "", "summary": "", "minutes_delta": 0, "edits": [
            {"list": "ingredients", "action": "insert_after", "index": 1, "text": "1 tsp paprika", "why": ""}]}]}
    if schema is ai.IDEAS_SCHEMA:
        return {"ideas": [{"title": "Naan", "note": "", "role": "Bread"}]}
    if schema is autoplan.SCHEMA:
        return {"days": [], "shared": [], "checks": [], "summary": "fallback picks"}
    raise AssertionError(schema)


ai._request = fake_request
assert ai_check.main.__module__ == "app.ai_check"
import sys  # noqa: E402
sys.argv = ["ai_check"]
assert ai_check.main() == 0
print("ai_check: all good")
