"""Сбор исходников: файлы, папки, архивы; отсев лишнего, дубликаты, быстрая проверка заголовков."""
from __future__ import annotations

import hashlib
import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image

from . import pipeline  # noqa: F401  (регистрирует HEIC и лимит пикселей)
from .archive import ARCHIVE_EXT, ArchiveError, extract
from .pipeline import HEIF_OK

IMAGE_EXT = {".jpg", ".jpeg", ".jpe", ".jfif", ".png", ".webp", ".tif", ".tiff",
             ".bmp", ".avif", ".heic", ".heif"}
SKIP_DIR_PREFIX = ("PhotoPack_", ".", "__MACOSX")


@dataclass
class Source:
    path: Path
    parents: tuple  # папки относительно перетащенной папки/архива (товар и структура вывода)
    product: str | None
    display: str = ""  # как показывать человеку (для архива: «архив.zip › папка/файл»)
    size: int = 0
    px: tuple | None = None
    mode: str | None = None
    fmt: str | None = None


@dataclass
class Collected:
    sources: list = field(default_factory=list)
    skipped: list = field(default_factory=list)     # (как показать, причина)
    duplicates: list = field(default_factory=list)  # (как показать, дубликат чего)
    broken: list = field(default_factory=list)      # (как показать, ошибка)
    archives: list = field(default_factory=list)    # (архив, сколько фото внутри)
    temp_dirs: list = field(default_factory=list)   # удалить после обработки

    def cleanup(self) -> None:
        for d in self.temp_dirs:
            shutil.rmtree(d, ignore_errors=True)
        self.temp_dirs = []


def _scan_dir(c: Collected, root: Path, root_name: str, prefix: str, in_archive: bool):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith(SKIP_DIR_PREFIX))
        for fn in sorted(filenames):
            f = Path(dirpath) / fn
            rel = f.parent.relative_to(root).parts
            parents = rel if rel else (root_name,)
            # как показывать: «архив.zip › папка/1.jpg» или «Фото/папка/1.jpg» (от перетащенной папки)
            shown = (prefix or f"{root.name}/") + str(f.relative_to(root)).replace("\\", "/")
            _add(c, f, parents, parents[-1], shown, in_archive)


def _scan(inputs: list[str]) -> Collected:
    c = Collected()
    for raw in inputs:
        p = Path(raw)
        if not p.exists():
            c.skipped.append((str(p), "не найден"))
        elif p.is_dir():
            _scan_dir(c, p, p.name, "", False)
        else:
            _add(c, p, (), None, p.name, False)
    return c


def _add(c: Collected, f: Path, parents: tuple, product: str | None, shown: str, in_archive: bool):
    ext = f.suffix.lower()
    if ext in ARCHIVE_EXT:
        if in_archive:
            c.skipped.append((shown, "архив внутри архива — распакуйте его отдельно"))
            return
        try:
            tmp, root = extract(f)
        except ArchiveError as e:
            c.skipped.append((shown, str(e)))
            return
        c.temp_dirs.append(tmp)
        before = len(c.sources)
        name = root.name if root != tmp else f.stem
        _scan_dir(c, root, name, f"{f.name} › ", True)
        c.archives.append((shown, len(c.sources) - before))
    elif ext in (".heic", ".heif") and not HEIF_OK:
        c.skipped.append((shown, "для HEIC установите pillow-heif"))
    elif ext in IMAGE_EXT:
        c.sources.append(Source(f, parents, product, shown, size=f.stat().st_size))
    elif f.name not in ("Thumbs.db", "desktop.ini", ".DS_Store"):
        c.skipped.append((shown, "не картинка"))


def _sha1(path: Path) -> str:
    h = hashlib.sha1()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _dedupe(c: Collected):
    by_size: dict[int, list] = {}
    for s in c.sources:
        by_size.setdefault(s.size, []).append(s)
    drop = set()
    for group in by_size.values():
        if len(group) < 2:
            continue
        seen: dict[str, Source] = {}
        # оригиналом считаем файл с самым коротким именем («1.jpg», а не «1 копия.jpg»)
        for s in sorted(group, key=lambda s: (len(s.path.name), s.display)):
            h = _sha1(s.path)
            if h in seen:
                c.duplicates.append((s.display, seen[h].display))
                drop.add(id(s))
            else:
                seen[h] = s
    c.sources = [s for s in c.sources if id(s) not in drop]


def _headers(c: Collected):
    """Читает только заголовки — без декодирования пикселей."""
    ok = []
    for s in c.sources:
        try:
            with Image.open(s.path) as im:
                s.px, s.mode, s.fmt = im.size, im.mode, im.format
                try:
                    o = im.getexif().get(0x0112)
                    if o in (5, 6, 7, 8):
                        s.px = (s.px[1], s.px[0])
                except Exception:
                    pass
            ok.append(s)
        except Image.DecompressionBombError:
            c.broken.append((s.display, "слишком большое изображение (больше 250 мегапикселей)"))
        except Exception:
            c.broken.append((s.display, "файл повреждён или это не картинка"))
    c.sources = ok


def collect(inputs: list[str]) -> Collected:
    c = _scan(inputs)
    try:
        _dedupe(c)
        _headers(c)
    except BaseException:
        c.cleanup()
        raise
    return c
