"""Paste + crop/rotate a recipe photo (v1.16). Run on an EMPTY database:
   DATA_DIR=$(mktemp -d) PYTHONPATH=. python test_photo_edit.py      (or DATABASE_URL=postgresql+psycopg://…)"""
import io
import json
import re
from fastapi.testclient import TestClient
from PIL import Image
from app import auth, config, photos
from app.main import app
from app.db import SessionLocal, User, Recipe

# ---------------------------------------------------------------- photos.py on its own
assert photos.parse("") is None and photos.parse("nope") is None and photos.parse('{"angle": "x"}') is None
e = photos.parse('{"rot": 5, "flip": 1, "angle": 99, "crop": [-1, 0.5, 3, 0.001]}')
assert e["rot"] == 1 and e["flip"] is True and e["angle"] == 45 and e["crop"] == [0, 0, 1, 1], e
assert photos.is_identity(photos.parse('{"rot": 0, "crop": [0, 0, 1, 1]}'))


def pic(w=400, h=300):
    """Left half red, right half blue, a green square in the top left corner."""
    im = Image.new("RGB", (w, h), (0, 0, 255))
    im.paste((255, 0, 0), (0, 0, w // 2, h))
    im.paste((0, 255, 0), (0, 0, 40, 40))
    return im


def px(im, x, y):
    return im.convert("RGB").getpixel((x, y))


def near(a, b, tol=60):
    return all(abs(i - j) <= tol for i, j in zip(a, b))


src = pic()
r1 = photos.apply(src, photos.parse('{"rot": 1}'))           # quarter turn clockwise: 300 x 400, green now top right
assert r1.size == (300, 400) and near(px(r1, 290, 10), (0, 255, 0)), (r1.size, px(r1, 290, 10))
r2 = photos.apply(src, photos.parse('{"flip": true}'))       # mirrored: green top right, blue on the left
assert near(px(r2, 395, 5), (0, 255, 0)) and near(px(r2, 10, 150), (0, 0, 255))
r3 = photos.apply(src, photos.parse('{"crop": [0.5, 0, 0.5, 1]}'))  # right half only: all blue
assert r3.size == (200, 300) and near(px(r3, 5, 5), (0, 0, 255)) and near(px(r3, 195, 295), (0, 0, 255))
r4 = photos.apply(src, photos.parse('{"angle": 10}'))         # straightened: same frame, no empty (black) corners
assert abs(r4.size[0] / r4.size[1] - 4 / 3) < 0.02
for x, y in [(0, 0), (r4.size[0] - 1, 0), (0, r4.size[1] - 1), (r4.size[0] - 1, r4.size[1] - 1)]:
    assert sum(px(r4, x, y)) > 150, ("empty corner", x, y, px(r4, x, y))

# ---------------------------------------------------------------- through the recipe form
with SessionLocal() as db:
    ph = User(username="philipp", display_name="Philipp", password_hash=auth.hash_password("pass-pass"), is_admin=True)
    db.add(ph); db.commit(); PH = ph.id
with SessionLocal(info={"owner_id": PH}) as db:
    r = Recipe(title="Spaghetti", ingredients="250 g spaghetti", instructions="Cook.", created_by_id=PH)
    db.add(r); db.commit(); RID = r.id

c = TestClient(app)
csrf = lambda path: re.search(r'name="csrf" value="([^"]+)"', c.get(path).text).group(1)
c.post("/login", data={"username": "philipp", "password": "pass-pass", "csrf": csrf("/login")})


def jpeg(im):
    b = io.BytesIO(); im.save(b, "JPEG", quality=95); return b.getvalue()


def save(edit=None, file=None, **extra):
    data = {"csrf": csrf(f"/recipes/{RID}/edit"), "kind": "standard", "title": "Spaghetti",
            "ingredients": "250 g spaghetti", "instructions": "Cook.", **extra}
    if edit is not None:
        data["image_edit"] = json.dumps(edit)
    files = {"image": ("pasted.jpg", jpeg(file), "image/jpeg")} if file is not None else {"image": ("", b"", "application/octet-stream")}
    res = c.post(f"/recipes/{RID}/edit", data=data, files=files, follow_redirects=False)
    assert res.status_code in (302, 303), (res.status_code, res.text[:300])
    with SessionLocal(info={"owner_id": PH}) as db:
        return db.get(Recipe, RID)


def size(name):
    return Image.open(config.UPLOAD_DIR / name).size


def exists(name):
    return bool(name) and (config.UPLOAD_DIR / name).is_file()


page = c.get(f"/recipes/{RID}/edit").text
assert "data-photo-zone" in page and 'name="image_edit"' in page and "Paste a picture" in page

# 1. A pasted picture with a crop: the finished photo is cropped, the original is kept with the edit.
r = save({"rot": 0, "flip": False, "angle": 0, "crop": [0.5, 0, 0.5, 1]}, pic(800, 600))
assert exists(r.image) and exists(r.image_original) and r.image != r.image_original
assert size(r.image) == (400, 600) and size(r.image_original) == (800, 600), (size(r.image), size(r.image_original))
assert json.loads(r.image_edit)["crop"] == [0.5, 0, 0.5, 1]
page = c.get(f"/recipes/{RID}/edit").text
assert f'data-src="/media/{r.image_original}"' in page and f'data-current="/media/{r.image}"' in page and "data-edit=" in page
first_final, original = r.image, r.image_original

# 2. Crop again later without a new picture: starts from the kept original, old finished photo is deleted.
r = save({"rot": 1, "flip": False, "angle": 0, "crop": [0, 0, 1, 1]})
assert r.image_original == original and exists(original) and not exists(first_final)
assert size(r.image) == (600, 800), size(r.image)

# 3. Saving without touching the photo keeps everything.
before = (r.image, r.image_original, r.image_edit)
r = save()
assert (r.image, r.image_original, r.image_edit) == before

# 4. A plain upload without the editor (no JavaScript) works as before and drops the old original.
old = (r.image, r.image_original)
r = save(None, pic(1000, 500))
assert exists(r.image) and r.image_original == "" and r.image_edit == "" and size(r.image) == (1000, 500)
assert not any(exists(n) for n in old)

# 5. Editing a photo that has no original yet (from before v1.16) uses the photo itself as the original.
plain = r.image
r = save({"rot": 0, "flip": True, "angle": 2.5, "crop": [0.1, 0.1, 0.8, 0.8]})
assert r.image_original == plain and exists(plain) and r.image != plain

# 6. Remove photo deletes both files.
gone = (r.image, r.image_original)
r = save(None, None, remove_image="1")
assert r.image == "" and r.image_original == "" and r.image_edit == "" and not any(exists(n) for n in gone)

# 7. Not an image -> a clear error, nothing changed.
data = {"csrf": csrf(f"/recipes/{RID}/edit"), "kind": "standard", "title": "Spaghetti", "image_edit": "{}"}
res = c.post(f"/recipes/{RID}/edit", data=data, files={"image": ("x.jpg", b"not a picture", "image/jpeg")}, follow_redirects=False)
assert res.status_code == 400, res.status_code

# 8. New recipe with a pasted, edited picture.
data = {"csrf": csrf("/recipes/new"), "kind": "standard", "title": "Pasted", "ingredients": "1 egg", "instructions": "Fry.",
        "image_edit": json.dumps({"rot": 3, "flip": False, "angle": -3, "crop": [0, 0, 1, 1]})}
res = c.post("/recipes/new", data=data, files={"image": ("image.png", jpeg(pic(400, 300)), "image/png")}, follow_redirects=False)
assert res.status_code in (302, 303)
with SessionLocal(info={"owner_id": PH}) as db:
    n = db.query(Recipe).filter(Recipe.title == "Pasted").one()
    w, h = size(n.image)
    assert exists(n.image) and exists(n.image_original) and abs(w / h - 0.75) < 0.01 and h > 360, size(n.image)
    nid, files = n.id, (n.image, n.image_original)
res = c.post(f"/recipes/{nid}/delete", data={"csrf": csrf(f"/recipes/{nid}")}, follow_redirects=False)
assert res.status_code in (302, 303) and not any(exists(f) for f in files)
print("photo edit: all good")
