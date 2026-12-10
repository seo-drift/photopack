"""Обработка одного фото: чтение → поворот → sRGB → обрезка полей → геометрия → кодирование.

Функция process_file() выполняется в отдельном процессе, поэтому принимает
и возвращает только простые типы (dict / str / int).
"""
from __future__ import annotations

import io
import os
import time
from pathlib import Path

from PIL import Image, ImageChops, ImageCms, ImageFilter, ImageOps, ImageStat

from . import watermark as wmark
from .encoders import EXT, encode, encode_capped, encode_smart, fidelity, prepare, resolve_formats

RESAMPLE = Image.LANCZOS
Image.MAX_IMAGE_PIXELS = 250_000_000  # защита от «бомб», ~250 МП

try:  # HEIC/HEIF с iPhone — если установлен pillow-heif
    from pillow_heif import register_heif_opener
    register_heif_opener()
    HEIF_OK = True
except Exception:  # pragma: no cover
    HEIF_OK = False

_SRGB = None
_HINTS: dict[tuple[str, str], int] = {}  # (тип, формат) -> качество с прошлых фото (в рамках процесса)


def _srgb():
    global _SRGB
    if _SRGB is None:
        _SRGB = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB"))
    return _SRGB


def parse_aspect(a) -> float | None:
    if not a:
        return None
    w, h = str(a).replace("x", ":").split(":")
    return float(w) / float(h)


def hex_rgb(s: str) -> tuple[int, int, int]:
    s = s.lstrip("#")
    return tuple(int(s[i:i + 2], 16) for i in (0, 2, 4))


# ---------------------------------------------------------------- геометрия

def content_scale(W: int, H: int, src_w: int, src_h: int, v: dict) -> float:
    """Во сколько раз меняется сам товар (а не рамка): <1 — уменьшение, >1 — увеличение."""
    r = parse_aspect(v["aspect"]) if v["fit"] in ("contain", "cover") else None
    if r and v["fit"] == "cover":
        return max(W / src_w, H / src_h)
    if r and v["fit"] == "contain":
        pad = float(v["padding"])
        return min(W * (1 - 2 * pad) / src_w, H * (1 - 2 * pad) / src_h)
    return W / src_w


def plan_widths(src_w: int, src_h: int, v: dict, upscaled: list | None = None):
    """-> (kept: [(W, H)], skipped: [W]).

    Без увеличения исходника, если у типа не включено "upscale" (во сколько раз можно увеличить максимум).
    upscaled — сюда добавляется (W, во сколько раз увеличено) для размеров, которые пришлось увеличить."""
    limit = max(1.0, float(v.get("upscale") or 0))
    r = parse_aspect(v["aspect"]) if v["fit"] in ("contain", "cover") else None
    pad = float(v["padding"]) if v["fit"] == "contain" else 0.0
    kept, skipped, seen = [], [], set()
    for W in sorted(set(v["widths"]), reverse=True):
        Wt = src_w if W == 0 else W
        H = max(1, round(Wt / r)) if r else max(1, round(Wt * src_h / src_w))
        s = content_scale(Wt, H, src_w, src_h, v)
        if W != 0 and s > limit + 0.0001:
            skipped.append(W)
            continue
        if W != 0 and s > 1.0001 and upscaled is not None:
            upscaled.append((W, s))
        if (Wt, H) not in seen:
            seen.add((Wt, H))
            kept.append((Wt, H))
    return kept, skipped


def smart_centering(src: Image.Image, ratio: float) -> tuple[float, float]:
    """Куда сдвинуть окно обрезки: туда, где больше деталей (сумма контуров), а не однотонный фон."""
    small = src.convert("L")
    small.thumbnail((256, 256), Image.BILINEAR)
    edges = small.filter(ImageFilter.FIND_EDGES)
    w, h = edges.size
    if w / h > ratio:  # лишнее по ширине — двигаем окно по горизонтали
        prof = list(edges.resize((w, 1), Image.BOX).getdata())
        win = max(1, round(h * ratio))
        axis = 0
    else:
        prof = list(edges.resize((1, h), Image.BOX).getdata())
        win = max(1, round(w / ratio))
        axis = 1
    n = len(prof)
    if win >= n:
        return (0.5, 0.5)
    s = sum(prof[:win])
    best, best_i = s, 0
    for i in range(1, n - win + 1):
        s += prof[i + win - 1] - prof[i - 1]
        if s > best:
            best, best_i = s, i
    frac = best_i / (n - win)
    # не уходим в край без нужды: при почти равной детальности остаёмся ближе к центру
    center = sum(prof[(n - win) // 2:(n - win) // 2 + win])
    if center >= best * 0.97:
        frac = 0.5
    return (frac, 0.5) if axis == 0 else (0.5, frac)


def render_first(src: Image.Image, W: int, H: int, v: dict) -> Image.Image:
    r = parse_aspect(v["aspect"]) if v["fit"] in ("contain", "cover") else None
    if r and v["fit"] == "cover":
        c = smart_centering(src, W / H) if v.get("crop_focus") == "auto" else (0.5, 0.5)
        return ImageOps.fit(src, (W, H), RESAMPLE, centering=c)
    if r and v["fit"] == "contain":
        pad = float(v["padding"])
        s = min(W * (1 - 2 * pad) / src.width, H * (1 - 2 * pad) / src.height)
        cw, ch = max(1, round(src.width * s)), max(1, round(src.height * s))
        content = src if (cw, ch) == src.size else src.resize((cw, ch), RESAMPLE, reducing_gap=3.0)
        if v["background"] == "transparent":
            canvas = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        else:
            # фон фото почти совпадает с фоном профиля (студийный «почти белый») — поля тем же цветом, без ступеньки
            canvas = Image.new("RGB", (W, H), src.info.get("edge_bg") or near_bg(src, hex_rgb(v["background"])))
        off = ((W - cw) // 2, (H - ch) // 2)
        if content.mode == "RGBA":
            canvas.paste(content, off, content)
        else:
            canvas.paste(content, off)
        return canvas
    if (W, H) == src.size:
        return src
    return src.resize((W, H), RESAMPLE, reducing_gap=3.0)


SHARPEN = {
    "light": ImageFilter.UnsharpMask(radius=0.6, percent=40, threshold=2),   # слегка: обычные товары
    "strong": ImageFilter.UnsharpMask(radius=1.0, percent=90, threshold=1),  # сильнее: ювелирка, мелкие детали
}


def sharpen_level(v: dict) -> str | None:
    """"sharpen" в профиле: false — нет, true — слегка (как до 1.2), "strong" — сильнее."""
    s = v.get("sharpen")
    return "strong" if s == "strong" else "light" if s else None


def sharpen(img: Image.Image, level: str = "light") -> Image.Image:
    f = SHARPEN[level]
    if img.mode == "RGBA":
        rgb = img.convert("RGB").filter(f)
        rgb.putalpha(img.getchannel("A"))
        return rgb
    return img.filter(f)


# ---------------------------------------------------------------- цвет и поля

def normalize_color(img: Image.Image, warnings: list) -> Image.Image:
    icc = img.info.get("icc_profile")
    mode = img.mode

    if mode == "CMYK":
        if icc:
            try:
                prof = ImageCms.ImageCmsProfile(io.BytesIO(icc))
                return ImageCms.profileToProfile(img, prof, _srgb(), outputMode="RGB")
            except Exception:
                warnings.append("CMYK-профиль не прочитан, перевод в RGB упрощённый")
        else:
            warnings.append("CMYK без профиля, перевод в RGB упрощённый")
        return img.convert("RGB")

    if mode in ("P", "PA"):
        img = img.convert("RGBA")
    elif mode == "LA":
        img = img.convert("RGBA")
    elif mode in ("L", "1"):
        img = img.convert("RGB")
        icc = None  # профиль серого к RGB не применим
    elif mode not in ("RGB", "RGBA"):
        warnings.append(f"Нестандартный режим {mode}, конвертирован в RGB")
        img = img.convert("RGBA" if "A" in mode else "RGB")
        icc = None

    if img.mode == "RGBA" and img.getchannel("A").getextrema()[0] == 255:
        img = img.convert("RGB")  # альфа не используется — выкидываем

    if icc:
        try:
            prof = ImageCms.ImageCmsProfile(io.BytesIO(icc))
            desc = (ImageCms.getProfileDescription(prof) or "").lower()
            if "srgb" not in desc:
                img = ImageCms.profileToProfile(img, prof, _srgb(), outputMode=img.mode)
        except Exception:
            warnings.append("Цветовой профиль не прочитан, оставлены цвета как есть")
    return img


def edge_color(rgb: Image.Image) -> tuple[int, int, int] | None:
    """Цвет фона по краям кадра, если края однотонные (студийный фон), иначе None."""
    w, h = rgb.size
    k = max(2, min(w, h) // 50)
    strips = [rgb.crop((0, 0, w, k)), rgb.crop((0, h - k, w, h)), rgb.crop((0, 0, k, h)), rgb.crop((w - k, 0, w, h))]
    meds, devs = [], []
    for s in strips:
        st = ImageStat.Stat(s)
        meds.append(st.median)
        devs.append(max(st.stddev))
    if max(devs) > 10:
        return None
    col = tuple(sorted(m[c] for m in meds)[1] for c in range(3))  # медиана по 4 краям
    if max(max(abs(m[c] - col[c]) for c in range(3)) for m in meds) > 12:
        return None  # края разного цвета (градиент, интерьер)
    return col


def near_bg(img: Image.Image, bg: tuple[int, int, int]) -> tuple[int, int, int]:
    """Цвет полей при «вписать» без обрезки: если края фото однотонные и близки к фону профиля
    (серый студийный #f2f2f2 при белом фоне) — цвет краёв фото, иначе фон профиля."""
    if img.mode != "RGB":
        return bg
    small = img.copy()
    small.thumbnail((400, 400), Image.BILINEAR)
    edge = edge_color(small.filter(ImageFilter.BoxBlur(1)))
    if edge and max(abs(a - b) for a, b in zip(edge, bg)) <= 24:
        return edge
    return bg


def trim(img: Image.Image, bg: tuple[int, int, int], threshold: int) -> Image.Image:
    """Обрезает однотонные поля (и прозрачные). Цвет полей берётся с краёв фото, если они однотонные,
    иначе — цвет фона профиля bg. Работает по уменьшенной копии."""
    small = img.copy()
    small.thumbnail((800, 800), Image.BILINEAR)
    kx, ky = img.width / small.width, img.height / small.height
    if small.mode == "RGBA":
        base = Image.new("RGBA", small.size, bg + (255,))
        rgb = Image.alpha_composite(base, small).convert("RGB")
    else:
        rgb = small.convert("RGB")
    rgb = rgb.filter(ImageFilter.BoxBlur(1))  # шум матрицы не должен считаться «товаром»
    edge = edge_color(rgb) if small.mode != "RGBA" else None
    ref = edge or bg
    diff = ImageChops.difference(rgb, Image.new("RGB", small.size, ref)).convert("L")
    bbox = diff.point(lambda p: 255 if p > threshold else 0).getbbox()
    if not bbox:
        return img
    l, t, r, b = bbox
    box = (max(0, int((l - 1) * kx)), max(0, int((t - 1) * ky)),
           min(img.width, int((r + 1) * kx + 0.999)), min(img.height, int((b + 1) * ky + 0.999)))
    if (box[2] - box[0]) * (box[3] - box[1]) >= 0.98 * img.width * img.height:
        return img
    out = img.crop(box)
    if edge and max(abs(a - b) for a, b in zip(edge, bg)) <= 24:
        out.info["edge_bg"] = edge
    return out


# ---------------------------------------------------------------- чтение

def needed_px(variants: list[dict]) -> int | None:
    """Минимальная сторона, которую нужно декодировать (для JPEG draft)."""
    need = 0
    for v in variants:
        if 0 in v["widths"]:
            return None
        r = parse_aspect(v["aspect"]) if v["fit"] in ("contain", "cover") else None
        for W in v["widths"]:
            n = max(W, W / r) if r else W
            if v["trim"]:
                n *= 1.5  # после обрезки полей пикселей станет меньше
            need = max(need, int(n + 0.5))
    return need or None


def open_image(path: str, need: int | None):
    img = Image.open(path)
    src_format = img.format
    orig_size = img.size
    if need and src_format in ("JPEG", "MPO"):
        try:
            img.draft(None, (need, need))  # быстрое декодирование сразу в уменьшенном масштабе
        except Exception:
            pass
    img = ImageOps.exif_transpose(img)
    return img, src_format, orig_size


# ---------------------------------------------------------------- кодирование типа картинки

def variant_cap(v: dict, mode: str) -> int | None:
    """Лимит веса в байтах. Режим «quality» — лимиты не применяются."""
    if mode == "quality" or not v.get("max_kb"):
        return None
    return int(v["max_kb"] * 1024)


UPSCALED_MARK = "ℹ"  # замечание-информация, а не проблема


def fmt_x(s: float) -> str:
    return f"{s:.2f}".rstrip("0").rstrip(".").replace(".", ",")


def render_variant(base, kept, v, formats, levels, qmin, cap, bg, only=None, wm=None, mode="weight"):
    """Каскад размеров одного типа картинки.

    yield (W, H, fmt, data, q, over, image).
    Качество подбирается на самом крупном размере и переносится на меньшие:
    weight — под лимит КБ; smart — наименьшее без видимых потерь (цель levels["target"]); quality — как задано.
    levels["lossless"] — WebP без потерь; если не влез в лимит — качество уровня (95).
    only=(W, fmt) — вернуть только этот файл (для предпросмотра), качество считается так же, как в пачке.
    """
    q_used: dict[str, int | None] = {}
    prev = None
    for i, (W, H) in enumerate(kept):
        frame = render_first(base, W, H, v) if prev is None else prev.resize((W, H), RESAMPLE)
        prev = frame
        target = only is None or W == only[0]
        if not target and i > 0:
            continue
        s = content_scale(W, H, base.width, base.height, v)
        up = s > 1.0001
        # резкость: после сильного уменьшения (если включена) и всегда после увеличения — убирает «мыло»
        lvl = sharpen_level(v)
        if lvl and (s < 0.9 or up):
            shown = sharpen(frame, lvl)
        elif up:
            shown = sharpen(frame, "light")
        else:
            shown = frame
        if wm and v.get("watermark"):
            shown = wmark.apply(shown, wm)  # на готовый кадр: каскад уменьшения идёт без знака
        for fmt in formats:
            if only is not None and fmt != only[1]:
                continue
            im_f = prepare(shown, fmt, bg)
            q_hi = levels.get(fmt)
            over = False
            if i == 0:
                hint = _HINTS.get((v["key"], fmt))
                data = encode(im_f, fmt, None) if fmt == "png" or (levels.get("lossless") and fmt == "webp") else None
                if data is not None and (fmt == "png" or cap is None or len(data) <= cap):
                    q = None  # PNG или WebP без потерь, влезло в лимит
                elif mode == "smart" and levels.get("target") and not levels.get("lossless")                         and fmt == formats[0]:  # запасные форматы (JPEG рядом с WebP) — по уровню, без поиска
                    data, q, over, _ = encode_smart(im_f, fmt, q_hi, qmin.get(fmt, 40), cap,
                                                    float(levels["target"]), hint)
                    _HINTS[(v["key"], fmt)] = q
                else:
                    data, q, over, _ = encode_capped(im_f, fmt, q_hi, qmin.get(fmt, 40), cap, hint)
                    if cap is not None:
                        _HINTS[(v["key"], fmt)] = q
                q_used[fmt] = q
            else:
                q = q_used.get(fmt, q_hi)
                data = encode(im_f, fmt, q)
            if target:
                yield W, H, fmt, data, q, over, im_f
        if only is not None and W == only[0]:
            return


def preview(src: str, v: dict, levels: dict, qmin: dict, mode: str = "weight",
            width: int | None = None, fmt: str | None = None, wm: dict | None = None) -> dict:
    """Один файл так, как его сделает пачка: для вкладки «Проверка на фото»."""
    warnings: list = []
    img, src_format, orig_size = open_image(src, needed_px([v]))
    img = normalize_color(img, warnings)
    img.info = {}
    bg = hex_rgb(v["background"]) if v["background"] != "transparent" else (255, 255, 255)
    base = trim(img, bg, int(v["trim_threshold"])) if v["trim"] else img
    kept, skipped = plan_widths(base.width, base.height, v)
    formats = resolve_formats(v["formats"], src_format, img.mode == "RGBA")
    info = {"src_px": orig_size, "src_bytes": os.path.getsize(src), "widths": [k[0] for k in kept],
            "skipped": skipped, "formats": formats, "warnings": warnings, "source": img}
    if not kept:
        info["error"] = "Исходник слишком мал для всех размеров этого типа"
        return info
    W = width if width in info["widths"] else kept[0][0]
    f = fmt if fmt in formats else formats[0]
    cap = variant_cap(v, mode)
    _HINTS.pop((v["key"], f), None)  # без подсказок с прошлых фото — честный результат
    for W_, H_, f_, data, q, over, im in render_variant(base, kept, v, formats, levels, qmin, cap, bg, only=(W, f), wm=wm,
                                                        mode=mode):
        info.update(w=W_, h=H_, fmt=f_, data=data, q=q, over=over, bytes=len(data), cap=cap, base=base,
                    ref=im, fidelity=fidelity(im, data) if q is not None else 99.0)
    return info


# ---------------------------------------------------------------- главный вход

def process_file(task: dict) -> dict:
    t0 = time.perf_counter()
    res = {"id": task["id"], "src": task["src"], "display": task.get("display") or task["src"],
           "ok": False, "warnings": [],
           "outputs": [], "error": None, "src_bytes": 0, "src_px": None}
    try:
        res["src_bytes"] = os.path.getsize(task["src"])
        variants = task["variants"]
        levels = task["quality"]
        qmin = task["quality_min"]
        warnings = res["warnings"]

        img, src_format, orig_size = open_image(task["src"], needed_px(variants))
        res["src_px"] = f"{orig_size[0]}x{orig_size[1]}"
        img = normalize_color(img, warnings)
        img.info = {}  # без EXIF/GPS/старого ICC в результатах
        has_alpha = img.mode == "RGBA"

        trimmed: dict = {}
        for v in variants:
            bg = hex_rgb(v["background"]) if v["background"] != "transparent" else (255, 255, 255)
            base = img
            if v["trim"]:
                key = (bg, v["trim_threshold"])
                if key not in trimmed:
                    trimmed[key] = trim(img, bg, int(v["trim_threshold"]))
                base = trimmed[key]

            ups: list = []
            kept, skipped = plan_widths(base.width, base.height, v, ups)
            if skipped:
                warnings.append(f"{v['title']}: исходник мал для {', '.join(map(str, sorted(skipped)))} px — эти размеры пропущены"
                                + (f" (нужно увеличить больше чем в {fmt_x(v['upscale'])} раза — это выше потолка из настроек)" if v.get("upscale") else ""))
            if ups:
                warnings.append(f"{UPSCALED_MARK} {v['title']}: исходник увеличен для {', '.join(str(w) for w, _ in sorted(ups))} px "
                                f"(до ×{fmt_x(max(s for _, s in ups))})")
            if not kept:
                continue

            formats = resolve_formats(v["formats"], src_format, has_alpha)
            cap = variant_cap(v, task.get("mode", "weight"))
            out_dir = Path(task["dirs"][v["key"]])
            out_dir.mkdir(parents=True, exist_ok=True)

            for W, H, fmt, data, q, over, _ in render_variant(base, kept, v, formats, levels, qmin, cap, bg,
                                                               wm=task.get("watermark"), mode=task.get("mode", "weight")):
                fname = task["naming"].format(name=task["name"], variant=v["key"], w=W, h=H,
                                              sku=task.get("sku") or task["name"])
                path = out_dir / f"{fname}.{EXT[fmt]}"
                path.write_bytes(data)
                res["outputs"].append({
                    "variant": v["key"], "w": W, "h": H, "fmt": fmt, "q": q,
                    "bytes": len(data), "over": over, "path": str(path),
                })
                if over:
                    warnings.append(f"{v['title']} {W} px {fmt}: не влез в {v['max_kb']} КБ даже при минимальном качестве")
                if levels.get("lossless") and fmt == "webp" and q is not None and W == kept[0][0]:
                    warnings.append(f"{UPSCALED_MARK} {v['title']}: без потерь не влезает в {v['max_kb']} КБ — "
                                    f"сохранено с качеством {q}")
        res["ok"] = True
    except Exception as e:  # одна плохая картинка не останавливает пачку
        res["error"] = f"{type(e).__name__}: {e}"
    res["seconds"] = round(time.perf_counter() - t0, 3)
    return res
