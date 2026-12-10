"""Редактор профиля (уровень «Настройки»): типы картинок, общие настройки, проверка на фото."""
from __future__ import annotations

import copy
import io
import os
from pathlib import Path

from PIL import Image
from PySide6.QtCore import Qt, QThread, QTimer, Signal
from PySide6.QtGui import QColor, QImage, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView, QButtonGroup, QCheckBox, QColorDialog, QComboBox, QDialog, QDoubleSpinBox, QFileDialog,
    QFormLayout,
    QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QPushButton,
    QRadioButton, QScrollArea, QSpinBox, QSplitter, QTabWidget, QVBoxLayout, QWidget,
)

from ..naming import slugify
from ..pipeline import preview
from ..presets import ProfileError, normalize
from .. import watermark as wmark

FIT_ITEMS = [("contain", "Вписать с полями — товар целиком, края добиваются фоном"),
             ("cover", "Обрезать по размеру — заполнить кадр, лишнее срезать"),
             ("none", "Как есть — без обрезки, пропорции исходника")]
ASPECTS = ["1:1", "3:4", "4:5", "4:3", "16:9", "1200:630"]
FORMATS = [("avif", "AVIF"), ("webp", "WebP"), ("jpeg", "JPEG"), ("png", "PNG"), ("same", "как у исходника")]
CODE_ITEMS = [("picture", "<picture> со srcset — для каталога и карточки"), ("link", "ссылка — для зума"),
              ("meta", "og:image — для соцсетей"), ("none", "не нужен")]
LEVEL_ITEMS = [("light", "Лёгкий вес"), ("economy", "Экономный"), ("balance", "Баланс"),
               ("high", "Высокое качество"), ("quality", "Максимум качества"), ("lossless", "Без потерь")]
WM_POS_ITEMS = [("bottom-right", "справа внизу"), ("bottom-left", "слева внизу"), ("top-right", "справа вверху"),
                ("top-left", "слева вверху"), ("center", "по центру"), ("tile", "по всему кадру (сетка)")]
LAYOUT_ITEMS = [("by_product", "По товарам: папка товара → папки типов"),
                ("by_size", "По типам: папка типа → фото всех товаров"),
                ("flat", "Всё в одну папку")]

NEW_VARIANT = {"key": "new", "title": "новый тип", "widths": [800], "aspect": None, "fit": "none",
               "padding": 0.0, "background": "#ffffff", "trim": False, "trim_threshold": 12,
               "formats": ["webp"], "max_kb": None, "sharpen": True, "usage": "", "sizes": "100vw",
               "code": "picture", "crop_focus": "center", "watermark": False}


def hint(text: str) -> QLabel:
    lb = QLabel(text)
    lb.setObjectName("muted")
    lb.setWordWrap(True)
    return lb


def combo(items, current=None) -> QComboBox:
    c = QComboBox()
    for key, title in items:
        c.addItem(title, key)
    if current is not None:
        i = c.findData(current)
        c.setCurrentIndex(max(i, 0))
    return c


def pil_to_pixmap(img: Image.Image) -> QPixmap:
    if img.mode not in ("RGB", "RGBA"):
        img = img.convert("RGBA")
    buf = io.BytesIO()
    img.save(buf, "PNG", compress_level=1)
    qi = QImage.fromData(buf.getvalue(), "PNG")
    return QPixmap.fromImage(qi)


# ------------------------------------------------------------------ фоновый предпросмотр

class PreviewWorker(QThread):
    done = Signal(object)

    def __init__(self, src, v, prof, width, fmt):
        super().__init__()
        self.args = (src, v, prof, width, fmt)

    def run(self):
        src, v, prof, width, fmt = self.args
        try:
            info = preview(src, v, prof["quality_levels"][prof["level"]], prof["quality_min"],
                           prof.get("mode", "weight"), width, fmt, wm=prof.get("watermark"))
            if "data" in info:
                res = Image.open(io.BytesIO(info["data"]))
                res.load()
                # эталон — тот же кадр (размер, посадка, резкость, знак) без сжатия: сравниваем только сжатие
                info["result_img"] = res
                info["source_img"] = info["ref"]
            info.pop("base", None)
            info.pop("source", None)
            info.pop("ref", None)
            self.done.emit(info)
        except Image.UnidentifiedImageError:
            self.done.emit({"error": "Это фото не открывается (файл повреждён или не картинка) — выберите другое."})
        except Exception as e:
            self.done.emit({"error": f"Не получилось: {type(e).__name__}: {e}"})


def _source_like(base, size, v):
    from ..pipeline import render_first
    return render_first(base, size[0], size[1], v)


# ------------------------------------------------------------------ диалог

class ProfileEditor(QDialog):
    def __init__(self, prof: dict, sample_files: list[str], parent=None):
        super().__init__(parent)
        self.setWindowTitle("Настройки профиля")
        self.resize(1020, 760)
        self.prof = copy.deepcopy(prof)
        self.prof.pop("_source", None)
        self.variants = self.prof["variants"]
        self.cur = -1
        self.samples = [f for f in sample_files if Path(f).is_file()]
        self.pw = None
        self.saved_profile = None
        self.export_path = None

        lay = QVBoxLayout(self)
        self.tabs = QTabWidget()
        self.tabs.addTab(self._tab_variants(), "Типы картинок")
        self.tabs.addTab(self._tab_general(), "Общие")
        self.tabs.addTab(self._tab_preview(), "Проверка на фото")
        self.tabs.currentChanged.connect(self._tab_changed)
        lay.addWidget(self.tabs, 1)

        foot = QHBoxLayout()
        b = QPushButton("Сохранить копию как…")
        b.setToolTip("Файл .photopack, который можно отправить коллеге или SEO-специалисту")
        b.clicked.connect(self._export)
        foot.addWidget(b)
        foot.addStretch()
        cancel = QPushButton("Отмена")
        cancel.clicked.connect(self.reject)
        foot.addWidget(cancel)
        ok = QPushButton("Сохранить и использовать")
        ok.setObjectName("primary")
        ok.clicked.connect(self._accept)
        foot.addWidget(ok)
        lay.addLayout(foot)

        self._add_tips()
        self._fill_list()
        if self.variants:
            self.vlist.setCurrentRow(0)

    TIPS = {
        "f_title": "Как тип называется в отчёте и ЧИТАЙ_МЕНЯ. Пример: «Каталог (плитка товаров)»",
        "f_usage": "Одна фраза для того, кто будет загружать файлы. Пример: «Плитка в каталоге: 2 колонки на телефоне, 4 на ПК»",
        "f_widths": "Через запятую. Пример: 320, 480, 640 — телефон, планшет, ПК.\n0 — оставить исходную ширину",
        "f_fit": "Вписать с полями — товар целиком, пустое место заливается фоном (каталог).\n"
                 "Заполнить кадр — края обрезаются (баннеры, соцсети).\nКак есть — без обрезки, только смена размера.",
        "f_aspect": "Ширина : высота. Примеры: 1:1 — квадрат для каталога, 3:4 — маркетплейсы, 1200:630 — превью в соцсетях",
        "f_focus": "Для «заполнить кадр». «Автоматически» сдвигает кадр туда, где товар, а не режет по центру",
        "f_pad": "Отступ кадра от края картинки. По умолчанию 0 % — кадр как у фотографа.\nПример: 4 % — если товар «прилипает» к краю плитки",
        "f_bg": "Цвет полей при «вписать». Пример: белый #ffffff, как фон сайта",
        "f_kb": "Пример: 90 КБ для каталога (на 960 px), 150 КБ для карточки товара. 0 — без лимита",
        "f_up": "Пример: каталог 1000×1000, а фото 900×900 — включите, и плитка будет нужного размера. "
                "Размеры, для которых нужно увеличение больше указанного, пропускаются",
        "f_up_x": "1,5 — почти незаметно; 2 — заметна мягкость; больше 2 — только если очень нужно",
        "f_sharp": "Возвращает чёткость, которая теряется при уменьшении. Слегка — для большинства товаров. "
                   "Сильнее — бриллианты, гравировка, ткань: блеск и мелкие детали видны в каталоге. "
                   "Для зума не нужно",
        "f_code": "Что положить в «Код для сайта»: <picture> с srcset, ссылку для зума, тег og:image или ничего",
        "g_level": "Лёгкий вес — каталоги на сотни товаров. Экономный — чуть лучше, вес всё ещё малый. Баланс — обычно. "
                   "Высокое качество — крупные фото товара. Максимум — премиум и зум",
        "g_layout": "По товарам: a-1024-kreslo/catalog/… По размерам: catalog/a-1024-kreslo_….\nВсё в одну папку — тип виден в имени",
        "g_naming": "Пример: {name}_{variant}_{w} → a-1024-kreslo-1_catalog_480.webp",
        "g_prefix": "Где папка с картинками будет лежать на сайте. Пример: /upload/catalog/",
        "g_title": "Как профиль будет называться в списке. Пример: «Мебель — сайт»",
        "g_wm_size": "Ширина знака как доля ширины картинки. Пример: 22 % — заметно, но не мешает",
        "g_wm_op": "Пример: 40 % — знак виден, товар под ним тоже",
        "g_wm_min": "На маленьких картинках знак не нужен. Пример: 400 px — миниатюры и каталог без знака",
        "f_wm": "Обычно: карточка товара и зум — да; каталог, миниатюры, соцсети — нет",
    }

    def _add_tips(self):
        for name, tip in self.TIPS.items():
            w = getattr(self, name, None)
            if w is not None and not w.toolTip():
                w.setToolTip(tip)

    # ---------- tab: variants
    def _tab_variants(self):
        w = QWidget()
        h = QHBoxLayout(w)
        left = QVBoxLayout()
        self.vlist = QListWidget()
        self.vlist.setSelectionMode(QAbstractItemView.SingleSelection)
        self.vlist.currentRowChanged.connect(self._select)
        left.addWidget(QLabel("Какие картинки делать"))
        left.addWidget(self.vlist, 1)
        row = QHBoxLayout()
        for text, slot in (("+ Добавить", self._add), ("Копия", self._dup), ("Удалить", self._del)):
            b = QPushButton(text)
            b.clicked.connect(slot)
            row.addWidget(b)
        left.addLayout(row)
        left.addWidget(hint("Снимите галочку, чтобы временно не делать этот тип."))
        lw = QWidget()
        lw.setLayout(left)
        lw.setMaximumWidth(270)
        h.addWidget(lw)

        form_w = QWidget()
        f = QFormLayout(form_w)
        f.setLabelAlignment(Qt.AlignRight)
        self.f_title = QLineEdit()
        f.addRow("Название", self.f_title)
        self.f_key = QLineEdit()
        self.f_key.setToolTip("Латиницей: попадает в имя файла и папки (catalog, product…)")
        f.addRow("Ключ (латиницей)", self.f_key)
        self.f_usage = QLineEdit()
        f.addRow("Для чего", self.f_usage)
        self.f_widths = QLineEdit()
        self.f_widths.setPlaceholderText("например: 320, 480, 640   (0 — исходный размер)")
        f.addRow("Ширины, px", self.f_widths)
        f.addRow("", hint("Под каждую ширину будет свой файл. Браузер сам выберет нужный для телефона или ПК."))
        urow = QHBoxLayout()
        self.f_up = QCheckBox("Если исходник меньше — увеличить, но не больше чем в")
        self.f_up_x = QDoubleSpinBox()
        self.f_up_x.setRange(1.1, 4.0)
        self.f_up_x.setSingleStep(0.1)
        self.f_up_x.setDecimals(1)
        self.f_up_x.setPrefix("× ")
        self.f_up_x.setValue(1.5)
        self.f_up.toggled.connect(self.f_up_x.setEnabled)
        urow.addWidget(self.f_up)
        urow.addWidget(self.f_up_x)
        urow.addWidget(QLabel("раза"))
        urow.addStretch()
        f.addRow("Маленькие фото", urow)
        f.addRow("", hint("Например, исходник 900×900, а нужно 1000×1000: без галочки этот размер пропускается, "
                          "с галочкой — фото увеличивается до нужного. Больше ×1,5 картинка заметно теряет чёткость, "
                          "для зума увеличение не нужно."))
        self.f_fit = combo(FIT_ITEMS)
        self.f_fit.currentIndexChanged.connect(self._fit_changed)
        f.addRow("Посадка", self.f_fit)
        self.f_aspect = QComboBox()
        self.f_aspect.setEditable(True)
        self.f_aspect.addItems(ASPECTS)
        f.addRow("Пропорции", self.f_aspect)
        self.f_focus = combo([("center", "по центру"), ("auto", "автоматически — где больше деталей")])
        f.addRow("Что оставлять при обрезке", self.f_focus)
        self.f_pad = QSpinBox()
        self.f_pad.setRange(0, 40)
        self.f_pad.setSuffix(" %")
        f.addRow("Поля вокруг товара", self.f_pad)
        bg_row = QHBoxLayout()
        self.f_bg = QPushButton()
        self.f_bg.clicked.connect(self._pick_bg)
        self.f_transp = QCheckBox("прозрачный (для PNG/WebP/AVIF)")
        self.f_transp.toggled.connect(lambda on: self.f_bg.setEnabled(not on))
        bg_row.addWidget(self.f_bg)
        bg_row.addWidget(self.f_transp)
        bg_row.addStretch()
        f.addRow("Цвет фона", bg_row)
        trim_row = QHBoxLayout()
        self.f_trim = QCheckBox("обрезать однотонные поля исходника")
        self.f_trim.setToolTip("Обычно не нужно: кадр остаётся как у фотографа, товары одной съёмки — в одном масштабе.\n"
                               "С галочкой каждый товар растягивается до краёв: мелкий — сильно увеличивается,\n"
                               "мягкая тень считается товаром и сдвигает его из центра")
        self.f_trim_thr = QSpinBox()
        self.f_trim_thr.setRange(1, 80)
        self.f_trim_thr.setToolTip("Чем больше, тем смелее срезается почти-белый фон (тени, шум)")
        trim_row.addWidget(self.f_trim)
        trim_row.addWidget(QLabel("чувствительность"))
        trim_row.addWidget(self.f_trim_thr)
        trim_row.addStretch()
        f.addRow("Поля исходника", trim_row)
        fmt_row = QHBoxLayout()
        self.f_fmts = {}
        for key, title in FORMATS:
            cb = QCheckBox(title)
            self.f_fmts[key] = cb
            fmt_row.addWidget(cb)
        fmt_row.addStretch()
        f.addRow("Форматы", fmt_row)
        f.addRow("", hint("WebP понимают все браузеры. AVIF легче ещё на 20–30 %, но кодируется в 3–5 раз дольше. "
                          "JPEG — запасной вариант и для CMS, которые не принимают WebP."))
        self.f_kb = QSpinBox()
        self.f_kb.setRange(0, 10000)
        self.f_kb.setSuffix(" КБ")
        self.f_kb.setSpecialValueText("без лимита")
        f.addRow("Лимит веса", self.f_kb)
        f.addRow("", hint("Для самого крупного размера. Если файл тяжелее, качество снижается до нижней планки."))
        self.f_sharp = combo([(False, "нет"), (True, "слегка — обычные товары"),
                              ("strong", "сильнее — ювелирка, мелкие детали, ткань")])
        f.addRow("Резкость", self.f_sharp)
        self.f_wm = QCheckBox("ставить на этот тип (сам знак — на вкладке «Общие»)")
        f.addRow("Водяной знак", self.f_wm)
        self.f_code = combo(CODE_ITEMS)
        f.addRow("HTML-код", self.f_code)
        self.f_sizes = QLineEdit()
        self.f_sizes.setToolTip("Атрибут sizes: какую ширину картинка занимает на экране")
        f.addRow("sizes (для программиста)", self.f_sizes)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(form_w)
        h.addWidget(scroll, 1)
        return w

    def _fill_list(self):
        self.vlist.blockSignals(True)
        self.vlist.clear()
        for v in self.variants:
            it = QListWidgetItem(f"{v['title']}  ({v['key']})")
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            it.setCheckState(Qt.Unchecked if v.get("disabled") else Qt.Checked)
            self.vlist.addItem(it)
        self.vlist.blockSignals(False)

    def _select(self, row):
        if self.cur >= 0 and self.cur < len(self.variants):
            self._store(self.cur)
        self.cur = row
        if 0 <= row < len(self.variants):
            self._load(self.variants[row])

    def _load(self, v):
        self.f_title.setText(v["title"])
        self.f_key.setText(v["key"])
        self.f_usage.setText(v.get("usage", ""))
        self.f_widths.setText(", ".join(str(x) for x in v["widths"]))
        self.f_fit.setCurrentIndex(max(self.f_fit.findData(v["fit"]), 0))
        self.f_aspect.setCurrentText(v["aspect"] or "1:1")
        self.f_focus.setCurrentIndex(max(self.f_focus.findData(v.get("crop_focus", "center")), 0))
        self.f_pad.setValue(round(float(v.get("padding", 0)) * 100))
        transparent = v.get("background") == "transparent"
        self.f_transp.setChecked(transparent)
        self._bg = "#ffffff" if transparent else v.get("background", "#ffffff")
        self._paint_bg()
        self.f_trim.setChecked(bool(v.get("trim")))
        self.f_trim_thr.setValue(int(v.get("trim_threshold", 12)))
        for k, cb in self.f_fmts.items():
            cb.setChecked(k in v["formats"])
        self.f_kb.setValue(int(v.get("max_kb") or 0))
        s = v.get("sharpen")
        self.f_sharp.setCurrentIndex(2 if s == "strong" else 1 if s else 0)
        up = float(v.get("upscale") or 0)
        self.f_up.setChecked(up > 0)
        self.f_up_x.setValue(up if up >= 1.1 else 1.5)
        self.f_up_x.setEnabled(up > 0)
        self.f_wm.setChecked(bool(v.get("watermark")))
        self.f_code.setCurrentIndex(max(self.f_code.findData(v.get("code", "none")), 0))
        self.f_sizes.setText(v.get("sizes", "100vw"))
        self._fit_changed()

    def _store(self, row):
        v = self.variants[row]
        v["title"] = self.f_title.text().strip() or v["key"]
        v["key"] = self.f_key.text().strip()
        v["usage"] = self.f_usage.text().strip()
        try:
            v["widths"] = sorted({int(x) for x in self.f_widths.text().replace(";", ",").split(",") if x.strip()})
        except ValueError:
            pass  # проверка при сохранении покажет ошибку
        v["fit"] = self.f_fit.currentData()
        v["aspect"] = self.f_aspect.currentText().strip() if v["fit"] in ("contain", "cover") else None
        v["crop_focus"] = self.f_focus.currentData()
        v["padding"] = self.f_pad.value() / 100
        v["background"] = "transparent" if self.f_transp.isChecked() else self._bg
        v["trim"] = self.f_trim.isChecked()
        v["trim_threshold"] = self.f_trim_thr.value()
        v["formats"] = [k for k, cb in self.f_fmts.items() if cb.isChecked()]
        v["max_kb"] = self.f_kb.value() or None
        v["sharpen"] = self.f_sharp.currentData()
        v["upscale"] = round(self.f_up_x.value(), 2) if self.f_up.isChecked() else 0
        v["watermark"] = self.f_wm.isChecked()
        v["code"] = self.f_code.currentData()
        v["sizes"] = self.f_sizes.text().strip() or "100vw"
        it = self.vlist.item(row)
        if it:
            v["disabled"] = it.checkState() != Qt.Checked
            it.setText(f"{v['title']}  ({v['key']})")

    def _fit_changed(self):
        fit = self.f_fit.currentData()
        self.f_aspect.setEnabled(fit in ("contain", "cover"))
        self.f_focus.setEnabled(fit == "cover")
        self.f_pad.setEnabled(fit == "contain")

    def _paint_bg(self):
        self.f_bg.setText(self._bg)
        light = QColor(self._bg).lightness() > 128
        self.f_bg.setStyleSheet(f"background:{self._bg}; color:{'#000' if light else '#fff'};")

    def _pick_bg(self):
        c = QColorDialog.getColor(QColor(self._bg), self, "Цвет фона")
        if c.isValid():
            self._bg = c.name()
            self._paint_bg()

    def _add(self):
        self._sync()
        keys = {v["key"] for v in self.variants}
        n, key = 2, "new"
        while key in keys:
            key = f"new{n}"
            n += 1
        self.variants.append(dict(NEW_VARIANT, key=key))
        self._fill_list()
        self.cur = -1
        self.vlist.setCurrentRow(len(self.variants) - 1)

    def _dup(self):
        if self.cur < 0:
            return
        self._sync()
        v = copy.deepcopy(self.variants[self.cur])
        keys = {x["key"] for x in self.variants}
        base, n = v["key"], 2
        while v["key"] in keys:
            v["key"] = f"{base}{n}"
            n += 1
        v["title"] += " (копия)"
        self.variants.insert(self.cur + 1, v)
        self._fill_list()
        self.cur = -1
        self.vlist.setCurrentRow(self.variants.index(v))

    def _del(self):
        if self.cur < 0 or len(self.variants) <= 1:
            QMessageBox.information(self, "Нельзя удалить", "В профиле должен остаться хотя бы один тип картинок.")
            return
        del self.variants[self.cur]
        self._fill_list()
        self.cur = -1
        self.vlist.setCurrentRow(0)

    # ---------- tab: general
    def _tab_general(self):
        w = QWidget()
        f = QFormLayout(w)
        f.setLabelAlignment(Qt.AlignRight)
        p = self.prof
        self.g_title = QLineEdit(p.get("title", ""))
        f.addRow("Название профиля", self.g_title)
        mode_box = QVBoxLayout()
        self.g_mode_s = QRadioButton("Умное качество — для каждого фото наименьший вес без видимых потерь (рекомендуется)")
        self.g_mode_w = QRadioButton("Вес важнее — подбирать качество, чтобы файл влез в лимит КБ")
        self.g_mode_q = QRadioButton("Качество важнее — ровно заданное качество, лимиты веса не применять")
        # свои группы: иначе все переключатели вкладки (режим и водяной знак) — одна общая группа
        self._mode_group = QButtonGroup(w)
        self._mode_group.addButton(self.g_mode_s)
        self._mode_group.addButton(self.g_mode_w)
        self._mode_group.addButton(self.g_mode_q)
        {"quality": self.g_mode_q, "smart": self.g_mode_s}.get(p.get("mode"), self.g_mode_w).setChecked(True)
        mode_box.addWidget(self.g_mode_s)
        mode_box.addWidget(self.g_mode_w)
        mode_box.addWidget(self.g_mode_q)
        f.addRow("Режим", mode_box)
        self.g_level = combo(LEVEL_ITEMS, p.get("level", "balance"))
        self.g_level.currentIndexChanged.connect(self._level_changed)
        f.addRow("Уровень качества", self.g_level)
        qrow = QHBoxLayout()
        self.g_q, self.g_qmin = {}, {}
        for fmt in ("webp", "jpeg", "avif"):
            s = QSpinBox()
            s.setRange(10, 100)
            m = QSpinBox()
            m.setRange(10, 100)
            self.g_q[fmt], self.g_qmin[fmt] = s, m
            qrow.addWidget(QLabel(fmt.upper().replace("JPEG", "JPEG")))
            qrow.addWidget(s)
            qrow.addWidget(QLabel("мин."))
            qrow.addWidget(m)
            qrow.addSpacing(10)
        qrow.addStretch()
        f.addRow("Качество (0–100)", qrow)
        f.addRow("", hint("Значения для выбранного уровня. «мин.» — нижняя планка: ниже неё качество "
                          "не опускается даже ради лимита веса."))
        self._level_shown = p.get("level", "balance")
        self._load_q(self._level_shown)
        self.g_layout = combo(LAYOUT_ITEMS, p.get("layout"))
        f.addRow("Как раскладывать", self.g_layout)
        self.g_folders = combo([("key", "латиницей (catalog, product) — удобно для сайта"),
                                ("title", "по-русски (каталог, товар)")], p.get("folders", "key"))
        f.addRow("Имена папок", self.g_folders)
        self.g_naming = QLineEdit(p.get("naming", "{name}_{variant}_{w}"))
        f.addRow("Шаблон имени файла", self.g_naming)
        f.addRow("", hint("{name} — товар и номер фото, {variant} — ключ типа, {w}/{h} — ширина/высота. "
                          "Например {name}_{variant}_{w} → a-1024-kreslo-1_catalog_480.webp"))
        self.g_prefix = QLineEdit(p.get("url_prefix", "/images/"))
        f.addRow("Путь к картинкам на сайте", self.g_prefix)
        f.addRow("", hint("Подставляется в HTML-код: /images/products/ → /images/products/a-1024-kreslo/catalog/…"))
        rep = QHBoxLayout()
        self.g_rep = {}
        for key, title in (("readme", "ЧИТАЙ_МЕНЯ"), ("html", "HTML-отчёт"), ("csv", "CSV для Excel"),
                           ("code", "HTML-код для сайта")):
            cb = QCheckBox(title)
            cb.setChecked(p.get("reports", {}).get(key, True))
            self.g_rep[key] = cb
            rep.addWidget(cb)
        rep.addStretch()
        f.addRow("Что положить рядом", rep)
        self.g_locked = QCheckBox("Закрепить профиль: на главном экране останутся только «перетащи» и «сделать»")
        self.g_locked.setChecked(bool(p.get("locked")))
        f.addRow("Для команды", self.g_locked)
        f.addRow("", hint("Удобно, когда профиль настраивает SEO-специалист, а пользуется контент-менеджер: "
                          "лишнее нельзя случайно поменять."))

        wm = wmark.normalize(p.get("watermark"))
        self._wm_image = wm.get("image")
        f.addRow(QLabel("<b>Водяной знак</b>"))
        kind = QHBoxLayout()
        self.g_wm_none = QRadioButton("нет")
        self.g_wm_text = QRadioButton("текст")
        self.g_wm_img = QRadioButton("логотип (PNG)")
        self._wm_group = QButtonGroup(w)
        for rb in (self.g_wm_none, self.g_wm_text, self.g_wm_img):
            self._wm_group.addButton(rb)
            kind.addWidget(rb)
            rb.toggled.connect(self._wm_kind_changed)
        kind.addStretch()
        (self.g_wm_img if self._wm_image else self.g_wm_text if wm.get("text") else self.g_wm_none).setChecked(True)
        f.addRow("Знак", kind)
        self.g_wm_textf = QLineEdit(wm.get("text", ""))
        self.g_wm_textf.setPlaceholderText("© mebel-shop.ru")
        f.addRow("Текст", self.g_wm_textf)
        lrow = QHBoxLayout()
        self.g_wm_pick = QPushButton("Выбрать логотип…")
        self.g_wm_pick.clicked.connect(self._wm_pick)
        self.g_wm_preview = QLabel()
        self.g_wm_preview.setMinimumHeight(40)
        lrow.addWidget(self.g_wm_pick)
        lrow.addWidget(self.g_wm_preview)
        lrow.addStretch()
        f.addRow("Логотип", lrow)
        self.g_wm_pos = combo(WM_POS_ITEMS, wm.get("position"))
        f.addRow("Где", self.g_wm_pos)
        srow = QHBoxLayout()
        self.g_wm_op = QSpinBox()
        self.g_wm_op.setRange(5, 100)
        self.g_wm_op.setSuffix(" %")
        self.g_wm_op.setValue(round(float(wm["opacity"]) * 100))
        self.g_wm_size = QSpinBox()
        self.g_wm_size.setRange(3, 100)
        self.g_wm_size.setSuffix(" % ширины")
        self.g_wm_size.setValue(round(float(wm["size"]) * 100))
        self.g_wm_min = QSpinBox()
        self.g_wm_min.setRange(0, 4000)
        self.g_wm_min.setSingleStep(100)
        self.g_wm_min.setSuffix(" px")
        self.g_wm_min.setValue(int(wm.get("min_width") or 0))
        for lb, wdg in (("непрозрачность", self.g_wm_op), ("размер", self.g_wm_size), ("не ставить уже", self.g_wm_min)):
            srow.addWidget(QLabel(lb))
            srow.addWidget(wdg)
            srow.addSpacing(8)
        srow.addStretch()
        f.addRow("Вид", srow)
        f.addRow("", hint("Ставится на типы с галочкой «Водяной знак» (по умолчанию — карточка товара и зум). "
                          "Логотип хранится внутри профиля, поэтому профиль можно отправить коллеге. "
                          "Маркетплейсы обычно запрещают водяные знаки — для них не включайте."))
        self._wm_show_logo()
        self._wm_kind_changed()

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.NoFrame)
        scroll.setWidget(w)
        return scroll

    def _wm_kind_changed(self):
        if not hasattr(self, "g_wm_pos"):
            return
        on = not self.g_wm_none.isChecked()
        self.g_wm_textf.setEnabled(self.g_wm_text.isChecked())
        self.g_wm_pick.setEnabled(self.g_wm_img.isChecked())
        for wdg in (self.g_wm_pos, self.g_wm_op, self.g_wm_size, self.g_wm_min):
            wdg.setEnabled(on)

    def _wm_pick(self):
        f, _ = QFileDialog.getOpenFileName(self, "Логотип для водяного знака", "",
                                           "Картинки (*.png *.webp *.jpg *.jpeg)")
        if not f:
            return
        try:
            self._wm_image = wmark.encode_file(f)
        except Exception as e:
            QMessageBox.warning(self, "Логотип не открылся", str(e))
            return
        self._wm_show_logo()

    def _wm_show_logo(self):
        if not self._wm_image:
            self.g_wm_preview.setText("не выбран")
            return
        import base64
        pm = QPixmap()
        pm.loadFromData(base64.b64decode(self._wm_image))
        self.g_wm_preview.setPixmap(pm.scaledToHeight(40, Qt.SmoothTransformation))

    def _load_q(self, level):
        q = self.prof["quality_levels"][level]
        for fmt in self.g_q:
            self.g_q[fmt].setValue(int(q.get(fmt, 80)))
            self.g_qmin[fmt].setValue(int(self.prof["quality_min"].get(fmt, 40)))

    def _store_q(self, level):
        for fmt in self.g_q:
            self.prof["quality_levels"][level][fmt] = self.g_q[fmt].value()
            self.prof["quality_min"][fmt] = min(self.g_qmin[fmt].value(), self.g_q[fmt].value())

    def _level_changed(self):
        self._store_q(self._level_shown)
        self._level_shown = self.g_level.currentData()
        self._load_q(self._level_shown)

    def _store_general(self):
        p = self.prof
        p["title"] = self.g_title.text().strip() or "Мой профиль"
        p["mode"] = "quality" if self.g_mode_q.isChecked() else "smart" if self.g_mode_s.isChecked() else "weight"
        self._store_q(self._level_shown)
        p["level"] = self.g_level.currentData()
        p["layout"] = self.g_layout.currentData()
        p["folders"] = self.g_folders.currentData()
        p["naming"] = self.g_naming.text().strip()
        pref = self.g_prefix.text().strip() or "/"
        p["url_prefix"] = pref if pref.endswith("/") else pref + "/"
        p["reports"] = {k: cb.isChecked() for k, cb in self.g_rep.items()}
        p["locked"] = self.g_locked.isChecked()
        wm = wmark.normalize(p.get("watermark"))
        wm.update(position=self.g_wm_pos.currentData(), opacity=self.g_wm_op.value() / 100,
                  size=self.g_wm_size.value() / 100, min_width=self.g_wm_min.value())
        if self.g_wm_text.isChecked() and self.g_wm_textf.text().strip():
            wm.update(text=self.g_wm_textf.text().strip(), image=None)
        elif self.g_wm_img.isChecked() and self._wm_image:
            wm.update(image=self._wm_image, text="")
        else:
            wm.update(image=None, text="")
        p["watermark"] = wm

    # ---------- tab: preview
    def _tab_preview(self):
        w = QWidget()
        v = QVBoxLayout(w)
        row = QHBoxLayout()
        self.p_file = QComboBox()
        for f in self.samples[:200]:
            self.p_file.addItem(Path(f).name, f)
        row.addWidget(QLabel("Фото:"))
        row.addWidget(self.p_file, 1)
        b = QPushButton("Выбрать фото…")
        b.clicked.connect(self._pick_sample)
        row.addWidget(b)
        v.addLayout(row)
        row2 = QHBoxLayout()
        self.p_var = QComboBox()
        self.p_w = QComboBox()
        self.p_fmt = QComboBox()
        for lbl, c in (("Тип:", self.p_var), ("Ширина:", self.p_w), ("Формат:", self.p_fmt)):
            row2.addWidget(QLabel(lbl))
            row2.addWidget(c)
        self.p_zoom = combo([(0, "вписать"), (1, "100 %"), (2, "200 %"), (4, "400 %")], 2)
        self.p_zoom.setToolTip("Увеличение — по пикселям, без сглаживания: так видны артефакты сжатия")
        self.p_zoom.currentIndexChanged.connect(self._show_images)
        row2.addWidget(QLabel("Масштаб:"))
        row2.addWidget(self.p_zoom)
        self.p_blink = QCheckBox("Мигать A/B")
        self.p_blink.setToolTip("Справа по очереди: результат и тот же кадр без сжатия.\n"
                                "Если разницу не заметно — сжатие ничего не испортило")
        self.p_blink.toggled.connect(self._blink_toggled)
        row2.addWidget(self.p_blink)
        self._blink_timer = QTimer(self)
        self._blink_timer.setInterval(700)
        self._blink_timer.timeout.connect(self._blink_step)
        self._blink_on = False
        row2.addStretch()
        go = QPushButton("Показать")
        go.setObjectName("primary")
        go.clicked.connect(self._run_preview)
        row2.addWidget(go)
        v.addLayout(row2)
        self.p_var.currentIndexChanged.connect(self._preview_var_changed)
        self.p_info = hint("Выберите фото и нажмите «Показать». Результат делается теми же настройками, что и пачка.")
        v.addWidget(self.p_info)

        split = QSplitter(Qt.Horizontal)
        box_l, self.p_scroll_l, self.p_img_l = self._img_pane("Тот же кадр без сжатия (размер, резкость, знак — как в результате)")
        box_r, self.p_scroll_r, self.p_img_r = self._img_pane("Результат")
        self.p_cap_r = box_r.findChild(QLabel)
        split.addWidget(box_l)
        split.addWidget(box_r)
        split.setStretchFactor(0, 1)
        split.setStretchFactor(1, 1)
        split.setSizes([500, 500])
        v.addWidget(split, 1)
        for a, b in ((self.p_scroll_l, self.p_scroll_r), (self.p_scroll_r, self.p_scroll_l)):
            a.horizontalScrollBar().valueChanged.connect(b.horizontalScrollBar().setValue)
            a.verticalScrollBar().valueChanged.connect(b.verticalScrollBar().setValue)
        self._pix = (None, None)
        return w

    def _img_pane(self, title):
        box = QWidget()
        lay = QVBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        cap = QLabel(title)
        cap.setObjectName("muted")
        lay.addWidget(cap)
        sc = QScrollArea()
        sc.setAlignment(Qt.AlignCenter)
        img = QLabel()
        img.setAlignment(Qt.AlignCenter)
        img.setStyleSheet("background: #e9ecf1;")
        sc.setWidget(img)
        sc.setWidgetResizable(False)
        lay.addWidget(sc, 1)
        return box, sc, img

    def _tab_changed(self, idx):
        if self.cur >= 0:
            self._store(self.cur)
        if idx == 2:
            self.p_var.blockSignals(True)
            cur = self.p_var.currentData()
            self.p_var.clear()
            for v in self.variants:
                self.p_var.addItem(v["title"], v["key"])
            i = self.p_var.findData(cur)
            self.p_var.setCurrentIndex(max(i, 0))
            self.p_var.blockSignals(False)
            self._preview_var_changed()

    def _variant_by_key(self, key):
        return next((v for v in self.variants if v["key"] == key), None)

    def _preview_var_changed(self):
        v = self._variant_by_key(self.p_var.currentData())
        self.p_w.clear()
        self.p_fmt.clear()
        if not v:
            return
        self.p_w.addItem("самая крупная", None)
        for x in sorted(v["widths"], reverse=True):
            self.p_w.addItem("исходная" if x == 0 else f"{x} px", x)
        for f in v["formats"]:
            self.p_fmt.addItem(dict(FORMATS).get(f, f), f)

    def _pick_sample(self):
        f, _ = QFileDialog.getOpenFileName(self, "Фото для проверки", "",
                                           "Изображения (*.jpg *.jpeg *.png *.webp *.tif *.tiff *.bmp *.avif *.heic)")
        if f:
            self.p_file.insertItem(0, Path(f).name, f)
            self.p_file.setCurrentIndex(0)

    def _run_preview(self):
        src = self.p_file.currentData()
        v = self._variant_by_key(self.p_var.currentData())
        if not src or not v:
            self.p_info.setText("Сначала выберите фото.")
            return
        self._store_general()
        try:
            prof = normalize({**self.prof, "variants": [v]})
        except ProfileError as e:
            self.p_info.setText(f"Ошибка в настройках: {e}")
            return
        nv = prof["variants"][0]
        w = self.p_w.currentData()
        if w == 0:
            w = None
        self.p_info.setText("Делаю…")
        self.pw = PreviewWorker(src, nv, prof, w, self.p_fmt.currentData())
        self.pw.done.connect(self._preview_done)
        self.pw.start()

    def _preview_done(self, info):
        if info.get("error") and "data" not in info:
            self.p_info.setText(info["error"])
            self._pix = (None, None)
            self._show_images()
            return
        kb = info["bytes"] / 1024
        cap = f" · лимит {info['cap'] // 1024} КБ" if info.get("cap") else " · без лимита"
        over = "  ⚠ не влез в лимит даже при минимальном качестве" if info.get("over") else ""
        skipped = f" · пропущены (мало пикселей): {', '.join(map(str, info['skipped']))} px" if info.get("skipped") else ""
        q = f"качество {info['q']}" if info.get("q") is not None else "без потерь"
        fid = info.get("fidelity")
        if fid is not None and info.get("q") is not None:
            verdict = ("отличий не видно и при увеличении" if fid >= 40 else
                       "отличия заметны только при увеличении" if fid >= 36 else "отличия можно заметить")
            q += f", точность {fid:.1f} дБ — {verdict}"
        self.p_info.setText(
            f"Исходник {info['src_px'][0]}×{info['src_px'][1]}, {info['src_bytes'] / 1024 / 1024:.1f} МБ  →  "
            f"результат {info['w']}×{info['h']} {info['fmt'].upper()}, {q}, <b>{kb:.0f} КБ</b>{cap}{over}{skipped}")
        self.p_info.setTextFormat(Qt.RichText)
        self._pix = (pil_to_pixmap(info["source_img"]), pil_to_pixmap(info["result_img"]))
        self._show_images()

    def _blink_toggled(self, on):
        self._blink_on = False
        if on:
            self._blink_timer.start()
        else:
            self._blink_timer.stop()
        self._show_images()

    def _blink_step(self):
        self._blink_on = not self._blink_on
        self._show_images()

    def _show_images(self):
        right = self._pix[1]
        if self.p_blink.isChecked() and self._blink_on and self._pix[0] is not None:
            right = self._pix[0]
        if self.p_cap_r is not None:
            self.p_cap_r.setText("Без сжатия  (B)" if right is not None and right is self._pix[0] else
                                 "Результат  (A)" if self.p_blink.isChecked() else "Результат")
        z = self.p_zoom.currentData()
        for pix, lbl, sc in ((self._pix[0], self.p_img_l, self.p_scroll_l), (right, self.p_img_r, self.p_scroll_r)):
            if pix is None:
                lbl.clear()
                lbl.resize(10, 10)
                continue
            if z == 0:
                vp = sc.viewport().size()
                pix = pix.scaled(vp, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            elif z > 1:
                pix = pix.scaled(pix.width() * z, pix.height() * z, Qt.KeepAspectRatio, Qt.FastTransformation)
            lbl.setPixmap(pix)
            lbl.resize(pix.size())

    # ---------- save
    def _sync(self):
        if 0 <= self.cur < len(self.variants):
            self._store(self.cur)
        for i, v in enumerate(self.variants):  # галочки «делать / не делать» у всех строк
            it = self.vlist.item(i)
            if it is not None:
                v["disabled"] = it.checkState() != Qt.Checked

    def _collect(self) -> dict | None:
        self._sync()
        self._store_general()
        prof = copy.deepcopy(self.prof)
        active = [v for v in prof["variants"] if not v.get("disabled")]
        if not active:
            QMessageBox.warning(self, "Нечего делать", "Включите хотя бы один тип картинок.")
            return None
        for v in prof["variants"]:
            if not v["formats"]:
                QMessageBox.warning(self, "Нет формата", f"У типа «{v['title']}» не выбран ни один формат.")
                return None
        try:
            return normalize(prof)
        except ProfileError as e:
            QMessageBox.warning(self, "Ошибка в настройках", str(e))
            return None

    def _export(self):
        prof = self._collect()
        if not prof:
            return
        f, _ = QFileDialog.getSaveFileName(self, "Сохранить профиль", f"{slugify(prof['title'], 'profile')}.photopack",
                                           "Профиль PhotoPack (*.photopack)")
        if f:
            from ..presets import save_profile_file
            save_profile_file(prof, f)
            self.export_path = f
            QMessageBox.information(self, "Сохранено", f"Профиль сохранён:\n{f}\n\nЕго можно отправить коллеге: "
                                    "в PhotoPack он загружается через «Свой профиль».")

    def _accept(self):
        prof = self._collect()
        if prof:
            self.saved_profile = prof
            self.accept()


def find_samples(paths: list[str], limit: int = 200) -> list[str]:
    """Фото для вкладки «Проверка на фото» из добавленных файлов и папок (архивы не открываем)."""
    exts = {".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff", ".bmp", ".avif", ".heic", ".heif"}
    out = []

    def ok(f):
        try:
            with Image.open(f) as im:
                im.size  # только заголовок
            return True
        except Exception:
            return False

    for p in paths:
        if os.path.isfile(p) and Path(p).suffix.lower() in exts and ok(p):
            out.append(p)
        elif os.path.isdir(p):
            for dp, dn, fn in os.walk(p):
                dn[:] = [d for d in dn if not d.startswith(("PhotoPack_", "."))]
                for n in sorted(fn):
                    f = os.path.join(dp, n)
                    if Path(n).suffix.lower() in exts and ok(f):
                        out.append(f)
                        if len(out) >= limit:
                            return out
    return out
