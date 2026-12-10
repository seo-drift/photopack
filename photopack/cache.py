"""Кэш готовых фото и история запусков: продолжение после «Стоп» и дообработка только новых фото.

Кэш лежит в папке результата (`.photopack_cache.json`, скрытый). Ключ записи — отпечаток
содержимого исходника + всех настроек, влияющих на результат. Если отпечаток совпал и все
файлы результата на месте (с тем же размером) — фото не обрабатывается заново.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import time
from pathlib import Path

CACHE_NAME = ".photopack_cache.json"
VERSION = 1
_CHUNK = 1 << 18  # 256 КБ с начала и с конца файла + размер — быстро и надёжно для фото


def content_key(path: str) -> str:
    h = hashlib.sha1()
    size = os.path.getsize(path)
    h.update(str(size).encode())
    with open(path, "rb") as f:
        h.update(f.read(_CHUNK))
        if size > 2 * _CHUNK:
            f.seek(-_CHUNK, os.SEEK_END)
            h.update(f.read(_CHUNK))
    return h.hexdigest()


def profile_sig(prof: dict) -> str:
    """Отпечаток настроек, от которых зависят файлы результата (отчёты и название не важны)."""
    keep = {k: prof.get(k) for k in ("layout", "naming", "level", "folders", "mode",
                                     "quality_levels", "quality_min", "variants", "watermark")}
    return hashlib.sha1(json.dumps(keep, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]


def _task_sig(task: dict, out_dir: Path) -> str:
    dirs = {k: os.path.relpath(d, out_dir) for k, d in task["dirs"].items()}
    keep = {"name": task["name"], "dirs": dirs, "naming": task["naming"], "variants": task["variants"],
            "quality": task["quality"], "quality_min": task["quality_min"], "mode": task.get("mode"),
            "watermark": task.get("watermark"), "sku": task.get("sku")}
    return hashlib.sha1(json.dumps(keep, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _set_hidden(p: Path) -> None:
    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.kernel32.SetFileAttributesW(str(p), 0x02)
        except Exception:
            pass


class Cache:
    def __init__(self, out_dir: Path):
        self.out_dir = Path(out_dir)
        self.path = self.out_dir / CACHE_NAME
        self.entries: dict[str, dict] = {}
        self._dirty = False
        self._last_save = 0.0
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if data.get("version") == VERSION:
                self.entries = data.get("entries", {})
        except Exception:
            pass

    def __len__(self):
        return len(self.entries)

    def key(self, task: dict) -> str | None:
        try:
            return content_key(task["src"]) + ":" + _task_sig(task, self.out_dir)
        except OSError:
            return None

    def lookup(self, task: dict) -> dict | None:
        k = self.key(task)
        task["_cache_key"] = k
        e = self.entries.get(k) if k else None
        if not e:
            return None
        outputs = []
        for o in e["outputs"]:
            p = self.out_dir / o["path"]
            try:
                if p.stat().st_size != o["bytes"]:
                    return None
            except OSError:
                return None  # файл удалили — сделаем фото заново
            outputs.append({**o, "path": str(p)})
        r = copy.deepcopy(e)
        r.update({"id": task["id"], "src": task["src"], "display": task.get("display") or task["src"],
                  "outputs": outputs, "cached": True, "seconds": 0.0})
        return r

    def store(self, task: dict, result: dict) -> None:
        k = task.get("_cache_key") or self.key(task)
        if not k or not result.get("ok"):
            return
        e = {kk: result[kk] for kk in ("ok", "warnings", "error", "src_bytes", "src_px")}
        e["outputs"] = [{**o, "path": os.path.relpath(o["path"], self.out_dir)} for o in result["outputs"]]
        self.entries[k] = e
        self._dirty = True

    def save(self, force: bool = True) -> None:
        if not self._dirty or (not force and time.monotonic() - self._last_save < 2.0):
            return
        tmp = self.path.with_suffix(".tmp")
        try:
            tmp.write_text(json.dumps({"version": VERSION, "entries": self.entries}, ensure_ascii=False),
                           encoding="utf-8")
            os.replace(tmp, self.path)
            _set_hidden(self.path)
            self._dirty = False
            self._last_save = time.monotonic()
        except OSError:
            pass


# ------------------------------------------------------------------ история запусков

def _app_dir() -> Path:
    return Path(os.environ.get("APPDATA", Path.home())) / "PhotoPack"


HISTORY_PATH = _app_dir() / "history.json"
_MAX_HISTORY = 30


def _inputs_key(inputs) -> list[str]:
    return sorted(os.path.normcase(os.path.abspath(p)) for p in inputs)


def _load_history() -> list[dict]:
    try:
        return json.loads(HISTORY_PATH.read_text(encoding="utf-8"))
    except Exception:
        return []


def find_previous(inputs, prof: dict) -> dict | None:
    """Последний запуск по тем же исходникам и тем же настройкам, если его папка цела."""
    key, sig = _inputs_key(inputs), profile_sig(prof)
    for h in _load_history():
        if h.get("inputs") == key and h.get("sig") == sig and (Path(h["out_dir"]) / CACHE_NAME).exists():
            return h
    return None


def remember_run(inputs, prof: dict, out_dir: Path, total: int, done: int, finished: bool) -> None:
    key = _inputs_key(inputs)
    entry = {"inputs": key, "sig": profile_sig(prof), "out_dir": str(out_dir), "title": prof.get("title", ""),
             "total": total, "done": done, "finished": finished, "time": time.strftime("%d.%m.%Y %H:%M")}
    hist = [h for h in _load_history() if not (h.get("inputs") == key and h.get("sig") == entry["sig"])]
    hist.insert(0, entry)
    try:
        HISTORY_PATH.parent.mkdir(parents=True, exist_ok=True)
        HISTORY_PATH.write_text(json.dumps(hist[:_MAX_HISTORY], ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError:
        pass
