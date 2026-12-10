"""Командная строка PhotoPack.

Примеры:
  python -m photopack "D:\\Фото"
  python -m photopack "D:\\Фото" -p site --only catalog,product --avif
  python -m photopack "D:\\Фото" --dry-run
  python -m photopack "D:\\Фото" --continue      # доделать прерванное / дополнить новыми фото
  python -m photopack "D:\\Фото" "D:\\артикулы.xlsx"   # имена по артикулам из таблицы
  python -m photopack "D:\\Фото" --watermark logo.png
  python -m photopack "D:\\Входящие" --watch           # горячая папка
  python -m photopack --list-profiles
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from . import __version__, applog
from .cache import Cache, find_previous, remember_run
from .ingest import collect
from .skumap import TABLE_EXT, SkuError
from .skumap import load as load_sku
from .watch import Watcher
from .presets import ProfileError, apply_overrides, list_profiles, load_profile
from .report import human, write_all
from .runner import build_tasks, default_out_dir, estimate, run


def _p(*a):
    print(*a, flush=True)


def _list(title, items, limit=5):
    if not items:
        return
    _p(f"  {title}: {len(items)}")
    for it in items[:limit]:
        _p("     · " + " — ".join(str(x) for x in (it if isinstance(it, tuple) else (it,))))
    if len(items) > limit:
        _p(f"     … и ещё {len(items) - limit} (полный список в отчёте)")


def main(argv=None) -> int:
    for s in (sys.stdout, sys.stderr):
        try:
            # в окне консоли Python пишет Unicode сам; при перенаправлении в файл/программу — UTF-8
            if s.isatty():
                s.reconfigure(errors="replace")
            else:
                s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    ap = argparse.ArgumentParser(
        prog="photopack",
        description="Пакетная подготовка фото товаров: ресайз под каталог/карточку, WebP/AVIF/JPEG, контроль веса.")
    ap.add_argument("inputs", nargs="*", help="файлы и/или папки с фото")
    ap.add_argument("-p", "--profile", default="site", help="имя профиля или путь к .photopack/.json (по умолчанию site)")
    ap.add_argument("-o", "--out", help="папка результата (по умолчанию PhotoPack_<дата> рядом с исходниками)")
    ap.add_argument("--only", help="только эти типы, через запятую: catalog,product,…")
    ap.add_argument("--level", choices=["light", "economy", "balance", "high", "quality", "lossless"],
                    help="light — лёгкий вес, economy — экономный, balance — баланс, high — высокое качество, quality — максимум, "
                         "lossless — без потерь (WebP), если влезает в лимит")
    ap.add_argument("--formats", help="заменить форматы во всех типах: webp,jpeg,avif,png,same")
    ap.add_argument("--avif", action="store_true", help="добавить AVIF везде, где есть WebP (−20–30%% веса, медленнее)")
    ap.add_argument("--upscale", type=float, metavar="РАЗ",
                    help="увеличивать исходники меньше нужного размера, но не больше чем в РАЗ раз (например 1.5); 0 — не увеличивать")
    ap.add_argument("--no-limit", action="store_true", help="не ограничивать вес (max_kb)")
    ap.add_argument("--mode", choices=["weight", "smart", "quality"],
                    help="weight — подбирать качество под лимит КБ; smart — наименьший вес без видимых потерь (лимит — верхняя граница); quality — лимиты не применять")
    ap.add_argument("--layout", choices=["by_product", "by_size", "flat"], help="структура вывода")
    ap.add_argument("--zip", action="store_true", help="дополнительно упаковать результат в ZIP")
    ap.add_argument("--watermark", metavar="ЛОГО_ИЛИ_ТЕКСТ",
                    help="водяной знак: путь к PNG-логотипу или текст; ставится на типы с watermark (товар, зум)")
    ap.add_argument("--sku-table", metavar="ФАЙЛ",
                    help="таблица артикулов .xlsx/.csv (можно просто указать её среди исходников)")
    ap.add_argument("--watch", action="store_true",
                    help="горячая папка: следить за папкой и обрабатывать новые фото, пока не нажмёте Ctrl+C")
    ap.add_argument("--interval", type=float, default=5.0, help="как часто проверять горячую папку, секунд (5)")
    ap.add_argument("--continue", dest="cont", action="store_true",
                    help="продолжить прошлую обработку этих же фото в ту же папку: готовые не переделываются")
    ap.add_argument("--no-cache", action="store_true", help="переделать все фото, даже уже готовые")
    ap.add_argument("-j", "--workers", type=int, help="число процессов (по умолчанию ядра − 1)")
    ap.add_argument("--dry-run", action="store_true", help="только проверка: что найдено и что получится")
    ap.add_argument("--list-profiles", action="store_true", help="показать встроенные профили")
    ap.add_argument("--version", action="version", version=f"PhotoPack {__version__}")
    a = ap.parse_args(argv)

    if a.list_profiles:
        for key, title, desc in list_profiles():
            _p(f"{key:12} {title}\n{'':12} {desc}")
        return 0
    if not a.inputs:
        ap.print_help()
        return 2

    try:
        prof = apply_overrides(load_profile(a.profile), only=a.only, level=a.level, formats=a.formats,
                               add_avif=a.avif, no_limit=a.no_limit, layout=a.layout, mode=a.mode,
                               watermark=a.watermark, upscale=a.upscale)
    except ProfileError as e:
        _p(f"Ошибка профиля: {e}")
        return 2

    # таблица артикулов: флагом или просто среди исходников
    tables = [x for x in a.inputs if Path(x).suffix.lower() in TABLE_EXT and Path(x).is_file()]
    a.inputs = [x for x in a.inputs if x not in tables]
    if a.sku_table:
        tables.insert(0, a.sku_table)
    sku = None
    if tables:
        try:
            sku = load_sku(tables[0])
        except SkuError as e:
            _p(f"Ошибка таблицы артикулов: {e}")
            return 2
        _p(f"Таблица артикулов: {Path(tables[0]).name} — {len(sku.rows)} строк; колонки: {sku.columns}")
    if not a.inputs:
        _p("Не указаны фото или папки.")
        return 2

    if a.watch:
        return _watch(a, prof, sku)

    applog.setup("cli")
    _p(f"PhotoPack {__version__} · профиль: {prof['title']} · уровень: {prof['level']}")
    _p("Проверка исходников…")
    col = collect(a.inputs)
    try:
        return _process(a, prof, col, sku)
    finally:
        col.cleanup()  # временные папки распакованных архивов


def short(d: str) -> str:
    return Path(d).name if os.path.isabs(d) else d


def _watch(a, prof, sku) -> int:
    if len(a.inputs) != 1 or not Path(a.inputs[0]).is_dir():
        _p("Для --watch укажите одну папку.")
        return 2
    applog.setup("watch")
    try:
        w = Watcher(a.inputs[0], prof, a.out, sku, a.interval,
                    on_event=lambda kind, text, data=None: (_p(text), applog.log.info(text)), workers=a.workers)
    except ValueError as e:
        _p(str(e))
        return 2
    _p("Ctrl+C — остановить.")
    try:
        w.loop()
    except KeyboardInterrupt:
        _p("\nСлежение остановлено.")
    return 0


def _process(a, prof, col, sku=None) -> int:
    est = estimate(col, prof)
    disp = {str(s.path): s.display for s in col.sources}

    _p(f"\nНайдено фото: {len(col.sources)} ({human(est['src_bytes'])})")
    for arc, n in col.archives:
        _p(f"  из архива {Path(arc).name}: {n}")
    _p(f"Будет создано файлов: ≈ {est['files']}")
    _list("⚠ Мало пикселей для крупных размеров (будут пропущены)",
          [(short(disp.get(p, p)), px, what) for p, px, what in est["small"]])
    _list("ℹ Маленькие исходники — увеличу", [(short(disp.get(p, p)), px, what) for p, px, what in est["upscaled"]])
    _list("⚠ CMYK — переведу в RGB", [short(disp.get(p, p)) for p in est["cmyk"]])
    _list("⚠ Дубликаты — обработаю один раз", [(short(p), "= " + short(o)) for p, o in col.duplicates])
    _list("✖ Пропущено", [(short(p), why) for p, why in col.skipped + col.broken])
    if sku is not None:
        found, missing = sku.match(col.sources)
        _p(f"  Артикулы: найдено для {len(found)} фото из {len(col.sources)}")
        _list("⚠ Нет в таблице — имя по папке", [short(x) for x in missing])
        _list("Строки таблицы без фото", sku.unused())

    if a.dry_run or not col.sources:
        if not col.sources:
            _p("\nНечего обрабатывать.")
        return 0 if col.sources or a.dry_run else 1

    prev = find_previous(a.inputs, prof)
    if a.out:
        out_dir = Path(a.out).resolve()
    elif a.cont and prev:
        out_dir = Path(prev["out_dir"])
        _p(f"\nПродолжаю обработку от {prev['time']}: готово было {prev['done']} из {prev['total']}")
    else:
        if a.cont:
            _p("\nПрошлой обработки этих фото с такими настройками не найдено — начинаю заново.")
        elif prev:
            _p(f"\nПодсказка: эти фото уже обрабатывались {prev['time']} → {prev['out_dir']}\n"
               "  Чтобы доделать или дополнить тот результат без переделки готового, добавьте --continue")
        out_dir = default_out_dir(a.inputs)
    out_dir.mkdir(parents=True, exist_ok=True)
    _p(f"\nПапка результата: {out_dir}\n")

    tasks = build_tasks(col, prof, out_dir, sku)

    def progress(done, total, r, elapsed):
        eta = elapsed / done * (total - done)
        mark = "✖" if r["error"] else "=" if r.get("cached") else "↻" if r.get("retried") else "✔"
        _p(f"[{done * 100 // total:3d}%] {done}/{total}  {mark} {short(r['display'])}  (осталось ~{eta:.0f} с)")

    import time
    t0 = time.perf_counter()
    cache = None if a.no_cache else Cache(out_dir)
    try:
        results = run(tasks, a.workers, progress, cache=cache)
    except KeyboardInterrupt:
        remember_run(a.inputs, prof, out_dir, len(tasks), len(cache) if cache else 0, False)
        _p("\n■ Остановлено. Готовые фото сохранены. Продолжить: та же команда с --continue")
        return 130
    elapsed = time.perf_counter() - t0
    remember_run(a.inputs, prof, out_dir, len(tasks), sum(1 for r in results if r["ok"]), True)

    applog.log_run(prof, a.inputs, out_dir, results, tasks, col, elapsed, False)
    files = write_all(results, tasks, col, prof, out_dir, elapsed, make_archive=a.zip)

    ok = [r for r in results if r["ok"]]
    errs = [r for r in results if r["error"]]
    out_bytes = sum(o["bytes"] for r in results for o in r["outputs"])
    out_files = sum(len(r["outputs"]) for r in results)
    src_bytes = sum(r["src_bytes"] for r in ok)
    _p(f"\n✔ Готово за {elapsed:.1f} с ({len(results) / max(elapsed, 1e-9):.1f} фото/с)")
    _p(f"  Обработано фото: {len(ok)} · ошибок: {len(errs)} · создано файлов: {out_files}")
    cached = sum(1 for r in results if r.get("cached"))
    if cached:
        _p(f"  Уже были готовы (не переделывались): {cached}")
    retried = sum(1 for r in results if r.get("retried") and r["ok"])
    if retried:
        _p(f"  Получились со второй попытки: {retried}")
    if src_bytes:
        _p(f"  Исходники {human(src_bytes)} → результаты {human(out_bytes)}")
    over = sum(1 for r in results for o in r["outputs"] if o["over"])
    if over:
        _p(f"  ⚠ Не влезли в лимит веса: {over} файл(ов) — см. «Превышен лимит» в отчёте")
    for r in errs[:5]:
        _p(f"  ✖ {short(r['display'])}: {r['error']}")
    _p(f"  Папка: {out_dir}")
    names = [("ЧИТАЙ_МЕНЯ.txt", "readme"), ("_отчёт.html", "html"), ("_код_для_сайта.html", "code")]
    shown = [n for n, k in names if files.get(k)]
    if shown:
        _p("  Файлы: " + " · ".join(shown))
    if files["zip"]:
        _p(f"  Архив: {files['zip']}")
    return 1 if errs and not ok else 0


if __name__ == "__main__":
    sys.exit(main())
