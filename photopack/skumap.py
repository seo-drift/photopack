"""Таблица артикулов (Excel .xlsx или .csv): папка/файл с фото → артикул и название товара.

Колонки определяются по заголовкам (регистр не важен):
  что ищем   — «папка», «файл», «фото», «имя», «folder», «file», «photo»;
  артикул    — «артикул», «sku», «код», «article», «vendor code»;
  название   — «название», «наименование», «товар», «name», «title».
Без узнаваемых заголовков: 1-я колонка — папка/файл, 2-я — артикул, 3-я — название.
Если колонки «папка/файл» нет, ищем по самому артикулу: папка «A-1024 Кресло» найдётся по артикулу «A-1024».

Как сопоставляется фото (по порядку): имя файла без расширения → имя папки товара →
имя папки начинается с ключа (дальше пробел, «_», «-» или конец).
"""
from __future__ import annotations

import csv
import re
from dataclasses import dataclass, field
from pathlib import Path

TABLE_EXT = {".xlsx", ".xlsm", ".csv"}
_KEY = ("папка", "файл", "фото", "имя", "каталог", "folder", "file", "photo", "image", "path")
_SKU = ("артикул", "sku", "код", "article", "vendor", "art")
_NAME = ("название", "наименование", "товар", "name", "title", "описание")


def _norm(s) -> str:
    s = str(s or "").strip().lower().replace("ё", "е")
    s = re.sub(r"\.(jpe?g|png|webp|tiff?|bmp|avif|heic|heif)$", "", s)
    return re.sub(r"\s+", " ", s)


@dataclass
class SkuTable:
    path: Path
    rows: dict = field(default_factory=dict)       # ключ → (артикул, название, исходный ключ)
    by_sku_only: bool = False                       # ключом служит сам артикул
    used: set = field(default_factory=set)
    columns: str = ""                               # как поняли колонки — показать человеку

    def lookup(self, product: str | None, stem: str):
        """→ (артикул, название, по чему нашли: 'file'|'folder') или None."""
        candidates = [(_norm(stem), "file")]
        if product:
            candidates.append((_norm(product), "folder"))
        for k, kind in candidates:
            if k in self.rows:
                self.used.add(k)
                return (*self.rows[k][:2], kind)
        if product:
            p = _norm(product)
            for k in sorted(self.rows, key=len, reverse=True):  # длинный ключ точнее: A-10241 раньше A-1024
                if p.startswith(k) and (len(p) == len(k) or p[len(k)] in " _-—.("):
                    self.used.add(k)
                    return (*self.rows[k][:2], "folder")
        return None

    def match(self, sources) -> tuple[list, list]:
        """Для экрана «Проверка»: (найденные [(показ, артикул)], не найденные [показ])."""
        self.used.clear()
        found, missing = [], []
        for s in sources:
            m = self.lookup(s.product, s.path.stem)
            (found.append((s.display, m[0])) if m else missing.append(s.display))
        return found, missing

    def unused(self) -> list[str]:
        return [self.rows[k][2] for k in self.rows if k not in self.used]


def _read_rows(path: Path) -> list[list[str]]:
    if path.suffix.lower() in (".xlsx", ".xlsm"):
        from openpyxl import load_workbook
        wb = load_workbook(path, read_only=True, data_only=True)
        try:
            ws = wb.worksheets[0]
            return [["" if c is None else str(c).strip() for c in r] for r in ws.iter_rows(values_only=True)]
        finally:
            wb.close()
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "cp1251"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=";,\t")
    except csv.Error:
        class dialect(csv.excel):  # noqa: N801 — свой класс, не портим общий csv.excel
            delimiter = ";"
    return [[c.strip() for c in r] for r in csv.reader(text.splitlines(), dialect)]


def _find(header: list[str], words, skip=()) -> int | None:
    for i, h in enumerate(header):
        if i in skip:
            continue
        hl = h.lower()
        if any(w in hl for w in words):
            return i
    return None


class SkuError(ValueError):
    pass


def load(path) -> SkuTable:
    path = Path(path)
    try:
        rows = [r for r in _read_rows(path) if any(c for c in r)]
    except Exception as e:
        raise SkuError(f"Не удалось прочитать таблицу {path.name}: {e}") from None
    if not rows:
        raise SkuError(f"Таблица {path.name} пустая")
    head = rows[0]
    ik = _find(head, _KEY)
    isku = _find(head, _SKU, skip={ik})
    iname = _find(head, _NAME, skip={ik, isku})
    t = SkuTable(path)
    if isku is not None or ik is not None:
        data = rows[1:]
        if isku is None:  # есть только «папка» — артикул во 2-й колонке
            isku = 1 if ik == 0 else 0
        if ik is None:
            t.by_sku_only = True
        cols = [f"артикул — «{head[isku]}»"]
        if ik is not None:
            cols.insert(0, f"папка/файл — «{head[ik]}»")
        if iname is not None:
            cols.append(f"название — «{head[iname]}»")
        t.columns = ", ".join(cols)
    else:
        ik, isku, iname = 0, 1, 2
        data = rows
        t.columns = "без заголовков: 1-я колонка — папка/файл, 2-я — артикул, 3-я — название"
    for r in data:
        r = r + [""] * 3
        sku = r[isku].strip()
        if not sku:
            continue
        key = sku if t.by_sku_only else r[ik].strip()
        name = r[iname].strip() if iname is not None and iname < len(r) else ""
        if key:
            t.rows.setdefault(_norm(key), (sku, name, key))
    if not t.rows:
        raise SkuError(f"В таблице {path.name} не нашлось ни одной строки с артикулом")
    return t
