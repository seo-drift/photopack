"""Водяной знак: логотип (PNG, хранится в профиле в base64 — профиль переносим) или текст.

Профиль:
  "watermark": {"image": "<base64 PNG>" | null, "text": "© shop.ru", "position": "bottom-right",
                "opacity": 0.4, "size": 0.22, "margin": 0.03, "min_width": 400}
Тип картинки: "watermark": true — ставить знак на этот тип (по умолчанию — карточка товара и зум).
"""
from __future__ import annotations

import base64
import hashlib
import io
import os
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

POSITIONS = ("bottom-right", "bottom-left", "top-right", "top-left", "center", "tile")
DEFAULTS = {"image": None, "text": "", "position": "bottom-right", "opacity": 0.4, "size": 0.22,
            "margin": 0.03, "min_width": 400}
_CACHE: dict[str, Image.Image] = {}


def normalize(cfg: dict | None) -> dict:
    return {**DEFAULTS, **(cfg or {})}


def active(cfg: dict | None) -> bool:
    return bool(cfg) and bool(cfg.get("image") or (cfg.get("text") or "").strip())


def encode_file(path) -> str:
    """PNG/JPG/WebP-логотип → base64 PNG, не больше 1200 px (профиль остаётся лёгким)."""
    with Image.open(path) as im:
        im = im.convert("RGBA")
        im.thumbnail((1200, 1200), Image.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, "PNG", optimize=True)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _font(px: int):
    windir = os.environ.get("WINDIR", r"C:\Windows")
    for name in ("segoeuib.ttf", "arialbd.ttf", "segoeui.ttf", "arial.ttf"):
        f = Path(windir) / "Fonts" / name
        if f.exists():
            return ImageFont.truetype(str(f), px)
    return ImageFont.load_default(px)


def _mark(cfg: dict) -> Image.Image:
    """Исходный знак в RGBA (кэш на процесс)."""
    key = hashlib.sha1((str(cfg.get("image"))[:200] + str(len(cfg.get("image") or ""))
                        + (cfg.get("text") or "")).encode()).hexdigest()
    if key not in _CACHE:
        if cfg.get("image"):
            m = Image.open(io.BytesIO(base64.b64decode(cfg["image"]))).convert("RGBA")
        else:
            text = cfg["text"].strip()
            font = _font(160)
            box = ImageDraw.Draw(Image.new("L", (1, 1))).textbbox((0, 0), text, font=font, stroke_width=6)
            m = Image.new("RGBA", (box[2] - box[0] + 24, box[3] - box[1] + 24), (0, 0, 0, 0))
            # тёмный текст со светлой обводкой: виден и на белом фоне (типичное фото товара), и на тёмном товаре
            ImageDraw.Draw(m).text((12 - box[0], 12 - box[1]), text, font=font, fill=(35, 38, 45, 255),
                                   stroke_width=6, stroke_fill=(255, 255, 255, 220))
        _CACHE[key] = m
    return _CACHE[key]


def apply(img: Image.Image, cfg: dict) -> Image.Image:
    """Наложить знак на готовый кадр (после уменьшения: размер знака — доля ширины кадра)."""
    cfg = normalize(cfg)
    if not active(cfg) or img.width < int(cfg["min_width"] or 0):
        return img
    W, H = img.size
    src = _mark(cfg)
    tw = max(8, int(W * float(cfg["size"])))
    th = max(4, round(src.height * tw / src.width))
    if th > H * 0.5:  # очень высокий логотип на широком кадре
        th = int(H * 0.5)
        tw = max(8, round(src.width * th / src.height))
    m = src.resize((tw, th), Image.LANCZOS)
    a = m.getchannel("A").point(lambda p: int(p * max(0.0, min(1.0, float(cfg["opacity"])))))
    m.putalpha(a)

    # знаки не пересекаются, слой пустой — простое копирование RGBA точно (paste сам обрезает края)
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    pos = cfg["position"]
    if pos == "tile":
        step_x, step_y = max(int(tw * 1.8), 1), max(int(th * 3), 1)
        for row, y in enumerate(range(-th // 2, H, step_y)):
            off = (step_x // 2) * (row % 2)
            for x in range(-tw // 2 + off - step_x, W, step_x):
                layer.paste(m, (x, y))
    else:
        mg = int(min(W, H) * float(cfg["margin"]))
        x = {"left": mg, "right": W - tw - mg}.get(pos.split("-")[-1], (W - tw) // 2)
        y = {"top": mg, "bottom": H - th - mg}.get(pos.split("-")[0], (H - th) // 2)
        layer.paste(m, (x, y))

    if img.mode == "RGBA":
        return Image.alpha_composite(img, layer)
    out = img.convert("RGBA")
    out.alpha_composite(layer)
    return out.convert("RGB")
