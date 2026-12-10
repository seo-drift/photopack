"""Что кладём рядом с картинками: отчёты CSV/HTML, HTML-код для сайта, ЧИТАЙ_МЕНЯ, профиль, ZIP."""
from __future__ import annotations

import csv
import html
import json
import os
import zipfile
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

LEVEL_RU = {"light": "лёгкий вес", "economy": "экономный", "balance": "баланс", "high": "высокое качество",
            "quality": "максимум качества", "lossless": "без потерь"}
FMT_ORDER = ["avif", "webp", "jpeg", "png"]


def human(n: float) -> str:
    for unit in ("Б", "КБ", "МБ", "ГБ"):
        if n < 1024 or unit == "ГБ":
            return f"{n:.0f} {unit}" if unit in ("Б", "КБ") else f"{n:.1f} {unit}"
        n /= 1024


def _rel(path: str, out_dir: Path) -> str:
    return os.path.relpath(path, out_dir).replace("\\", "/")


def _stats(results):
    ok = [r for r in results if r["ok"]]
    return {
        "ok": len(ok), "errors": sum(1 for r in results if r["error"]),
        "files": sum(len(r["outputs"]) for r in results),
        "src": sum(r["src_bytes"] for r in ok),
        "out": sum(o["bytes"] for r in results for o in r["outputs"]),
    }


# ------------------------------------------------------------------ CSV

def write_csv(results: list[dict], out_dir: Path, col) -> Path:
    path = out_dir / "_отчёт.csv"
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(["Исходник", "Исходник, КБ", "Исходник, px", "Тип", "Ширина", "Высота",
                    "Формат", "Качество", "Вес, КБ", "Превышен лимит", "Файл", "Замечания"])
        for r in results:
            src = r.get("display") or r["src"]
            src_kb = round(r["src_bytes"] / 1024, 1)
            note = "; ".join(r["warnings"])
            if r["error"]:
                w.writerow([src, src_kb, r["src_px"] or "", "", "", "", "", "", "", "", "",
                            f"ОШИБКА: {r['error']}"])
                continue
            if not r["outputs"]:
                w.writerow([src, src_kb, r["src_px"], "", "", "", "", "", "", "", "", note])
            for i, o in enumerate(r["outputs"]):
                w.writerow([src, src_kb, r["src_px"], o["variant"], o["w"], o["h"], o["fmt"],
                            o["q"] if o["q"] is not None else "", round(o["bytes"] / 1024, 1),
                            "да" if o["over"] else "", _rel(o["path"], out_dir), note if i == 0 else ""])
        empty = [""] * 10
        for p, why in col.skipped + col.broken:
            w.writerow([p, *empty, f"Пропущен: {why}"])
        for p, orig in col.duplicates:
            w.writerow([p, *empty, f"Дубликат: {orig}"])
    return path


def save_profile(prof: dict, out_dir: Path) -> Path:
    path = out_dir / "_профиль.photopack"
    path.write_text(json.dumps(prof, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


# ------------------------------------------------------------------ HTML-код для сайта

def _url(path: str, out_dir: Path, prefix: str) -> str:
    return prefix.rstrip("/") + "/" + quote(_rel(path, out_dir), safe="/")


def _picture(outs, v, alt, main, out_dir, prefix) -> str:
    by_fmt: dict[str, list] = {}
    for o in sorted(outs, key=lambda o: o["w"]):
        by_fmt.setdefault(o["fmt"], []).append(o)
    fallback = next(f for f in ("jpeg", "png", "webp", "avif") if f in by_fmt)
    largest = max(outs, key=lambda o: o["w"])
    sizes = html.escape(v.get("sizes") or "100vw")

    def srcset(lst):
        return ", ".join(f"{_url(o['path'], out_dir, prefix)} {o['w']}w" for o in lst)

    fb = by_fmt[fallback]
    mid = fb[(len(fb) - 1) // 2]  # для старых браузеров без srcset — средний размер
    img_attrs = f'src="{_url(mid["path"], out_dir, prefix)}"'
    if len(fb) > 1:
        img_attrs += f'\n     srcset="{srcset(fb)}"\n     sizes="{sizes}"'
    load = 'fetchpriority="high"' if main else 'loading="lazy"'
    img = (f'<img {img_attrs}\n     width="{largest["w"]}" height="{largest["h"]}" '
           f'alt="{html.escape(alt)}" {load} decoding="async">')
    sources = [f'  <source type="image/{f}"\n          srcset="{srcset(by_fmt[f])}"\n          sizes="{sizes}">'
               for f in FMT_ORDER if f in by_fmt and f != fallback]
    if not sources:
        return img
    return "<picture>\n" + "\n".join(sources) + "\n  " + img.replace("\n", "\n  ") + "\n</picture>"


def _snippet(outs, v, alt, main, out_dir, prefix) -> str | None:
    code = v.get("code", "none")
    if code == "picture":
        return _picture(outs, v, alt, main, out_dir, prefix)
    if code == "link":
        best = max(outs, key=lambda o: (o["w"], o["fmt"] == "webp"))
        return f'<a href="{_url(best["path"], out_dir, prefix)}" data-zoom>…</a>'
    if code == "meta":
        o = next((o for o in outs if o["fmt"] == "jpeg"), outs[0])
        return (f'<meta property="og:image" content="https://ВАШ-САЙТ{_url(o["path"], out_dir, prefix)}">\n'
                f'<meta property="og:image:width" content="{o["w"]}">\n'
                f'<meta property="og:image:height" content="{o["h"]}">')
    return None


def _alt(product: str | None) -> str:
    return product or ""


PAGE_CSS = """
:root { --bg:#f5f6f8; --card:#fff; --text:#1d2330; --muted:#687083; --line:#e1e4ea; --accent:#2f6fed; --warn:#b45309; --err:#b91c1c; }
@media (prefers-color-scheme: dark) { :root { --bg:#14171c; --card:#1d2129; --text:#e6e8ec; --muted:#9aa3b2; --line:#2c323d; --accent:#6d9bff; --warn:#f0a35b; --err:#f87171; } }
* { box-sizing:border-box; }
body { margin:0; background:var(--bg); color:var(--text); font:15px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif; }
main { max-width:1100px; margin:0 auto; padding:24px 16px 60px; }
h1 { font-size:24px; margin:0 0 4px; } h2 { font-size:18px; margin:28px 0 10px; }
.muted { color:var(--muted); } .warn { color:var(--warn); } .err { color:var(--err); }
.card { background:var(--card); border:1px solid var(--line); border-radius:10px; padding:14px 16px; margin:10px 0; }
.note { background:var(--card); border-left:4px solid var(--accent); padding:10px 14px; border-radius:6px; margin:14px 0; }
pre { margin:8px 0 0; padding:12px; background:var(--bg); border:1px solid var(--line); border-radius:8px; overflow-x:auto; font:12.5px/1.45 Consolas,monospace; white-space:pre; }
button { font:inherit; font-size:13px; border:1px solid var(--line); background:var(--card); color:var(--text); border-radius:6px; padding:4px 10px; cursor:pointer; }
button:hover { border-color:var(--accent); }
details summary { cursor:pointer; padding:4px 0; }
.photo { display:flex; gap:14px; align-items:flex-start; }
.photo img.prev { width:96px; height:96px; object-fit:contain; background:#fff; border:1px solid var(--line); border-radius:6px; flex:none; }
.photo .body { min-width:0; flex:1; }
table { width:100%; border-collapse:collapse; background:var(--card); border:1px solid var(--line); border-radius:10px; overflow:hidden; }
th, td { text-align:left; padding:8px 10px; border-bottom:1px solid var(--line); vertical-align:top; font-size:14px; }
th { color:var(--muted); font-weight:600; font-size:13px; }
td img { width:56px; height:56px; object-fit:contain; background:#fff; border-radius:4px; }
.wrap { overflow-x:auto; }
.big { font-size:20px; }
@media (max-width:640px) { .photo { flex-direction:column; } }
"""

COPY_JS = """
function copyText(btn, id) {
  const t = document.getElementById(id).innerText;
  const done = () => { const o = btn.textContent; btn.textContent = 'Скопировано ✔'; setTimeout(() => btn.textContent = o, 1500); };
  if (navigator.clipboard) { navigator.clipboard.writeText(t).then(done).catch(() => fallback(t, done)); } else { fallback(t, done); }
}
function fallback(t, done) { const a = document.createElement('textarea'); a.value = t; document.body.appendChild(a); a.select();
  try { document.execCommand('copy'); done(); } catch (e) {} a.remove(); }
"""


def _preview(r, out_dir):
    outs = [o for o in r["outputs"] if o["fmt"] in ("webp", "jpeg", "png")]
    if not outs:
        return ""
    pick = min(outs, key=lambda o: (abs(o["w"] - 240), o["fmt"] != "webp"))
    return quote(_rel(pick["path"], out_dir), safe="/")


def _grouped(results, tasks):
    by_id = {t["id"]: t for t in tasks}
    groups: dict[str, list] = {}
    for r in results:
        if r["ok"] and r["outputs"]:
            t = by_id[r["id"]]
            groups.setdefault(t["group"], []).append((t, r))
    for g in groups.values():
        g.sort(key=lambda tr: tr[0]["name"])
    return groups


def write_code_html(results, tasks, prof, out_dir: Path) -> Path | None:
    variants = {v["key"]: v for v in prof["variants"]}
    if not any(v.get("code", "none") != "none" for v in variants.values()):
        return None
    prefix = prof.get("url_prefix", "/images/")
    parts = []
    n = 0
    for gname, items in _grouped(results, tasks).items():
        product = items[0][0]["product"]
        parts.append(f"<h2>{html.escape(product or gname or 'Без папки')}</h2>")
        for idx, (t, r) in enumerate(items):
            blocks = []
            for key, v in variants.items():
                outs = [o for o in r["outputs"] if o["variant"] == key]
                if not outs:
                    continue
                code = _snippet(outs, v, _alt(product), idx == 0 and key == "product", out_dir, prefix)
                if not code:
                    continue
                n += 1
                cid = f"c{n}"
                blocks.append(
                    f'<details{" open" if key in ("product", "catalog") else ""}><summary><b>{html.escape(v["title"])}</b> '
                    f'<span class="muted">— {html.escape(v.get("usage", ""))}</span></summary>'
                    f'<button onclick="copyText(this,\'{cid}\')">Скопировать</button>'
                    f'<pre id="{cid}">{html.escape(code)}</pre></details>')
            if not blocks:
                continue
            main = ' · <b>главное фото</b>' if idx == 0 else ''
            prev = _preview(r, out_dir)
            img = f'<img class="prev" src="{prev}" alt="">' if prev else ""
            parts.append(f'<div class="card photo">{img}<div class="body">'
                         f'<div>{html.escape(t["name"])}<span class="muted"> · {html.escape(r.get("display", ""))}</span>{main}</div>'
                         + "".join(blocks) + "</div></div>")

    page = f"""<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Код для сайта · PhotoPack</title>
<style>{PAGE_CSS}</style></head><body><main>
<h1>HTML-код для сайта</h1>
<div class="muted">Профиль: {html.escape(prof["title"])} · {datetime.now():%d.%m.%Y %H:%M}</div>
<div class="note">
<b>Для программиста.</b> Под каждое фото — готовая разметка <code>&lt;picture&gt;</code> с <code>srcset</code> и <code>sizes</code>:
браузер сам выберет размер под экран (телефон, планшет, ПК) и лучший формат (AVIF → WebP → JPEG).<br>
1. Загрузите эту папку на сервер. 2. Замените в коде <code>{html.escape(prefix)}</code> на путь, куда её загрузили.
3. Проверьте <code>sizes</code> под вашу вёрстку и заполните <code>alt</code> (сейчас там название папки товара).<br>
Главное фото товара помечено <code>fetchpriority="high"</code> (быстрее LCP), остальные — <code>loading="lazy"</code>.
</div>
{''.join(parts)}
</main><script>{COPY_JS}</script></body></html>"""
    path = out_dir / "_код_для_сайта.html"
    path.write_text(page, encoding="utf-8")
    return path


# ------------------------------------------------------------------ HTML-отчёт

def write_report_html(results, col, prof, out_dir: Path, elapsed: float | None = None) -> Path:
    s = _stats(results)
    saved = f" (−{round(100 - s['out'] * 100 / s['src'])} %)" if s["src"] and s["out"] < s["src"] else ""
    rows = []
    for r in results:
        prev = _preview(r, out_dir) if r["ok"] else ""
        img = f'<img src="{prev}" alt="" loading="lazy">' if prev else ""
        if r["error"]:
            notes = f'<span class="err">Ошибка: {html.escape(r["error"])}</span>'
        else:
            notes = "<br>".join(f'<span class="{"muted" if w.startswith("ℹ") else "warn"}">{html.escape(w)}</span>'
                              for w in r["warnings"]) or '<span class="muted">—</span>'
        out_sum = sum(o["bytes"] for o in r["outputs"])
        heavy = max(r["outputs"], key=lambda o: o["bytes"]) if r["outputs"] else None
        heavy_s = f'<br><span class="muted">макс. {human(heavy["bytes"])}</span>' if heavy else ""
        rows.append(f"<tr><td>{img}</td><td>{html.escape(r.get('display') or r['src'])}</td>"
                    f"<td>{r['src_px'] or ''}<br><span class='muted'>{human(r['src_bytes'])}</span></td>"
                    f"<td>{len(r['outputs'])}</td><td>{human(out_sum)}{heavy_s}</td><td>{notes}</td></tr>")

    def listing(title, items):
        if not items:
            return ""
        lis = "".join(f"<li>{html.escape(a)} <span class='muted'>— {html.escape(b)}</span></li>" for a, b in items)
        return f"<h2>{title}: {len(items)}</h2><div class='card'><ul>{lis}</ul></div>"

    took = f" · за {elapsed:.0f} с" if elapsed else ""
    page = f"""<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Отчёт · PhotoPack</title>
<style>{PAGE_CSS}</style></head><body><main>
<h1>Отчёт PhotoPack</h1>
<div class="muted">{datetime.now():%d.%m.%Y %H:%M} · профиль: {html.escape(prof["title"])} · уровень: {LEVEL_RU.get(prof["level"], prof["level"])}{took}</div>
<div class="card"><div class="big">Исходники {human(s["src"])} → результаты {human(s["out"])}{saved}</div>
<div class="muted">Обработано фото: {s["ok"]} · создано файлов: {s["files"]} · ошибок: {s["errors"]} ·
пропущено: {len(col.skipped) + len(col.broken)} · дубликатов: {len(col.duplicates)}</div></div>
<h2>Фото</h2><div class="wrap"><table>
<tr><th></th><th>Исходник</th><th>Размер</th><th>Файлов</th><th>Вес результатов</th><th>Замечания</th></tr>
{''.join(rows)}</table></div>
{listing("Пропущено", col.skipped + col.broken)}
{listing("Дубликаты (обработаны один раз)", [(a, "копия " + b) for a, b in col.duplicates])}
</main></body></html>"""
    path = out_dir / "_отчёт.html"
    path.write_text(page, encoding="utf-8")
    return path


# ------------------------------------------------------------------ ЧИТАЙ_МЕНЯ

def write_readme(results, prof, out_dir: Path, written: dict) -> Path:
    has_code = bool(written.get("code"))
    s = _stats(results)
    L = []
    L.append("PhotoPack — результат обработки")
    L.append("=" * 40)
    L.append(f"Дата: {datetime.now():%d.%m.%Y %H:%M}")
    L.append(f"Профиль: {prof['title']} · уровень: {LEVEL_RU.get(prof['level'], prof['level'])}")
    L.append(f"Обработано фото: {s['ok']} · создано файлов: {s['files']}")
    L.append(f"Исходники {human(s['src'])} → результаты {human(s['out'])}")
    L.append("")
    L.append("ЧТО ГДЕ ЛЕЖИТ")
    L.append("-" * 40)
    if prof["layout"] == "by_product":
        L.append("Для каждого товара своя папка (по названию исходной папки, латиницей).")
        L.append("Внутри — папки по типам картинок:")
    elif prof["layout"] == "by_size":
        L.append("Папки по типам картинок, в каждой — фото всех товаров:")
    else:
        L.append("Все файлы в одной папке. Тип картинки виден в имени файла:")
    L.append("")
    for v in prof["variants"]:
        folder = v["title"] if prof.get("folders") == "title" else v["key"]
        widths = ", ".join("исходный размер" if w == 0 else str(w) for w in sorted(v["widths"]))
        fmts = ", ".join("как у исходника" if f == "same" else f.upper().replace("JPEG", "JPG") for f in v["formats"])
        limit = f" · до {v['max_kb']} КБ" if v.get("max_kb") and prof.get("mode", "weight") != "quality" else ""
        L.append(f"  {folder}\\  ({v['title']})")
        if v.get("usage"):
            L.append(f"      {v['usage']}")
        L.append(f"      Ширина, px: {widths} · форматы: {fmts}{limit}")
        L.append("")
    L.append("Имя файла: <товар>-<номер фото>_<тип>_<ширина>.<формат>")
    L.append("  например a-1024-kreslo-1_catalog_480.webp — фото №1 товара A-1024, для каталога, 480 px.")
    L.append("Фото №1 в папке товара — главное.")
    L.append("")
    L.append("КАК ИСПОЛЬЗОВАТЬ")
    L.append("-" * 40)
    L.append("• Загружаете через админку сайта (CMS): в каждое поле картинки берите файл")
    L.append("  из папки с подходящим назначением (см. выше). Если поле принимает одну картинку,")
    L.append("  берите самый большой размер. Если CMS не принимает WebP — берите JPG.")
    if has_code:
        L.append("• Передаёте программисту: отправьте всю папку и файл _код_для_сайта.html —")
        L.append("  там готовая HTML-разметка под каждое фото для телефонов и ПК.")
    L.append("")
    L.append("СЛУЖЕБНЫЕ ФАЙЛЫ")
    L.append("-" * 40)
    if written.get("html"):
        L.append("  _отчёт.html          — открыть в браузере: превью, вес до/после, замечания")
    if written.get("csv"):
        L.append("  _отчёт.csv           — таблица для Excel: каждый файл, качество, вес")
    if has_code:
        L.append("  _код_для_сайта.html  — HTML-код для программиста")
    L.append("  _профиль.photopack   — настройки этой обработки; загрузите в PhotoPack, чтобы повторить")
    L.append("")
    L.append("Исходные фото не изменялись.")
    path = out_dir / "ЧИТАЙ_МЕНЯ.txt"
    path.write_text("\r\n".join(L) + "\r\n", encoding="utf-8-sig")
    return path


# ------------------------------------------------------------------ ZIP и всё вместе

def make_zip(out_dir: Path) -> Path:
    z = out_dir.parent / f"{out_dir.name}.zip"
    with zipfile.ZipFile(z, "w") as zf:
        for p in sorted(out_dir.rglob("*")):
            if p.is_file() and not p.name.startswith(".photopack_cache"):
                packed = p.suffix.lower() in (".txt", ".csv", ".html", ".photopack")
                zf.write(p, f"{out_dir.name}/{p.relative_to(out_dir).as_posix()}",
                         compress_type=zipfile.ZIP_DEFLATED if packed else zipfile.ZIP_STORED)
    return z


def write_all(results, tasks, col, prof, out_dir: Path, elapsed=None, make_archive=False) -> dict:
    want = {"csv": True, "html": True, "code": True, "readme": True, **prof.get("reports", {})}
    out = {"csv": write_csv(results, out_dir, col) if want["csv"] else None,
           "html": write_report_html(results, col, prof, out_dir, elapsed) if want["html"] else None,
           "code": write_code_html(results, tasks, prof, out_dir) if want["code"] else None,
           "profile": save_profile(prof, out_dir)}
    out["readme"] = write_readme(results, prof, out_dir, out) if want["readme"] else None
    out["zip"] = make_zip(out_dir) if make_archive else None
    return out
