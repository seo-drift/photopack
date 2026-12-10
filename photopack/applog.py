"""Лог в %APPDATA%\\PhotoPack\\logs и «отчёт для разработчика» — один zip."""
from __future__ import annotations

import json
import logging
import os
import platform
import sys
import time
import traceback
import zipfile
from pathlib import Path

from . import __version__

APP_DIR = Path(os.environ.get("APPDATA", Path.home())) / "PhotoPack"
LOG_DIR = APP_DIR / "logs"
KEEP_LOGS = 15

log = logging.getLogger("photopack")


def setup(kind: str = "gui") -> Path | None:
    """Файл лога на каждый запуск: photopack_<дата>_<время>.log; старые сверх KEEP_LOGS удаляются."""
    if log.handlers:
        return None
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        old = sorted(LOG_DIR.glob("photopack_*.log"))
        for f in old[:-KEEP_LOGS + 1] if len(old) >= KEEP_LOGS else []:
            f.unlink(missing_ok=True)
        path = LOG_DIR / f"photopack_{time.strftime('%Y-%m-%d_%H%M%S')}_{kind}.log"
        h = logging.FileHandler(path, encoding="utf-8")
    except OSError:
        return None
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%H:%M:%S"))
    log.addHandler(h)
    log.setLevel(logging.INFO)
    log.info("PhotoPack %s · %s · Python %s · %s", __version__, kind, platform.python_version(),
             "exe" if getattr(sys, "frozen", False) else "source")
    log.info("Windows %s · ядер %s", platform.version(), os.cpu_count())
    return path


def log_run(prof: dict, inputs, out_dir, results, tasks, col, elapsed: float, stopped: bool) -> None:
    ok = sum(1 for r in results if r["ok"])
    errs = [r for r in results if r["error"]]
    log.info("Пачка: профиль «%s», исходники %s → %s", prof.get("title"), list(inputs), out_dir)
    log.info("Итог: %d из %d фото за %.1f с%s, ошибок %d, из кэша %d, пропущено %d",
             ok, len(tasks), elapsed, " (остановлено)" if stopped else "", len(errs),
             sum(1 for r in results if r.get("cached")), len(col.skipped) + len(col.broken))
    for r in errs:
        log.warning("Ошибка: %s — %s", r.get("display") or r["src"], r["error"])
    for p, why in (col.skipped + col.broken)[:200]:
        log.info("Пропущено: %s — %s", p, why)


def install_excepthook(show=None) -> None:
    """Непойманная ошибка → в лог и (если задано) показать человеку, вместо молчаливого закрытия."""
    def hook(et, ev, tb):
        text = "".join(traceback.format_exception(et, ev, tb))
        log.error("Непойманная ошибка:\n%s", text)
        if show:
            try:
                show(f"{et.__name__}: {ev}")
            except Exception:
                pass
    sys.excepthook = hook


def make_report(target: Path, extra: dict | None = None) -> Path:
    """zip: последние логи, настройки, история, сведения о системе. Без самих фото."""
    target = Path(target)
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(LOG_DIR.glob("photopack_*.log"))[-5:]:
            z.write(f, f"logs/{f.name}")
        for name in ("settings.json", "history.json"):
            f = APP_DIR / name
            if f.exists():
                z.write(f, name)
        info = {"version": __version__, "frozen": bool(getattr(sys, "frozen", False)),
                "python": platform.python_version(), "windows": platform.platform(),
                "cpu": os.cpu_count(), "time": time.strftime("%Y-%m-%d %H:%M:%S"), **(extra or {})}
        try:
            import PIL
            import PySide6
            info.update(pillow=PIL.__version__, pyside=PySide6.__version__)
        except Exception:
            pass
        z.writestr("system.json", json.dumps(info, ensure_ascii=False, indent=2))
    return target
