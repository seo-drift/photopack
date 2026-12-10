"""Профили обработки: загрузка встроенных и пользовательских, применение переопределений."""
from __future__ import annotations

import copy
import json
import re
import sys
from pathlib import Path

from .watermark import POSITIONS as WM_POSITIONS
from .watermark import normalize as wm_normalize

FORMATS = ("webp", "jpeg", "avif", "png", "same")
FITS = ("contain", "cover", "none")
LAYOUTS = ("by_product", "by_size", "flat")
LEVELS = ("light", "economy", "balance", "high", "quality", "lossless")

VARIANT_DEFAULTS = {
    "title": None,
    "widths": [],
    "aspect": None,
    "fit": "none",
    "padding": 0.0,
    "background": "#ffffff",
    "trim": False,
    "trim_threshold": 12,
    "formats": ["webp"],
    "max_kb": None,
    "sharpen": False,
    "usage": "",
    "sizes": "100vw",
    "crop_focus": "center",  # для fit=cover: center / auto (по деталям)
    "watermark": False,      # ставить водяной знак профиля на этот тип
    "upscale": 0,            # 0 — маленький исходник не увеличивать; 1.5 — увеличивать, но не больше чем в 1,5 раза
}

REPORTS_DEFAULT = {"csv": True, "html": True, "code": True, "readme": True}


class ProfileError(ValueError):
    pass


def _resource_dir() -> Path:
    # PyInstaller кладёт данные в sys._MEIPASS
    base = getattr(sys, "_MEIPASS", None)
    return Path(base) / "photopack" if base else Path(__file__).resolve().parent


def load_builtin() -> dict:
    with open(_resource_dir() / "presets.json", encoding="utf-8") as f:
        return json.load(f)


def list_profiles() -> list[tuple[str, str, str]]:
    data = load_builtin()
    return [(k, p["title"], p.get("description", "")) for k, p in data["profiles"].items()]


def load_profile(name_or_path: str) -> dict:
    """Имя встроенного профиля или путь к .json / .photopack."""
    data = load_builtin()
    p = Path(name_or_path)
    if p.suffix.lower() in (".json", ".photopack") and p.exists():
        with open(p, encoding="utf-8") as f:
            prof = json.load(f)
        prof.setdefault("title", p.stem)
    elif name_or_path in data["profiles"]:
        prof = copy.deepcopy(data["profiles"][name_or_path])
    else:
        names = ", ".join(data["profiles"])
        raise ProfileError(f"Профиль «{name_or_path}» не найден. Доступны: {names}")

    prof.setdefault("layout", "by_product")
    prof.setdefault("naming", "{name}_{variant}_{w}")
    prof.setdefault("level", "balance")
    prof.setdefault("url_prefix", "/images/")
    prof.setdefault("folders", "key")  # имена папок: key (латиница, удобно для сайта) / title (по-русски)
    prof.setdefault("mode", "weight")  # weight — под max_kb; smart — наименьший вес без видимых потерь; quality — как задано
    prof.setdefault("locked", False)   # закреплён: на главном экране только «перетащи» и «сделать»
    prof["reports"] = {**REPORTS_DEFAULT, **prof.get("reports", {})}
    prof["watermark"] = wm_normalize(prof.get("watermark"))
    prof.setdefault("quality_levels", {})
    prof["quality_levels"] = {k: {**data["quality_levels"][k], **prof["quality_levels"].get(k, {})}
                              for k in data["quality_levels"]}
    prof["quality_min"] = {**data["quality_min"], **prof.get("quality_min", {})}
    prof["variants"] = [_norm_variant(v) for v in prof.get("variants", [])]
    validate(prof)
    return prof


def _norm_variant(v: dict) -> dict:
    out = dict(VARIANT_DEFAULTS)
    # какой HTML-код делать: picture (srcset), link (зум), meta (og:image), none
    if "code" not in v:
        out["code"] = ("meta" if v.get("key") == "og" else "link" if v.get("key") == "zoom"
                       else "picture" if "sizes" in v else "none")
    out.update(v)
    out["title"] = out["title"] or out["key"]
    out["formats"] = [("jpeg" if f in ("jpg",) else f) for f in out["formats"]]
    return out


def validate(prof: dict) -> None:
    if prof["layout"] not in LAYOUTS:
        raise ProfileError(f"layout должен быть одним из {LAYOUTS}")
    if prof.get("folders", "key") not in ("key", "title"):
        raise ProfileError("folders должен быть key или title")
    if prof.get("mode", "weight") not in ("weight", "smart", "quality"):
        raise ProfileError("mode должен быть weight, smart или quality")
    try:
        prof["naming"].format(name="x", variant="y", w=1, h=1, sku="z")
    except (KeyError, IndexError, ValueError):
        raise ProfileError("Шаблон имени: можно использовать только {name}, {sku}, {variant}, {w}, {h}") from None
    wm = prof.get("watermark") or {}
    if wm:
        if wm.get("position") not in WM_POSITIONS:
            raise ProfileError(f"Водяной знак: position — одно из {WM_POSITIONS}")
        if not 0 <= float(wm.get("opacity", 0.4)) <= 1:
            raise ProfileError("Водяной знак: opacity — от 0 до 1")
        if not 0.02 <= float(wm.get("size", 0.22)) <= 1:
            raise ProfileError("Водяной знак: size — доля ширины кадра от 0.02 до 1")
    if not str(prof["naming"]).strip() or any(ch in prof["naming"] for ch in '\\/:*?"<>|'):
        raise ProfileError("Шаблон имени пустой или содержит недопустимые символы \\ / : * ? \" < > |")
    if prof["level"] not in LEVELS:
        raise ProfileError(f"level должен быть одним из {LEVELS}")
    if not prof["variants"]:
        raise ProfileError("В профиле нет ни одного типа картинок (variants)")
    keys = set()
    for v in prof["variants"]:
        k = v.get("key")
        if not k:
            raise ProfileError("У типа картинки нет ключа (key)")
        if not re.fullmatch(r"[a-z0-9_-]+", k):
            raise ProfileError(f"Ключ «{k}»: только латиница в нижнем регистре, цифры, «-» и «_»")
        if v.get("sharpen", False) not in (True, False, "strong"):
            raise ProfileError(f"{k}: sharpen — false (нет), true (слегка) или \"strong\" (сильнее)")
        up = v.get("upscale") or 0
        if not isinstance(up, (int, float)) or not (up == 0 or 1 <= up <= 4):
            raise ProfileError(f"{k}: upscale — 0 (не увеличивать) или во сколько раз максимум, от 1 до 4")
        if v.get("crop_focus", "center") not in ("center", "auto"):
            raise ProfileError(f"{k}: crop_focus — center или auto")
        if k in keys:
            raise ProfileError(f"Ключ «{k}» повторяется")
        keys.add(k)
        if not v["widths"] or any((not isinstance(w, int)) or w < 0 for w in v["widths"]):
            raise ProfileError(f"{k}: widths — список целых ширин (0 = исходная)")
        if v["fit"] not in FITS:
            raise ProfileError(f"{k}: fit должен быть одним из {FITS}")
        for f in v["formats"]:
            if f not in FORMATS:
                raise ProfileError(f"{k}: неизвестный формат «{f}»")
        if not 0 <= float(v["padding"]) < 0.5:
            raise ProfileError(f"{k}: padding — доля от 0 до 0.5")
        if v["aspect"]:
            try:
                a, b = str(v["aspect"]).replace("x", ":").split(":")
                if float(a) <= 0 or float(b) <= 0:
                    raise ValueError
            except ValueError:
                raise ProfileError(f"{k}: aspect в виде «1:1», «3:4», «1200:630»") from None


def normalize(prof: dict) -> dict:
    """Довести профиль (например, из редактора) до полного вида и проверить."""
    data = load_builtin()
    prof = copy.deepcopy(prof)
    prof.setdefault("title", "Мой профиль")
    for k, dv in (("layout", "by_product"), ("naming", "{name}_{variant}_{w}"), ("level", "balance"),
                  ("url_prefix", "/images/"), ("folders", "key"), ("mode", "weight"), ("locked", False)):
        prof.setdefault(k, dv)
    prof.setdefault("quality_levels", data["quality_levels"])
    prof.setdefault("quality_min", data["quality_min"])
    prof["reports"] = {**REPORTS_DEFAULT, **prof.get("reports", {})}
    prof["watermark"] = wm_normalize(prof.get("watermark"))
    prof["variants"] = [_norm_variant(v) for v in prof.get("variants", [])]
    validate(prof)
    return prof


def save_profile_file(prof: dict, path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(prof, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def apply_overrides(prof: dict, *, only=None, level=None, formats=None,
                    add_avif=False, no_limit=False, layout=None, mode=None, watermark=None,
                    upscale=None) -> dict:
    prof = copy.deepcopy(prof)
    # выключенные в редакторе типы не делаем (в файле профиля они остаются)
    prof["variants"] = [v for v in prof["variants"] if not v.get("disabled")]
    if mode:
        prof["mode"] = mode
    if only:
        wanted = [k.strip() for k in only.split(",") if k.strip()]
        known = [v["key"] for v in prof["variants"]]
        bad = [k for k in wanted if k not in known]
        if bad:
            raise ProfileError(f"Нет таких типов: {', '.join(bad)}. Есть: {', '.join(known)}")
        prof["variants"] = [v for v in prof["variants"] if v["key"] in wanted]
    if level:
        prof["level"] = level
    if formats:
        fl = [("jpeg" if f == "jpg" else f) for f in formats.split(",") if f]
        for v in prof["variants"]:
            v["formats"] = fl
    if add_avif:
        for v in prof["variants"]:
            if "webp" in v["formats"] and "avif" not in v["formats"]:
                v["formats"].insert(0, "avif")
    if upscale is not None:  # --upscale 1.5: увеличивать маленькие исходники во всех типах
        for v in prof["variants"]:
            v["upscale"] = upscale
    if no_limit:
        for v in prof["variants"]:
            v["max_kb"] = None
    if layout:
        prof["layout"] = layout
    if watermark:  # путь к картинке или текст; ставится на типы с "watermark": true
        from .watermark import encode_file
        p = Path(watermark)
        if p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp") and p.exists():
            prof["watermark"] = {**prof["watermark"], "image": encode_file(p), "text": ""}
        else:
            prof["watermark"] = {**prof["watermark"], "image": None, "text": watermark}
    validate(prof)
    return prof
