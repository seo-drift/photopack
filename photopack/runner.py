"""Планирование задач, оценка «что получится», параллельный запуск."""
from __future__ import annotations

import os
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from concurrent.futures.process import BrokenProcessPool
from datetime import datetime
from pathlib import Path

from .encoders import resolve_formats
from .ingest import Collected
from .naming import base_name, slugify
from .pipeline import fmt_x, plan_widths, process_file
from .watermark import active as wm_active


def default_out_dir(inputs: list[str]) -> Path:
    first = Path(inputs[0]).resolve()
    parent = first.parent
    stamp = datetime.now().strftime("%d-%m_%H%M")
    out = parent / f"PhotoPack_{stamp}"
    n = 2
    while out.exists():
        out = parent / f"PhotoPack_{stamp}_{n}"
        n += 1
    return out


def build_tasks(col: Collected, prof: dict, out_dir: Path, sku=None) -> list[dict]:
    """sku: SkuTable — имена файлов и папок по артикулу, alt и заголовки — по названию из таблицы."""
    layout = prof["layout"]
    used: set = set()
    tasks = []
    q = prof["quality_levels"][prof["level"]]
    for i, s in enumerate(col.sources):
        m = sku.lookup(s.product, s.path.stem) if sku is not None else None
        product = s.product
        if m:
            code, title, kind = m
            # по файлу: «a-1024», «a-1024-2»…; по папке: «a-1024-1», «a-1024-2» (номер фото из имени файла)
            name = slugify(code, "sku") if kind == "file" else base_name(code, s.path.stem)
            prod_dir = out_dir / slugify(code, "sku")
            product = title or code
        else:
            name = base_name(s.product, s.path.stem)
            prod_dir = out_dir.joinpath(*[slugify(p, "folder") for p in s.parents]) if s.parents else out_dir
        dir_key = str(prod_dir) if layout == "by_product" else ""
        cand, n = name, 2
        while (dir_key, cand) in used:
            cand = f"{name}-{n}"
            n += 1
        used.add((dir_key, cand))

        dirs = {}
        for v in prof["variants"]:
            folder = v["title"] if prof.get("folders") == "title" else v["key"]
            if layout == "by_product":
                dirs[v["key"]] = str(prod_dir / folder)
            elif layout == "by_size":
                dirs[v["key"]] = str(out_dir / folder)
            else:
                dirs[v["key"]] = str(out_dir)
        tasks.append({
            "id": i, "src": str(s.path), "display": s.display, "name": cand, "dirs": dirs,
            "product": product, "group": str(prod_dir.relative_to(out_dir)) if (s.parents or m) else "",
            "sku": slugify(m[0], "sku") if m else None,
            "naming": prof["naming"], "variants": prof["variants"],
            "quality": q, "quality_min": prof["quality_min"], "size": s.size,
            "mode": prof.get("mode", "weight"),
            "watermark": prof["watermark"] if wm_active(prof.get("watermark")) else None,
        })
    return tasks


def estimate(col: Collected, prof: dict) -> dict:
    """Оценка по заголовкам (без учёта обрезки полей)."""
    files, small, upscaled = 0, [], []
    fmt_counts: dict[str, int] = {}
    for s in col.sources:
        w, h = s.px
        lacking, enlarged = [], []
        for v in prof["variants"]:
            ups: list = []
            kept, skipped = plan_widths(w, h, v, ups)
            if ups:
                enlarged.append(f"{v['title']} {'/'.join(str(x) for x, _ in sorted(ups))} (до ×{fmt_x(max(s for _, s in ups))})")
            fmts = resolve_formats(v["formats"], s.fmt, "A" in (s.mode or ""))
            files += len(kept) * len(fmts)
            for f in fmts:
                fmt_counts[f] = fmt_counts.get(f, 0) + len(kept)
            if skipped:
                lacking.append(f"{v['title']} {'/'.join(map(str, sorted(skipped)))}")
        if lacking:
            small.append((str(s.path), f"{w}×{h}", ", ".join(lacking)))
        if enlarged:
            upscaled.append((str(s.path), f"{w}×{h}", ", ".join(enlarged)))
    cmyk = [str(s.path) for s in col.sources if s.mode == "CMYK"]
    return {"files": files, "fmt_counts": fmt_counts, "small": small, "upscaled": upscaled, "cmyk": cmyk,
            "mode": prof.get("mode", "weight"),
            "lossless": bool(prof["quality_levels"].get(prof["level"], {}).get("lossless")),
            "folders": len({s.path.parent for s in col.sources}),
            "src_bytes": sum(s.size for s in col.sources)}


def default_workers() -> int:
    return max(1, min((os.cpu_count() or 2) - 1, 12))


# Секунд на один выходной файл на одном ядре (замер на 24 МП фото; ориентир)
_SEC_PER_FILE = {"avif": 0.5}
_SEC_PER_FILE_DEFAULT = 0.22


def estimate_seconds(est: dict, workers: int | None = None) -> float:
    w = workers or default_workers()
    total = sum(n * _SEC_PER_FILE.get(f, _SEC_PER_FILE_DEFAULT) for f, n in est["fmt_counts"].items())
    if est.get("mode") == "smart":
        total *= 1.8  # подбор качества: 2–6 пробных кодирований уменьшенной копии (замер: 47 с против 26 с на 80 фото)
    elif est.get("lossless"):
        total *= 1.5
    return 2.0 + total / w  # + запуск процессов


# Ошибки, которые повтор не исправит: файл не картинка, слишком большой и т. п.
_PERMANENT = ("UnidentifiedImageError", "DecompressionBombError", "SyntaxError")


CRASH_MSG = "Обработка этого фото аварийно прервалась (обычно не хватает памяти на очень большой файл)"


def _error_result(task: dict, e: BaseException) -> dict:
    msg = CRASH_MSG if isinstance(e, BrokenProcessPool) else f"{type(e).__name__}: {e}"
    return {"id": task["id"], "src": task["src"], "display": task.get("display") or task["src"],
            "ok": False, "warnings": [], "outputs": [], "src_bytes": task.get("size", 0), "src_px": None,
            "error": msg, "seconds": 0.0}


def _retryable(r: dict) -> bool:
    return bool(r["error"]) and not r["error"].startswith(_PERMANENT)


def _one_by_one(tasks, func, on_result, should_stop) -> None:
    """Последний повтор: по одному фото; после падения процесса — новый процесс, остальные не страдают."""
    ex = None
    try:
        for t in tasks:
            if should_stop and should_stop():
                break
            ex = ex or ProcessPoolExecutor(max_workers=1)
            try:
                r = ex.submit(func, t).result()
            except BrokenProcessPool as e:
                r = _error_result(t, e)
                ex.shutdown(wait=True)
                ex = None
            except Exception as e:
                r = _error_result(t, e)
            on_result(t, r)
    finally:
        if ex:
            ex.shutdown(wait=True)


def _pool_pass(tasks, workers, func, on_result, should_stop) -> None:
    """Обработать задачи в пуле процессов. Падение процесса (нехватка памяти и т. п.) не роняет пачку:
    затронутые фото получают ошибку и уходят на повтор."""
    if workers == 1:  # отдельный процесс и при одном потоке: падение на огромном файле не закроет окно
        return _one_by_one(tasks, func, on_result, should_stop)
    ex = ProcessPoolExecutor(max_workers=workers)
    try:
        futs = {ex.submit(func, t): t for t in tasks}
        for f in as_completed(futs):
            if f.cancelled():
                continue
            try:
                r = f.result()
            except Exception as e:  # BrokenProcessPool и т. п.
                r = _error_result(futs[f], e)
            on_result(futs[f], r)
            if should_stop and should_stop():
                for x in futs:
                    x.cancel()
                break
    finally:
        ex.shutdown(wait=True, cancel_futures=True)


def run(tasks: list[dict], workers: int | None = None, progress=None, should_stop=None,
        cache=None, retry: bool = True, func=process_file) -> list[dict]:
    """should_stop() -> True: новые фото не запускаются, уже начатые дорабатываются.
    cache: Cache — готовые фото берутся из него, новые записываются в него.
    retry: фото с ошибкой (кроме «не картинка») повторяются: вдвое меньше процессов, в конце по одному."""
    workers = workers or default_workers()
    results: dict[int, dict] = {}
    t0 = time.perf_counter()
    total = len(tasks)

    def emit(r):
        if progress:
            progress(len(results), total, r, time.perf_counter() - t0)

    todo = []
    for t in tasks:
        r = cache.lookup(t) if cache is not None and len(cache) else None
        if r:
            results[t["id"]] = r
            emit(r)
        else:
            todo.append(t)

    def on_result(t, r):
        results[t["id"]] = r
        if cache is not None:
            cache.store(t, r)
            cache.save(force=False)
        emit(r)

    # крупные файлы первыми — ровнее загрузка ядер
    todo.sort(key=lambda t: -t["size"])
    try:
        if todo:
            _pool_pass(todo, min(workers, len(todo)), func, on_result, should_stop)
        # повтор: каждый раунд вдвое меньше процессов (меньше памяти), последний — по одному фото
        def on_retry(t, r):
            r["retried"] = True
            on_result(t, r)

        w = workers
        while retry:
            again = [t for t in todo if t["id"] in results and _retryable(results[t["id"]])]
            if not again or (should_stop and should_stop()):
                break
            w = max(1, w // 2)
            _pool_pass(again, min(w, len(again)), func, on_retry, should_stop)
            if w == 1:
                break
        for t in todo:
            r = results.get(t["id"])
            if r and r.get("retried") and r["error"]:
                r["error"] += " (повтор не помог)"
    finally:
        if cache is not None:
            cache.save()
    return [results[k] for k in sorted(results)]
