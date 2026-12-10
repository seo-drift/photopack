"""Кодирование в WebP / JPEG / AVIF / PNG и подбор качества под лимит веса."""
from __future__ import annotations

import io
import math
from array import array

from PIL import Image, ImageChops, ImageMath

EXT = {"webp": "webp", "jpeg": "jpg", "avif": "avif", "png": "png"}
LOSSY = ("webp", "jpeg", "avif")
SMART_PROXY = 768  # «умное качество» подбирается на копии не больше этого размера

# Формат исходника -> формат для режима «same»
SAME_MAP = {"JPEG": "jpeg", "MPO": "jpeg", "PNG": "png", "WEBP": "webp", "AVIF": "avif"}


def resolve_formats(formats: list[str], src_format: str | None, has_alpha: bool) -> list[str]:
    out = []
    for f in formats:
        if f == "same":
            f = SAME_MAP.get(src_format or "", "png" if has_alpha else "jpeg")
        if f not in out:
            out.append(f)
    return out


def prepare(img: Image.Image, fmt: str, bg: tuple[int, int, int]) -> Image.Image:
    """JPEG не умеет прозрачность — заливаем фоном профиля."""
    if fmt == "jpeg":
        if img.mode == "RGBA":
            base = Image.new("RGB", img.size, bg)
            base.paste(img, mask=img.getchannel("A"))
            return base
        if img.mode not in ("RGB", "L"):
            return img.convert("RGB")
    return img


def encode(img: Image.Image, fmt: str, q: int | None) -> bytes:
    buf = io.BytesIO()
    if fmt == "webp" and q is None:  # без потерь; method=2 — почти тот же вес, что method=6, но в 10–30 раз быстрее
        img.save(buf, "WEBP", lossless=True, quality=50, method=2)
    elif fmt == "webp":
        img.save(buf, "WEBP", quality=q, method=4)
    elif fmt == "jpeg":
        img.save(buf, "JPEG", quality=q, optimize=True, progressive=True,
                 subsampling=0 if q >= 90 else 2)
    elif fmt == "avif":
        img.save(buf, "AVIF", quality=q, speed=6)
    elif fmt == "png":
        img.save(buf, "PNG", optimize=True)
    else:
        raise ValueError(fmt)
    return buf.getvalue()


def fidelity(ref: Image.Image, data: bytes, tile: int = 16, pct: float = 0.98) -> float:
    """Насколько файл похож на кадр без сжатия, дБ (больше — лучше).

    Считается по худшим участкам кадра (квадраты 16×16 px, 98-й процентиль ошибки), а не в среднем:
    белый фон вокруг товара не должен «разбавлять» потери на самом товаре.
    Ориентир: от ~36 — потери видны только при увеличении, от ~40 — не видны и при увеличении.
    """
    got = Image.open(io.BytesIO(data))
    d = ImageChops.difference(ref.convert("RGB"), got.convert("RGB"))
    r, g, b = (c.convert("F") for c in d.split())
    sq = ImageMath.lambda_eval(lambda a: (a["r"] * a["r"] + a["g"] * a["g"] + a["b"] * a["b"]) / 3, r=r, g=g, b=b)
    tw, th = max(1, sq.width // tile), max(1, sq.height // tile)
    vals = sorted(array("f", sq.resize((tw, th), Image.BOX).tobytes()))
    m = vals[min(len(vals) - 1, int(len(vals) * pct))]
    return 99.0 if m <= 1e-6 else round(10 * math.log10(255 ** 2 / m), 1)


def encode_smart(img: Image.Image, fmt: str, q_level: int, q_min: int, cap_bytes: int | None,
                 target: float, hint: int | None = None):
    """«Умное качество»: наименьшее качество, при котором точность не ниже цели.

    Поиск идёт в коридоре вокруг качества уровня (−15…+7, не выше 97): простое фото на белом фоне
    получает меньше, сложная текстура — больше, но вес не уходит в бесконечность на шумных фото.
    Лимит веса типа (если есть) остаётся верхней границей. -> (data, q, over, tries)

    Скорость: качество подбирается на уменьшенной копии (до SMART_PROXY px по длинной стороне) —
    на ней деталей на пиксель больше, поэтому найденное качество не ниже нужного для полного кадра.
    Шум и зерно: если и потолок коридора почти не прибавляет точности (< 1,5 дБ к качеству уровня),
    лишний вес не тратится — берётся качество уровня.
    """
    if fmt not in LOSSY:
        return encode(img, fmt, None), None, False, 1
    probe_img = img
    if max(img.size) > SMART_PROXY:
        probe_img = img.copy()
        probe_img.thumbnail((SMART_PROXY, SMART_PROXY), Image.LANCZOS)
    lo, hi = max(q_min, q_level - 15), min(97, q_level + 7)
    ceiling = hi
    seen: dict[int, float] = {}
    tries = 0

    def fid(q):
        if q not in seen:
            seen[q] = fidelity(probe_img, encode(probe_img, fmt, q))
        return seen[q]

    found = None
    probe = hint if hint is not None and lo <= hint <= hi else None
    if probe is not None:
        # подсказка с прошлых фото той же пачки: обычно хватает 2 проверок (точность ±2 единицы качества)
        tries += 2
        if fid(probe) >= target:
            if probe - 3 < lo or fid(probe - 3) < target:
                lo, hi, found = probe + 1, probe, probe  # подсказка подходит — дальше не ищем
            else:
                found, hi = probe - 3, probe - 4
        elif probe + 3 <= hi and fid(probe + 3) >= target:
            lo, hi, found = probe + 1, probe, probe + 3
        else:
            lo = probe + 4
    while hi - lo >= 2 and tries < 7 or (lo <= hi and found is None and tries < 7):
        mid = (lo + hi) // 2
        tries += 1
        if fid(mid) >= target:
            found = mid
            hi = mid - 1
        else:
            lo = mid + 1
    if found is None:  # цель недостижима в коридоре
        q_base = min(max(q_level, q_min), ceiling)
        found = ceiling if fid(ceiling) - fid(q_base) >= 1.5 else q_base
    data = encode(img, fmt, found)
    if cap_bytes is not None and len(data) > cap_bytes:
        data, q, over, t2 = encode_capped(img, fmt, found, q_min, cap_bytes)
        return data, q, over, tries + t2
    return data, found, False, tries


def encode_capped(img: Image.Image, fmt: str, q_hi: int, q_min: int,
                  cap_bytes: int | None, hint: int | None = None):
    """Возвращает (data, quality, over_budget, tries).

    Сначала пробуем качество уровня; если не влезает в лимит — двоичный поиск
    в [q_min, q_hi), стартуя с подсказки (качество, найденное на прошлых фото).
    """
    data = encode(img, fmt, q_hi)
    tries = 1
    if cap_bytes is None or len(data) <= cap_bytes or fmt not in LOSSY:
        return data, q_hi, (cap_bytes is not None and len(data) > cap_bytes), tries

    lo, hi = q_min, q_hi - 1
    best = None
    if hint is not None and lo <= hint <= hi:
        d = encode(img, fmt, hint)
        tries += 1
        if len(d) <= cap_bytes:
            best = (d, hint)
            lo = hint + 1
        else:
            hi = hint - 1
    while lo <= hi and tries < 8:
        mid = (lo + hi) // 2
        d = encode(img, fmt, mid)
        tries += 1
        if len(d) <= cap_bytes:
            best = (d, mid)
            lo = mid + 1
        else:
            hi = mid - 1
    if best:
        return best[0], best[1], False, tries
    d = encode(img, fmt, q_min)
    return d, q_min, len(d) > cap_bytes, tries + 1
