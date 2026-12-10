"""Photo editor (v1.16): rotate, flip, straighten and crop a recipe photo.

The browser shows the editor (static/app.js) and sends the photo as chosen or pasted plus the edit as JSON in the
form field `image_edit`; the server applies the same steps with Pillow, so the picture that is saved never depends
on the browser's canvas. The order matters and is the same on both sides:

  1. rot   quarter turns clockwise (0-3)
  2. flip  mirror left-right (after the quarter turns)
  3. angle straighten, degrees clockwise (-45..45). The picture is turned about its centre and zoomed just enough
           that no empty corners show, so it keeps the size and shape it had after steps 1-2.
  4. crop  [x, y, w, h] as fractions (0-1) of the picture after step 3.
"""
import json
import math

from PIL import Image, ImageOps

IDENTITY = {"rot": 0, "flip": False, "angle": 0.0, "crop": [0.0, 0.0, 1.0, 1.0]}
MAX_ORIGINAL = 2400  # long side of the kept original
MAX_FINAL = 1600     # long side of the finished photo (same as any other upload)


def parse(raw) -> dict | None:
    """The edit from the form, cleaned up; None when there is none or it can't be read."""
    if not raw:
        return None
    try:
        d = json.loads(str(raw))
        rot = int(d.get("rot", 0)) % 4
        flip = bool(d.get("flip", False))
        angle = max(-45.0, min(45.0, float(d.get("angle", 0) or 0)))
        c = [float(v) for v in (d.get("crop") or [0, 0, 1, 1])][:4]
        if len(c) != 4 or not all(math.isfinite(v) for v in c + [angle]):
            return None
    except (ValueError, TypeError, AttributeError):
        return None
    x, y = max(0.0, min(1.0, c[0])), max(0.0, min(1.0, c[1]))
    w, h = max(0.0, min(1.0 - x, c[2])), max(0.0, min(1.0 - y, c[3]))
    if w < 0.02 or h < 0.02:
        x, y, w, h = 0.0, 0.0, 1.0, 1.0
    return {"rot": rot, "flip": flip, "angle": round(angle, 2), "crop": [round(v, 5) for v in (x, y, w, h)]}


def is_identity(edit: dict) -> bool:
    return (edit["rot"] == 0 and not edit["flip"] and abs(edit["angle"]) < 0.01
            and all(abs(a - b) < 0.0005 for a, b in zip(edit["crop"], IDENTITY["crop"])))


def cover_scale(w: float, h: float, angle: float) -> float:
    """How much a w x h picture turned by `angle` degrees must be zoomed to fill a w x h frame."""
    a = math.radians(abs(angle))
    c, s = math.cos(a), math.sin(a)
    return max((w * c + h * s) / w, (w * s + h * c) / h)


def load(path) -> Image.Image:
    img = Image.open(path)
    return ImageOps.exif_transpose(img).convert("RGB")


def apply(img: Image.Image, edit: dict) -> Image.Image:
    for _ in range(edit["rot"]):
        img = img.transpose(Image.Transpose.ROTATE_270)  # 90° clockwise
    if edit["flip"]:
        img = ImageOps.mirror(img)
    if abs(edit["angle"]) >= 0.01:
        w, h = img.size
        s = cover_scale(w, h, edit["angle"])
        turned = img.rotate(-edit["angle"], resample=Image.Resampling.BICUBIC, expand=True)
        W, H = turned.size
        cw, ch = w / s, h / s
        left, top = (W - cw) / 2, (H - ch) / 2
        img = turned.crop((round(left), round(top), round(left + cw), round(top + ch)))
    x, y, w, h = edit["crop"]
    W, H = img.size
    box = (round(x * W), round(y * H), round(min(W, (x + w) * W)), round(min(H, (y + h) * H)))
    if box[2] - box[0] >= 1 and box[3] - box[1] >= 1 and box != (0, 0, W, H):
        img = img.crop(box)
    return img
