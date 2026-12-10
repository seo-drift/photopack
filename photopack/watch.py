"""Горячая папка: программа следит за папкой и сама обрабатывает новые и изменённые фото.

- Новый файл берётся в работу, только когда он «успокоился»: размер и время изменения не менялись
  между двумя проверками (копирование по сети или из фотоаппарата закончилось).
- Уже готовые фото не переделываются (кэш в папке результата), поэтому после перезапуска
  слежения обрабатывается только то, что добавили, пока программа была выключена.
- Отчёты, ЧИТАЙ_МЕНЯ и код для сайта после каждой порции переписываются на всё содержимое папки.
- Исходники не трогаются и никуда не переносятся.
"""
from __future__ import annotations

import os
import time
from datetime import datetime
from pathlib import Path

from .archive import ARCHIVE_EXT
from .cache import Cache
from .ingest import IMAGE_EXT, SKIP_DIR_PREFIX, collect
from .report import write_all
from .runner import build_tasks, run

WATCH_EXT = IMAGE_EXT | set(ARCHIVE_EXT)


def default_out(folder: Path) -> Path:
    """Постоянная папка результата рядом с горячей папкой — кэш живёт между запусками."""
    return folder.parent / f"PhotoPack_{folder.name}"


def check_dirs(folder: Path, out_dir: Path) -> None:
    folder, out_dir = folder.resolve(), out_dir.resolve()
    if not folder.is_dir():
        raise ValueError(f"Папка не найдена: {folder}")
    if out_dir == folder:
        raise ValueError("Папка результата не может совпадать с горячей папкой")
    # результат внутри горячей папки допустим, только если сканирование его пропускает (папка PhotoPack_…)
    if folder in out_dir.parents and not out_dir.relative_to(folder).parts[0].startswith(SKIP_DIR_PREFIX):
        raise ValueError("Папка результата внутри горячей папки должна называться PhotoPack_… "
                         "(иначе результаты попадут обратно на обработку)")


def snapshot(folder: Path) -> dict[str, tuple[int, int]]:
    snap = {}
    for dirpath, dirnames, filenames in os.walk(folder):
        dirnames[:] = [d for d in dirnames if not d.startswith(SKIP_DIR_PREFIX)]
        for fn in filenames:
            if Path(fn).suffix.lower() in WATCH_EXT:
                p = os.path.join(dirpath, fn)
                try:
                    st = os.stat(p)
                except OSError:
                    continue
                snap[p] = (st.st_size, int(st.st_mtime))
    return snap


class Watcher:
    def __init__(self, folder, prof: dict, out_dir=None, sku=None, interval: float = 5.0,
                 on_event=None, should_stop=None, workers=None):
        self.folder = Path(folder).resolve()
        self.out_dir = Path(out_dir).resolve() if out_dir else default_out(self.folder)
        check_dirs(self.folder, self.out_dir)
        self.prof, self.sku, self.interval, self.workers = prof, sku, interval, workers
        self.on_event = on_event or (lambda kind, text, data=None: None)
        self.should_stop = should_stop or (lambda: False)
        self.done_snap: dict | None = None
        self.batches = 0

    def _say(self, kind, text, data=None):
        self.on_event(kind, f"{datetime.now():%H:%M:%S}  {text}", data)

    def process(self) -> dict:
        """Одна порция: всё содержимое папки через кэш — готовое берётся из кэша мгновенно."""
        col = collect([str(self.folder)])
        try:
            if not col.sources:
                return {"new": 0, "errors": 0, "total": 0}
            self.out_dir.mkdir(parents=True, exist_ok=True)
            tasks = build_tasks(col, self.prof, self.out_dir, self.sku)
            t0 = time.perf_counter()
            results = run(tasks, self.workers, cache=Cache(self.out_dir), should_stop=self.should_stop)
            new = [r for r in results if not r.get("cached")]
            errs = [r for r in new if r["error"]]
            if new:
                files = write_all(results, tasks, col, self.prof, self.out_dir, time.perf_counter() - t0)
            else:
                files = {}
            return {"new": len(new) - len(errs), "errors": len(errs), "total": len(results),
                    "error_list": [(r["display"], r["error"]) for r in errs],
                    "outputs": sum(len(r["outputs"]) for r in new), "files": files,
                    "seconds": time.perf_counter() - t0, "skipped": col.skipped + col.broken}
        finally:
            col.cleanup()

    def loop(self) -> None:
        self._say("start", f"Слежу за папкой {self.folder} → {self.out_dir}")
        prev = None
        while not self.should_stop():
            snap = snapshot(self.folder)
            if snap != self.done_snap and snap == prev:  # что-то изменилось и уже не меняется
                if self.done_snap is None:
                    self._say("busy", f"Проверяю папку (файлов: {len(snap)}), готовые не переделываются…")
                else:
                    n_changed = len({k for k in snap if self.done_snap.get(k) != snap[k]})
                    self._say("busy", f"Новые или изменённые файлы ({n_changed}) — обрабатываю…")
                try:
                    res = self.process()
                    self.batches += 1
                    if res["new"] or res["errors"]:
                        msg = f"Готово: фото — {res['new']}, файлов — {res['outputs']}, за {res['seconds']:.0f} с"
                        if res["errors"]:
                            msg += f" · ошибок: {res['errors']}"
                        self._say("done", msg, res)
                    else:
                        self._say("idle", "Новых фото нет (всё уже было готово)", res)
                except Exception as e:  # слежение не должно падать из-за одной порции
                    self._say("error", f"Не получилось обработать: {type(e).__name__}: {e}")
                self.done_snap = snap
            prev = snap
            for _ in range(int(self.interval * 10)):
                if self.should_stop():
                    break
                time.sleep(0.1)
        self._say("stop", "Слежение остановлено")
