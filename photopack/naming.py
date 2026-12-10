"""Транслит и SEO-дружелюбные имена файлов."""
from __future__ import annotations

import re

_TR = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e", "ж": "zh",
    "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o",
    "п": "p", "р": "r", "с": "s", "т": "t", "у": "u", "ф": "f", "х": "h", "ц": "ts",
    "ч": "ch", "ш": "sh", "щ": "shch", "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu",
    "я": "ya", "і": "i", "ї": "yi", "є": "ye", "ґ": "g",
}


def slugify(text: str, fallback: str = "image") -> str:
    s = "".join(_TR.get(ch, ch) for ch in text.lower())
    s = re.sub(r"[^a-z0-9]+", "-", s).strip("-")
    s = re.sub(r"-{2,}", "-", s)
    return s[:80].strip("-") or fallback


def base_name(product: str | None, stem: str) -> str:
    """Внутри папки товара: <товар>-<имя файла>; одиночный файл: <имя файла>."""
    st = slugify(stem)
    if product:
        pr = slugify(product, "product")
        return pr if st == pr else f"{pr}-{st}"
    return st
