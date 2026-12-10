"""Окно PhotoPack: перетащи → выбери, для чего → «Сделать» → Проверка → прогресс → Готово."""
from __future__ import annotations

import json
import os
import sys
import time
from html import escape as html_escape
from pathlib import Path

from PySide6.QtCore import QEvent, QPoint, QRect, QStandardPaths, Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QIcon, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QCheckBox, QFileDialog, QFrame, QHBoxLayout, QLabel, QMainWindow, QMenu,
    QMessageBox, QProgressBar, QPushButton, QRadioButton, QSizePolicy, QSlider,
    QStackedWidget, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from .. import __version__, applog
from .. import install as inst
from ..cache import Cache, find_previous, remember_run
from ..ingest import collect
from ..skumap import TABLE_EXT, SkuError
from ..skumap import load as load_sku
from ..presets import ProfileError, apply_overrides, load_profile
from ..report import human, write_all
from ..runner import build_tasks, default_out_dir, default_workers, estimate, estimate_seconds, run
from ..pipeline import UPSCALED_MARK

SCENARIOS = [
    ("site", "Для сайта: каталог и карточка товара",
     "Размеры для мобильных и ПК: каталог, товар, миниатюры, зум, соцсети"),
    ("compress", "Только сжать", "Размер и формат не меняются, вес становится меньше"),
    ("marketplace", "Для маркетплейса (WB / Ozon)", "900×1200, белый фон, JPEG высокого качества"),
    ("cms_master", "Один большой файл для CMS", "Если сайт сам нарезает картинки нужных размеров"),
]
LEVELS = [
    ("light", "Лёгкий вес", "Файлы минимального веса. Хорошо для каталогов с сотнями товаров."),
    ("economy", "Экономный", "Чуть чище лёгкого, вес всё ещё маленький. Для больших каталогов с крупными фото."),
    ("balance", "Баланс", "Хорошее качество при небольшом весе. Подходит в большинстве случаев."),
    ("high", "Высокое качество", "Мелкие детали и текстуры чётче, файлы примерно на 15–25 % тяжелее баланса."),
    ("quality", "Максимум качества", "Максимум деталей, файлы тяжелее. Для премиальных товаров и зума."),
    ("lossless", "Без потерь", "Каждый пиксель как в оригинале (WebP). Если файл не влезает в лимит веса — качество 95. "
                               "Выгодно для товаров на белом фоне: украшения, техника."),
]

STYLE = """
QWidget { font-size: 10pt; color: #1d2330; }
QMainWindow, QStackedWidget > QWidget { background: #f5f6f8; }
QLabel#h1 { font-size: 17pt; font-weight: 600; }
QLabel#h2 { font-size: 11pt; font-weight: 600; margin-top: 6px; }
QLabel#muted { color: #687083; }
QLabel#big { font-size: 13pt; }
QFrame#card { background: #ffffff; border: 1px solid #e1e4ea; border-radius: 10px; }
QFrame#drop { background: #ffffff; border: 2px dashed #b9c1ce; border-radius: 12px; }
QFrame#drop[active="true"] { background: #eef3ff; border-color: #2f6fed; }
QFrame#drop[filled="true"] { border-style: solid; border-color: #8fb0f5; }
QPushButton { background: #ffffff; border: 1px solid #c9ced8; border-radius: 7px; padding: 7px 14px; }
QPushButton:hover { border-color: #2f6fed; }
QPushButton:disabled { color: #a3a9b5; border-color: #e1e4ea; }
QPushButton#primary { background: #2f6fed; color: white; border: none; font-weight: 600;
                      font-size: 11pt; padding: 10px 26px; }
QPushButton#primary:hover { background: #2559c7; }
QPushButton#primary:disabled { background: #a9bff2; color: #eef2fb; }
QPushButton#link { border: none; background: transparent; color: #2f6fed; padding: 2px 4px; }
QRadioButton { spacing: 8px; padding: 2px 0; }
QProgressBar { border: none; background: #e3e7ee; border-radius: 6px; height: 12px; text-align: center; }
QProgressBar::chunk { background: #2f6fed; border-radius: 6px; }
QTreeWidget { background: #ffffff; border: 1px solid #e1e4ea; border-radius: 8px; }
QFrame#bubble { background: #ffffff; border-radius: 10px; }
QPushButton#help { border-radius: 14px; padding: 4px 10px; font-weight: 600; }
"""


# ------------------------------------------------------------------ helpers

def plural(n: int, forms: tuple[str, str, str]) -> str:
    n100, n10 = abs(n) % 100, abs(n) % 10
    if 10 < n100 < 20:
        f = forms[2]
    elif n10 == 1:
        f = forms[0]
    elif 2 <= n10 <= 4:
        f = forms[1]
    else:
        f = forms[2]
    return f"{n:,}".replace(",", " ") + " " + f


def fmt_time(sec: float) -> str:
    sec = int(round(sec))
    if sec < 60:
        return f"{max(sec, 1)} с"
    m, s = divmod(sec, 60)
    if m < 60:
        return f"{m} мин {s} с" if s else f"{m} мин"
    h, m = divmod(m, 60)
    return f"{h} ч {m} мин"


def label(text="", name=None, wrap=True) -> QLabel:
    lb = QLabel(text)
    if name:
        lb.setObjectName(name)
    lb.setWordWrap(wrap)
    return lb


def button(text, name=None, slot=None) -> QPushButton:
    b = QPushButton(text)
    if name:
        b.setObjectName(name)
    b.setCursor(Qt.PointingHandCursor)
    if slot:
        b.clicked.connect(slot)
    return b


def card() -> tuple[QFrame, QVBoxLayout]:
    f = QFrame()
    f.setObjectName("card")
    lay = QVBoxLayout(f)
    lay.setContentsMargins(16, 12, 16, 14)
    return f, lay


def fill_tree(tree: QTreeWidget, groups: list) -> None:
    """groups: [(заголовок, [(файл, пояснение), …], раскрыть?)]. Заголовок — на всю ширину."""
    tree.clear()
    fm = tree.fontMetrics()
    col0 = 120
    for title, rows, expand in groups:
        if not rows:
            continue
        it = QTreeWidgetItem([f"{title}: {len(rows)}", ""])
        tree.addTopLevelItem(it)
        it.setFirstColumnSpanned(True)
        for a, b in rows:
            ch = QTreeWidgetItem(it, [a, b])
            ch.setToolTip(1, b)
            col0 = max(col0, fm.horizontalAdvance(a))
        it.setExpanded(expand)
    if not tree.topLevelItemCount():
        it = QTreeWidgetItem(["✔ Замечаний нет", ""])
        tree.addTopLevelItem(it)
        it.setFirstColumnSpanned(True)
    tree.setColumnWidth(0, min(col0 + tree.indentation() + 24, 380))


def short(d: str) -> str:
    """Имя для показа: «архив.zip › папка/1.jpg» как есть, обычный путь — только имя файла."""
    return Path(d).name if os.path.isabs(d) else d


def open_path(p) -> None:
    QDesktopServices.openUrl(QUrl.fromLocalFile(str(p)))


SETTINGS_PATH = Path(os.environ.get("APPDATA", Path.home())) / "PhotoPack" / "settings.json"
PROFILES_DIR = SETTINGS_PATH.parent / "profiles"


def load_settings() -> dict:
    try:
        return json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_settings(d: dict) -> None:
    try:
        SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
        SETTINGS_PATH.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


# ------------------------------------------------------------------ workers

class CheckWorker(QThread):
    done = Signal(object, object)
    failed = Signal(str)

    def __init__(self, inputs, prof):
        super().__init__()
        self.inputs, self.prof = inputs, prof

    def run(self):
        try:
            col = collect(self.inputs)
            self.done.emit(col, estimate(col, self.prof))
        except Exception as e:
            self.failed.emit(f"{type(e).__name__}: {e}")


class RunWorker(QThread):
    progress = Signal(int, int, str, float)
    finished_run = Signal(object, float)

    def __init__(self, tasks, cache=None):
        super().__init__()
        self.tasks = tasks
        self.cache = cache
        self._stop = False

    def stop(self):
        self._stop = True

    def run(self):
        t0 = time.perf_counter()

        def cb(done, total, r, elapsed):
            self.progress.emit(done, total, short(r.get("display") or r["src"]), elapsed)

        try:
            results = run(self.tasks, None, cb, should_stop=lambda: self._stop, cache=self.cache)
        except Exception as e:  # не должно случаться: ошибки файлов ловятся внутри
            results = [{"id": -1, "src": "", "ok": False, "error": f"{type(e).__name__}: {e}",
                        "warnings": [], "outputs": [], "src_bytes": 0, "src_px": None}]
        self.finished_run.emit(results, time.perf_counter() - t0)


# ------------------------------------------------------------------ drop zone

class DropZone(QFrame):
    changed = Signal()
    demo_requested = Signal()
    EMPTY_TITLE = "⬇  Перетащите сюда фото, папку или архив"
    EMPTY_SUB = "JPG, PNG, WEBP, TIFF, HEIC · архивы ZIP, 7z, RAR · можно сразу несколько"

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("drop")
        self.setAcceptDrops(True)
        self.setMinimumHeight(170)
        self.paths: list[str] = []
        self.table: str | None = None  # таблица артикулов .xlsx/.csv

        lay = QVBoxLayout(self)
        lay.setAlignment(Qt.AlignVCenter)  # не AlignCenter: иначе подписи сжимаются и переносятся
        self.title = label(self.EMPTY_TITLE, "big")
        self.title.setAlignment(Qt.AlignCenter)
        self.sub = label(self.EMPTY_SUB, "muted")
        self.sub.setAlignment(Qt.AlignCenter)
        row = QHBoxLayout()
        row.setAlignment(Qt.AlignCenter)
        row.addWidget(button("Выбрать файлы", slot=self.pick_files))
        row.addWidget(button("Выбрать папку", slot=self.pick_dir))
        self.clear_btn = button("Очистить", "link", self.clear)
        self.clear_btn.hide()
        row.addWidget(self.clear_btn)
        self.table_btn = button("＋ Таблица артикулов…", "link", self.pick_table)
        self.table_btn.setToolTip("Excel или CSV: папка или файл с фото → артикул и название.\n"
                                  "Файлы и папки результата назовутся по артикулу, alt — по названию.\n"
                                  "Можно и просто перетащить таблицу сюда вместе с фото.")
        row.addWidget(self.table_btn)
        lay.addWidget(self.title)
        lay.addWidget(self.sub)
        lay.addSpacing(6)
        lay.addLayout(row)
        drow = QHBoxLayout()
        drow.setAlignment(Qt.AlignCenter)
        self.demo_btn = button("Нет фото под рукой? Попробовать на примере (3 фото)", "link",
                               lambda: self.demo_requested.emit())
        drow.addWidget(self.demo_btn)
        lay.addLayout(drow)

    def _set_prop(self, name, val):
        self.setProperty(name, val)
        self.style().unpolish(self)
        self.style().polish(self)

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()
            self._set_prop("active", True)

    def dragLeaveEvent(self, e):
        self._set_prop("active", False)

    def dropEvent(self, e):
        self._set_prop("active", False)
        self.add([u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()])
        e.acceptProposedAction()

    def pick_files(self):
        files, _ = QFileDialog.getOpenFileNames(
            self, "Выберите фото", "",
            "Фото и архивы (*.jpg *.jpeg *.png *.webp *.tif *.tiff *.bmp *.avif *.heic *.heif *.zip *.7z *.rar);;"
            "Все файлы (*)")
        self.add(files)

    def pick_table(self):
        f, _ = QFileDialog.getOpenFileName(self, "Таблица артикулов", "", "Таблица (*.xlsx *.xlsm *.csv)")
        if f:
            self.add([f])

    def pick_dir(self):
        d = QFileDialog.getExistingDirectory(self, "Выберите папку с фото")
        if d:
            self.add([d])

    def add(self, paths):
        for p in paths:
            p = os.path.normpath(p)
            if not p:
                continue
            if Path(p).suffix.lower() in TABLE_EXT and os.path.isfile(p):
                self.table = p  # таблица — не фото: отдельно
            elif p not in self.paths:
                self.paths.append(p)
        self._refresh()

    def clear(self):
        self.paths = []
        self.table = None
        self._refresh()

    def _refresh(self):
        if self.paths:
            dirs = sum(1 for p in self.paths if os.path.isdir(p))
            arcs = sum(1 for p in self.paths if Path(p).suffix.lower() in (".zip", ".7z", ".rar"))
            files = len(self.paths) - dirs - arcs
            parts = []
            if dirs:
                parts.append(plural(dirs, ("папка", "папки", "папок")))
            if arcs:
                parts.append(plural(arcs, ("архив", "архива", "архивов")))
            if files:
                parts.append(plural(files, ("файл", "файла", "файлов")))
            self.title.setText("✔  Добавлено: " + ", ".join(parts))
            names = ", ".join(Path(p).name for p in self.paths[:3])
            more = f" и ещё {len(self.paths) - 3}" if len(self.paths) > 3 else ""
            self.sub.setText(f"{names}{more} · можно перетащить ещё")
            self.clear_btn.show()
            self.demo_btn.hide()
        else:
            self.demo_btn.show()
            self.title.setText("✔  Таблица артикулов добавлена — теперь фото" if self.table else self.EMPTY_TITLE)
            self.sub.setText(self.EMPTY_SUB)
            self.clear_btn.setVisible(bool(self.table))
        if self.table:
            self.sub.setText(self.sub.text() + f"\nТаблица артикулов: {Path(self.table).name}")
        self.table_btn.setText("Другая таблица…" if self.table else "＋ Таблица артикулов…")
        self._set_prop("filled", bool(self.paths))
        self.changed.emit()


# ------------------------------------------------------------------ подсказки поверх окна

class CoachOverlay(QWidget):
    """Затемняет окно, подсвечивает элемент и показывает пояснение. Шаги: [(виджет, заголовок, текст)]."""
    finished = Signal()

    def __init__(self, host: QWidget, steps):
        super().__init__(host)
        self.host, self.steps, self.i = host, steps, 0
        self.hole = QRect()
        self.bubble = QFrame(self)
        self.bubble.setObjectName("bubble")
        self.bubble.setFixedWidth(380)
        bl = QVBoxLayout(self.bubble)
        bl.setContentsMargins(18, 14, 18, 14)
        self.b_title = label("", "h2")
        self.b_text = label("")
        bl.addWidget(self.b_title)
        bl.addWidget(self.b_text)
        row = QHBoxLayout()
        self.b_skip = button("Пропустить", "link", self.close_tips)
        row.addWidget(self.b_skip)
        row.addStretch()
        self.b_count = label("", "muted", wrap=False)
        row.addWidget(self.b_count)
        self.b_next = button("Далее", "primary", self.next)
        row.addWidget(self.b_next)
        bl.addLayout(row)
        host.installEventFilter(self)
        self.setGeometry(host.rect())
        self.show()
        self.raise_()
        self._show_step()

    def eventFilter(self, obj, e):
        if obj is self.host and e.type() == QEvent.Resize:
            self.setGeometry(self.host.rect())
            self._place()
        return False

    def _show_step(self):
        w, title, text = self.steps[self.i]
        self.b_title.setText(title)
        self.b_text.setText(text)
        self.b_count.setText(f"{self.i + 1} из {len(self.steps)}  ")
        last = self.i == len(self.steps) - 1
        self.b_next.setText("Понятно" if last else "Далее")
        self.b_skip.setVisible(not last)
        self._place()

    def _place(self):
        w = self.steps[self.i][0]
        top_left = w.mapTo(self.host, QPoint(0, 0))
        self.hole = QRect(top_left, w.size()).adjusted(-6, -6, 6, 6)
        self.bubble.adjustSize()
        bw, bh = self.bubble.width(), self.bubble.height()
        x = max(12, min(self.hole.left(), self.width() - bw - 12))
        y = self.hole.bottom() + 12
        if y + bh > self.height() - 8:
            y = max(8, self.hole.top() - bh - 12)
        self.bubble.move(x, y)
        self.update()

    def paintEvent(self, _):
        pnt = QPainter(self)
        pnt.setRenderHint(QPainter.Antialiasing)
        path = QPainterPath()
        path.addRect(self.rect())
        hole = QPainterPath()
        hole.addRoundedRect(self.hole, 12, 12)
        pnt.fillPath(path.subtracted(hole), QColor(20, 25, 35, 150))
        pnt.setPen(QPen(QColor("#2f6fed"), 2))
        pnt.drawRoundedRect(self.hole, 12, 12)

    def mousePressEvent(self, e):
        e.accept()  # клики мимо пузыря не проходят в окно

    def next(self):
        if self.i < len(self.steps) - 1:
            self.i += 1
            self._show_step()
        else:
            self.close_tips()

    def close_tips(self):
        self.host.removeEventFilter(self)
        self.hide()
        self.deleteLater()
        self.finished.emit()


# ------------------------------------------------------------------ горячая папка

class HotWorker(QThread):
    event = Signal(str, str)

    def __init__(self, folder, prof, out_dir, sku):
        super().__init__()
        self.args = (folder, prof, out_dir, sku)
        self._stop = False
        self.watcher = None

    def run(self):
        from ..watch import Watcher
        folder, prof, out_dir, sku = self.args
        try:
            self.watcher = Watcher(folder, prof, out_dir, sku, interval=5,
                                   on_event=lambda k, txt, d=None: self.event.emit(k, txt),
                                   should_stop=lambda: self._stop)
            self.watcher.loop()
        except Exception as e:
            self.event.emit("error", f"Не удалось начать: {e}")
            self.event.emit("stop", "")


class HotFolderDialog(QWidget):
    """Отдельное окно: папка → (профиль с главного экрана) → результат; журнал событий."""

    def __init__(self, main):
        super().__init__(main, Qt.Window)
        from ..watch import default_out
        self._default_out = default_out
        self.main = main
        self.worker = None
        self.setWindowTitle("Горячая папка — PhotoPack")
        self.resize(640, 520)
        st = main.settings
        self.folder = st.get("hot_folder") or ""
        self.out = st.get("hot_out") or ""
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 14, 18, 14)
        lay.addWidget(label("Горячая папка", "h1"))
        lay.addWidget(label("Положите фото (или папки товаров, архивы) в эту папку — программа сама сделает "
                            "результат. Удобно, когда фотограф или склад выгружают фото в общую папку. "
                            "Исходники не трогаются, готовые фото не переделываются.", "muted"))
        c, cl = card()
        r1 = QHBoxLayout()
        r1.addWidget(label("Следить за:", wrap=False))
        self.f_label = label("", wrap=False)
        self.f_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        r1.addWidget(self.f_label, 1)
        self.f_btn = button("Выбрать…", slot=self._pick_folder)
        r1.addWidget(self.f_btn)
        cl.addLayout(r1)
        r2 = QHBoxLayout()
        r2.addWidget(label("Результат:", wrap=False))
        self.o_label = label("", "muted", wrap=False)
        self.o_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        r2.addWidget(self.o_label, 1)
        self.o_btn = button("Изменить…", slot=self._pick_out)
        r2.addWidget(self.o_btn)
        cl.addLayout(r2)
        self.p_label = label("", "muted")
        cl.addWidget(self.p_label)
        lay.addWidget(c)
        self.status = label("", "big")
        lay.addWidget(self.status)
        from PySide6.QtWidgets import QListWidget
        self.log = QListWidget()
        lay.addWidget(self.log, 1)
        foot = QHBoxLayout()
        self.open_btn = button("📂  Открыть результат", slot=lambda: self._out_path() and open_path(self._out_path()))
        foot.addWidget(self.open_btn)
        foot.addStretch()
        self.go = button("Начать следить  ▶", "primary", self._toggle)
        foot.addWidget(self.go)
        lay.addLayout(foot)
        self._refresh()

    def _out_path(self) -> Path | None:
        if self.out:
            return Path(self.out)
        return self._default_out(Path(self.folder)) if self.folder else None

    def _refresh(self):
        running = bool(self.worker and self.worker.isRunning())
        self.f_label.setText(self.folder or "не выбрана")
        o = self._out_path()
        self.o_label.setText(str(o) if o else "рядом с горячей папкой, «PhotoPack_<имя папки>»")
        try:
            prof = self.main._build_profile()
            table = f" · таблица артикулов: {Path(self.main.drop.table).name}" if self.main.drop.table else ""
            self.p_label.setText(f"Настройки — как на главном экране: «{prof['title']}»{table}")
        except Exception as e:
            self.p_label.setText(f"Профиль не подходит: {e}")
        for b in (self.f_btn, self.o_btn):
            b.setEnabled(not running)
        self.go.setEnabled(bool(self.folder))
        self.go.setText("■  Остановить" if running else "Начать следить  ▶")
        if not running:
            self.status.setText("Не запущено" if self.folder else "Выберите папку, за которой следить")

    def _save(self):
        self.main.settings["hot_folder"] = self.folder
        self.main.settings["hot_out"] = self.out
        self.main._persist()

    def _pick_folder(self):
        d = QFileDialog.getExistingDirectory(self, "За какой папкой следить", self.folder)
        if d:
            self.folder = os.path.normpath(d)
            self._save()
            self._refresh()

    def _pick_out(self):
        d = QFileDialog.getExistingDirectory(self, "Куда класть результат", self.out or self.folder)
        if d:
            self.out = os.path.normpath(d)
            self._save()
            self._refresh()

    def _toggle(self):
        if self.worker and self.worker.isRunning():
            self.worker._stop = True
            self.go.setEnabled(False)
            self.status.setText("Останавливаю (дорабатываю начатые фото)…")
            return
        try:
            prof = self.main._build_profile()
            sku = load_sku(self.main.drop.table) if self.main.drop.table else None
        except (ProfileError, ValueError, SkuError) as e:
            QMessageBox.warning(self, "Не получается начать", str(e))
            return
        self.log.clear()
        self.worker = HotWorker(self.folder, prof, self.out or None, sku)
        self.worker.event.connect(self._on_event)
        self.worker.finished.connect(self._refresh)
        self.worker.start()
        self._refresh()
        self.status.setText("Слежу за папкой — можно свернуть окно")

    def _on_event(self, kind, text):
        if text:
            self.log.addItem(text)
            self.log.scrollToBottom()
        applog.log.info("Горячая папка: %s", text)
        if kind == "busy":
            self.status.setText("Обрабатываю новые фото…")
        elif kind in ("done", "idle", "start"):
            self.status.setText("Слежу за папкой — можно свернуть окно")
        elif kind == "error":
            self.status.setText("Ошибка — подробности в журнале ниже")

    def stop_and_wait(self):
        if self.worker and self.worker.isRunning():
            self.worker._stop = True
            self.worker.wait()

    def closeEvent(self, e):
        if self.worker and self.worker.isRunning():
            if QMessageBox.question(self, "Горячая папка работает",
                                    "Остановить слежение и закрыть это окно?") != QMessageBox.Yes:
                e.ignore()
                return
            self.stop_and_wait()
        e.accept()


# ------------------------------------------------------------------ main window

class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"PhotoPack {__version__}")
        self.resize(760, 760)
        self.settings = load_settings()
        self.custom_profile: str | None = self.settings.get("custom_profile")
        if self.custom_profile and not Path(self.custom_profile).exists():
            self.custom_profile = None
        self.out_custom: str | None = self.settings.get("out_dir")
        self.prof = None
        self.col = None
        self.tasks = []
        self.results = []
        self.out_dir: Path | None = None
        self.worker = None
        self.sku = None
        self.hot = None

        self.stack = QStackedWidget()
        self.setCentralWidget(self.stack)
        self.stack.addWidget(self._page_main())
        self.stack.addWidget(self._page_check())
        self.stack.addWidget(self._page_progress())
        self.stack.addWidget(self._page_done())
        self._restore()

    # ---------- page 0: main
    def _page_main(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(22, 18, 22, 18)
        lay.setSpacing(12)
        head = QHBoxLayout()
        head.addWidget(label("PhotoPack", "h1", wrap=False))
        head.addWidget(label("  Фото товаров для сайта за 3 шага", "muted", wrap=False))
        head.addStretch()
        self.hot_btn = button("🔥  Горячая папка", slot=self._open_hot)
        self.hot_btn.setToolTip("Следить за папкой и обрабатывать новые фото автоматически")
        head.addWidget(self.hot_btn)
        self.help_btn = button("?", "help")
        self.help_btn.setToolTip("Подсказки, установка, отчёт для разработчика")
        self.help_menu = QMenu(self)
        self.help_menu.aboutToShow.connect(self._fill_help_menu)
        self.help_btn.setMenu(self.help_menu)
        head.addWidget(self.help_btn)
        self.settings_btn = button("⚙  Настройки", slot=self._open_editor)
        self.settings_btn.setToolTip("Размеры, форматы, лимиты веса, посадка, имена файлов, проверка на фото")
        head.addWidget(self.settings_btn)
        lay.addLayout(head)

        lay.addWidget(label("① Что обработать", "h2"))
        self.drop = DropZone()
        self.drop.changed.connect(self._update_go)
        self.drop.demo_requested.connect(self._try_demo)
        lay.addWidget(self.drop)

        # закреплённый профиль: вместо выбора сценария — одна карточка
        self.lock_card = QWidget()
        lb_lay = QVBoxLayout(self.lock_card)
        lb_lay.setContentsMargins(0, 0, 0, 0)
        lb_lay.setSpacing(12)
        lb_lay.addWidget(label("② Профиль", "h2"))
        lc, lk = card()
        self.lock_text = label("", wrap=True)
        lk.addWidget(self.lock_text)
        lrow = QHBoxLayout()
        lrow.addStretch()
        lrow.addWidget(button("Изменить…", "link", self._unlock))
        lk.addLayout(lrow)
        lb_lay.addWidget(lc)
        lay.addWidget(self.lock_card)

        self.choose_box = QWidget()
        cb_lay = QVBoxLayout(self.choose_box)
        cb_lay.setContentsMargins(0, 0, 0, 0)
        cb_lay.setSpacing(12)
        cb_lay.addWidget(label("② Для чего готовим", "h2"))
        c, cl = card()
        self.scen_group = QButtonGroup(self)
        for i, (key, title, desc) in enumerate(SCENARIOS):
            rb = QRadioButton(title)
            self.scen_group.addButton(rb, i)
            cl.addWidget(rb)
            d = label(desc, "muted")
            d.setContentsMargins(26, 0, 0, 4)
            cl.addWidget(d)
        self.custom_rb = QRadioButton("Свой профиль")
        self.scen_group.addButton(self.custom_rb, len(SCENARIOS))
        crow = QHBoxLayout()
        crow.addWidget(self.custom_rb)
        crow.addStretch()
        crow.addWidget(button("Загрузить профиль…", "link", self._load_custom))
        cl.addLayout(crow)
        self.custom_desc = label("", "muted")
        self.custom_desc.setContentsMargins(26, 0, 0, 0)
        cl.addWidget(self.custom_desc)
        cb_lay.addWidget(c)
        self.scen_group.idToggled.connect(lambda _id, on: on and self._scenario_changed())

        c2, cl2 = card()
        row = QHBoxLayout()
        row.addWidget(label("Что важнее:", wrap=False))
        row.addSpacing(8)
        row.addWidget(label("Лёгкий вес", "muted", wrap=False))
        self.level = QSlider(Qt.Horizontal)
        self.level.setRange(0, len(LEVELS) - 1)
        self.level.setPageStep(1)
        self.level.setTickPosition(QSlider.TicksBelow)
        self.level.setFixedWidth(240)
        self.level.valueChanged.connect(self._level_changed)
        row.addWidget(self.level)
        row.addWidget(label("Качество", "muted", wrap=False))
        row.addStretch()
        cl2.addLayout(row)
        self.level_desc = label("", "muted")
        cl2.addWidget(self.level_desc)
        cb_lay.addWidget(c2)
        lay.addWidget(self.choose_box)

        lay.addWidget(label("③ Куда сохранить", "h2"))
        c3, cl3 = card()
        self.out_group = QButtonGroup(self)
        self.out_near = QRadioButton("Рядом с исходниками, в новую папку «PhotoPack_дата»")
        self.out_pick = QRadioButton("В папку:")
        self.out_group.addButton(self.out_near, 0)
        self.out_group.addButton(self.out_pick, 1)
        cl3.addWidget(self.out_near)
        r2 = QHBoxLayout()
        r2.addWidget(self.out_pick)
        self.out_label = label("не выбрана", "muted", wrap=False)
        self.out_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        r2.addWidget(self.out_label, 1)
        r2.addWidget(button("Выбрать…", slot=self._pick_out))
        cl3.addLayout(r2)
        self.zip_cb = QCheckBox("Дополнительно упаковать результат в ZIP (удобно отправить)")
        cl3.addWidget(self.zip_cb)
        lay.addWidget(c3)

        lay.addStretch()
        foot = QHBoxLayout()
        foot.addWidget(label("Исходники не изменяются", "muted", wrap=False))
        foot.addStretch()
        self.go = button("Сделать  ▶", "primary", self._start_check)
        foot.addWidget(self.go)
        lay.addLayout(foot)
        return w

    # ---------- page 1: check
    def _page_check(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(22, 18, 22, 18)
        lay.setSpacing(12)
        lay.addWidget(label("Проверка", "h1"))
        self.check_busy = QProgressBar()
        self.check_busy.setRange(0, 0)
        self.check_busy.setTextVisible(False)
        lay.addWidget(self.check_busy)
        self.check_summary = label("Проверяю файлы…", "big")
        lay.addWidget(self.check_summary)
        self.check_hint = label("", "muted")
        lay.addWidget(self.check_hint)
        self.check_tree = QTreeWidget()
        self.check_tree.setHeaderHidden(True)
        self.check_tree.setColumnCount(2)
        lay.addWidget(self.check_tree, 1)
        foot = QHBoxLayout()
        foot.addWidget(button("◀  Назад", slot=lambda: self.stack.setCurrentIndex(0)))
        foot.addStretch()
        self.start_btn = button("Начать  ▶", "primary", lambda: self._start_run())
        foot.addWidget(self.start_btn)
        lay.addLayout(foot)
        return w

    # ---------- page 2: progress
    def _page_progress(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(22, 18, 22, 18)
        lay.setSpacing(14)
        lay.addStretch()
        lay.addWidget(label("Обработка…", "h1"))
        self.pbar = QProgressBar()
        self.pbar.setTextVisible(False)
        lay.addWidget(self.pbar)
        self.p_count = label("", "big")
        lay.addWidget(self.p_count)
        self.p_file = label("", "muted")
        lay.addWidget(self.p_file)
        lay.addStretch()
        foot = QHBoxLayout()
        foot.addWidget(label("Можно свернуть окно: работа продолжится", "muted", wrap=False))
        foot.addStretch()
        self.stop_btn = button("Стоп", slot=self._stop)
        foot.addWidget(self.stop_btn)
        lay.addLayout(foot)
        return w

    # ---------- page 3: done
    def _page_done(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(22, 18, 22, 18)
        lay.setSpacing(12)
        self.d_title = label("", "h1")
        lay.addWidget(self.d_title)
        self.d_stats = label("", "big")
        lay.addWidget(self.d_stats)
        self.d_more = label("", "muted")
        lay.addWidget(self.d_more)
        row = QHBoxLayout()
        row.addWidget(button("📂  Открыть папку", "primary", lambda: open_path(self.out_dir)))
        row.addWidget(button("📖  Что где лежит", slot=lambda: self._open_out("readme")))
        row.addWidget(button("📊  Отчёт", slot=lambda: self._open_out("html")))
        self.code_btn = button("</>  Код для сайта", slot=lambda: self._open_out("code"))
        self.code_btn.setToolTip("Готовая HTML-разметка <picture> под каждое фото — для программиста")
        row.addWidget(self.code_btn)
        row.addStretch()
        lay.addLayout(row)
        row2 = QHBoxLayout()
        self.zip_btn = button("🗜  Показать ZIP", slot=lambda: self._open_out("zip_dir"))
        row2.addWidget(self.zip_btn)
        self.retry_btn = button("🔁  Повторить ошибочные", slot=self._retry)
        row2.addWidget(self.retry_btn)
        self.report_btn = button("Отчёт для разработчика…", "link", self._save_report)
        self.report_btn.setToolTip("Логи и настройки в одном zip, без ваших фото — если ошибка непонятна")
        row2.addWidget(self.report_btn)
        row2.addStretch()
        lay.addLayout(row2)
        self.d_tree = QTreeWidget()
        self.d_tree.setHeaderHidden(True)
        self.d_tree.setColumnCount(2)
        lay.addWidget(self.d_tree, 1)
        foot = QHBoxLayout()
        foot.addStretch()
        foot.addWidget(button("Новая пачка", slot=self._new_batch))
        lay.addLayout(foot)
        return w

    def _open_out(self, key):
        files = getattr(self, "out_files", {}) or {}
        if key == "zip_dir":
            if files.get("zip"):
                QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(files["zip"]).parent)))
            return
        if files.get(key):
            open_path(files[key])

    def _cleanup_col(self):
        if self.col is not None:
            self.col.cleanup()

    # ---------- state
    def _restore(self):
        s = self.settings
        idx = s.get("scenario", 0)
        if idx == len(SCENARIOS) and not self.custom_profile:
            idx = 0
        self.unlocked = False
        self.scen_group.button(idx).setChecked(True)
        self._refresh_custom()
        keys = [k for k, _, _ in LEVELS]
        lk = s.get("level_key")
        if lk not in keys:  # настройки до 1.2 хранили номер деления из трёх: 0 лёгкий, 1 баланс, 2 качество
            lk = {0: "light", 1: "balance", 2: "quality"}.get(s.get("level"), "balance")
        self.level.setValue(keys.index(lk))
        self._level_changed(self.level.value())
        self._apply_lock()
        if self.out_custom and Path(self.out_custom).exists():
            self.out_label.setText(self.out_custom)
        else:
            self.out_custom = None
        (self.out_pick if s.get("out_mode") == 1 and self.out_custom else self.out_near).setChecked(True)
        self.zip_cb.setChecked(bool(s.get("zip")))
        self.tips_seen = bool(s.get("tips_seen"))
        self._update_go()

    def _persist(self):
        save_settings({
            "scenario": self.scen_group.checkedId(), "level_key": LEVELS[self.level.value()][0],
            "out_mode": self.out_group.checkedId(), "out_dir": self.out_custom,
            "custom_profile": self.custom_profile, "zip": self.zip_cb.isChecked(),
            "tips_seen": getattr(self, "tips_seen", False),
            "hot_folder": self.settings.get("hot_folder"), "hot_out": self.settings.get("hot_out"),
        })

    def _refresh_custom(self):
        if self.custom_profile:
            try:
                p = load_profile(self.custom_profile)
                self.custom_rb.setText(f"Свой профиль: {p['title']}")
                self.custom_desc.setText(self.custom_profile)
                self.custom_rb.setEnabled(True)
                return
            except ProfileError as e:
                self.custom_desc.setText(f"Ошибка профиля: {e}")
        self.custom_rb.setText("Свой профиль")
        self.custom_rb.setEnabled(False)
        if not self.custom_profile:
            self.custom_desc.setText("Файл .photopack от вашего SEO-специалиста или из прошлого результата")

    def _load_custom(self):
        f, _ = QFileDialog.getOpenFileName(self, "Профиль PhotoPack", "", "Профиль (*.photopack *.json)")
        if not f:
            return
        try:
            load_profile(f)
        except (ProfileError, ValueError) as e:
            QMessageBox.warning(self, "Профиль не подходит", str(e))
            return
        self._use_custom(f)

    def _use_custom(self, path):
        self.custom_profile = str(path)
        self.unlocked = False
        self._refresh_custom()
        self.custom_rb.setChecked(True)
        self._scenario_changed()
        self._persist()

    def _custom_prof(self):
        try:
            return load_profile(self.custom_profile) if self.custom_profile else None
        except (ProfileError, ValueError):
            return None

    def _scenario_changed(self):
        """Свой профиль: ползунок показывает его уровень; закреплённый — прячем выбор."""
        if self.scen_group.checkedId() == len(SCENARIOS):
            p = self._custom_prof()
            if p:
                self.level.setValue([k for k, _, _ in LEVELS].index(p.get("level", "balance")))
        self._apply_lock()

    def _is_locked(self):
        if self.scen_group.checkedId() != len(SCENARIOS) or getattr(self, "unlocked", False):
            return None
        p = self._custom_prof()
        return p if p and p.get("locked") else None

    def _apply_lock(self):
        p = self._is_locked()
        self.choose_box.setVisible(p is None)
        self.lock_card.setVisible(p is not None)
        if p:
            n = len([v for v in p["variants"] if not v.get("disabled")])
            self.lock_text.setText(
                f"🔒  <b>{html_escape(p['title'])}</b> — {plural(n, ('тип', 'типа', 'типов'))} картинок.<br>"
                "Все настройки уже заданы: перетащите фото и нажмите «Сделать».")

    def _unlock(self):
        if QMessageBox.question(self, "Изменить настройки?",
                                "Профиль закреплён составителем, чтобы настройки не меняли случайно.\n"
                                "Показать выбор сценария и качества?") == QMessageBox.Yes:
            self.unlocked = True
            self._apply_lock()

    def _open_editor(self):
        from .editor import ProfileEditor, find_samples
        try:
            prof = self._build_profile(for_editor=True)
        except (ProfileError, ValueError) as e:
            QMessageBox.warning(self, "Профиль не подходит", str(e))
            return
        if self._is_locked() and QMessageBox.question(
                self, "Профиль закреплён", "Этот профиль закреплён составителем. Всё равно открыть настройки?"
        ) != QMessageBox.Yes:
            return
        dlg = ProfileEditor(prof, find_samples(self.drop.paths), self)
        if dlg.exec() != ProfileEditor.Accepted or not dlg.saved_profile:
            return
        new = dlg.saved_profile
        PROFILES_DIR.mkdir(parents=True, exist_ok=True)
        cur = Path(self.custom_profile) if self.custom_profile else None
        if self.scen_group.checkedId() == len(SCENARIOS) and cur and cur.parent == PROFILES_DIR:
            target = cur  # правим свой сохранённый профиль — перезаписываем его
        else:
            from ..naming import slugify
            target = PROFILES_DIR / f"{slugify(new['title'], 'profile')}.photopack"
        from ..presets import save_profile_file
        save_profile_file(new, target)
        self._use_custom(target)
        self.unlocked = False
        self._apply_lock()

    # ---------- подсказки и пример
    def showEvent(self, e):
        super().showEvent(e)
        if not getattr(self, "tips_seen", True) and not getattr(self, "_tips_scheduled", False):
            self._tips_scheduled = True
            QTimer.singleShot(350, self.show_tips)

    def show_tips(self):
        if self.stack.currentIndex() != 0 or getattr(self, "coach", None):
            return
        step2 = self.lock_card if self.lock_card.isVisible() else self.choose_box
        steps = [
            (self.drop, "① Что обработать",
             "Перетащите сюда фото, папку или архив (ZIP, 7z, RAR) — можно сразу несколько.<br>"
             "<b>Одна папка = один товар</b>: имя папки станет именем файлов, например "
             "«A-1024 Кресло» → a-1024-kreslo_catalog_480.webp."),
            (step2, "② Для чего готовим",
             "Не уверены — оставьте «Для сайта»: получатся картинки для каталога, карточки товара, "
             "миниатюр, зума и соцсетей, для телефона и ПК.<br>Ползунок — что важнее: лёгкий вес или качество."),
            (self.go, "③ Сделать",
             "Сначала покажу проверку: сколько фото найдено, сколько файлов получится и за какое время. "
             "Обработка начнётся только после «Начать». Исходники не меняются."),
            (self.settings_btn, "Если нужно точнее",
             "В «⚙ Настройках» — свои размеры, форматы, лимиты веса и проверка на фото.<br>"
             "Хотите сначала посмотреть результат — нажмите «Попробовать на примере» в зоне ①."),
        ]
        self.coach = CoachOverlay(self.stack, steps)
        self.coach.finished.connect(self._tips_done)

    def _fill_help_menu(self):
        m = self.help_menu
        m.clear()
        m.addAction("Подсказки по шагам", self.show_tips)
        m.addSeparator()
        if inst.app_dir() and not inst.running_installed():
            m.addAction("Установить на этот компьютер…", self._install)
        if inst.running_installed():
            m.addAction("Удалить с компьютера…", self._uninstall)
        m.addAction("Сохранить отчёт для разработчика…", self._save_report)
        m.addAction("Открыть папку с логами", lambda: open_path(applog.LOG_DIR))
        m.addSeparator()
        m.addAction(f"О программе (версия {__version__})", self._about)

    def _about(self):
        QMessageBox.about(self, "О программе",
                          f"<b>PhotoPack {__version__}</b><br>Фото товаров для сайта: размеры, форматы, контроль веса."
                          f"<br><br>Автор: Роман Михальчук, <a href='https://seo-drift.ru/'>SEO Drift</a>"
                          f"<br>Telegram: <a href='https://t.me/seo_drift'>@seo_drift</a>"
                          f"<br>Новые версии: <a href='https://github.com/seo-drift/photopack/releases/latest'>GitHub</a>"
                          f"<br><br>Настройки и логи: {html_escape(str(applog.APP_DIR))}")

    def _save_report(self):
        name = f"PhotoPack_отчёт_{time.strftime('%Y-%m-%d_%H%M')}.zip"
        start = str(Path(QStandardPaths.writableLocation(QStandardPaths.DesktopLocation) or Path.home()) / name)
        f, _ = QFileDialog.getSaveFileName(self, "Сохранить отчёт для разработчика", start, "ZIP (*.zip)")
        if not f:
            return
        try:
            applog.make_report(Path(f), {"last_out_dir": str(self.out_dir) if self.out_dir else None})
        except OSError as e:
            QMessageBox.warning(self, "Отчёт не сохранён", str(e))
            return
        QMessageBox.information(self, "Отчёт сохранён",
                                f"Файл: {f}\n\nВ нём логи и настройки программы, без ваших фото. "
                                "Отправьте его разработчику.")

    def _install(self):
        p = inst.paths()
        box = QMessageBox(self)
        box.setWindowTitle("Установить PhotoPack")
        box.setIcon(QMessageBox.Question)
        box.setText(f"Программа будет скопирована в\n{p['dir']}\n\n"
                    "Появятся ярлык в меню «Пуск», пункт «Отправить → PhotoPack» в меню Проводника "
                    "и запись в «Приложениях» Windows (оттуда же её можно удалить).\n"
                    "Права администратора не нужны.")
        desk = QCheckBox("Ярлык на рабочем столе")
        desk.setChecked(True)
        box.setCheckBox(desk)
        ok = box.addButton("Установить", QMessageBox.AcceptRole)
        box.addButton("Отмена", QMessageBox.RejectRole)
        box.exec()
        if box.clickedButton() is not ok:
            return
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            exe = inst.install(desktop=desk.isChecked())
            applog.log.info("Установлено в %s", exe.parent)
        except Exception as e:
            QApplication.restoreOverrideCursor()
            applog.log.exception("Установка не удалась")
            QMessageBox.warning(self, "Не удалось установить", str(e))
            return
        QApplication.restoreOverrideCursor()
        if QMessageBox.question(self, "Установлено",
                                "PhotoPack установлен. Запустить установленную программу и закрыть эту?\n\n"
                                "Папку, из которой вы запускали программу сейчас, после этого можно удалить."
                                ) == QMessageBox.Yes:
            import subprocess
            subprocess.Popen([str(exe), *self.drop.paths], cwd=str(exe.parent))
            self.close()

    def _uninstall(self):
        if QMessageBox.question(self, "Удалить PhotoPack?",
                                "Будут удалены программа, ярлыки и пункт «Отправить → PhotoPack».\n"
                                "Ваши профили и настройки останутся (их можно удалить вручную: "
                                f"{applog.APP_DIR}).") != QMessageBox.Yes:
            return
        inst.uninstall()
        applog.log.info("Удалено")
        QMessageBox.information(self, "Удалено", "PhotoPack удалён. Окно закроется.")
        self.close()

    def _tips_done(self):
        self.coach = None
        self.tips_seen = True
        self._persist()

    def _try_demo(self):
        """Скопировать встроенные демо-фото в «Документы\\PhotoPack\\Пример» и сразу показать проверку."""
        import shutil
        from ..presets import _resource_dir
        src = _resource_dir() / "demo"
        docs = QStandardPaths.writableLocation(QStandardPaths.DocumentsLocation) or str(Path.home())
        dst = Path(docs) / "PhotoPack" / "Пример" / "Фото товаров"
        try:
            shutil.copytree(src, dst, dirs_exist_ok=True)
        except OSError as e:
            QMessageBox.warning(self, "Пример недоступен", f"Не удалось подготовить пример: {e}")
            return
        self.drop.clear()
        self.drop.add([str(dst)])
        if not self._is_locked():
            self.scen_group.button(0).setChecked(True)  # «Для сайта» — показать все типы картинок
        self.out_near.setChecked(True)
        self.demo_dir = str(dst)
        self._start_check()

    def _open_hot(self):
        if self.hot is None:
            self.hot = HotFolderDialog(self)
        self.hot._refresh()
        self.hot.show()
        self.hot.raise_()
        self.hot.activateWindow()

    def _level_changed(self, v):
        self.level_desc.setText(f"{LEVELS[v][1]}: {LEVELS[v][2]}")

    def _pick_out(self):
        d = QFileDialog.getExistingDirectory(self, "Куда сохранить результат")
        if d:
            self.out_custom = os.path.normpath(d)
            self.out_label.setText(self.out_custom)
            self.out_pick.setChecked(True)

    def _update_go(self):
        self.go.setEnabled(bool(self.drop.paths))
        self.go.setToolTip("" if self.drop.paths else "Сначала добавьте фото или папку")

    def _build_profile(self, for_editor=False):
        sid = self.scen_group.checkedId()
        src = self.custom_profile if sid == len(SCENARIOS) else SCENARIOS[sid][0]
        prof = load_profile(src)
        level = LEVELS[self.level.value()][0]
        # у маркетплейса своё качество по умолчанию — ползунок «Баланс» его не перебивает;
        # у закреплённого профиля уровень задан составителем
        if (src == "marketplace" and level == "balance") or self._is_locked():
            level = None
        if for_editor:  # в редактор — со всеми типами, включая выключенные
            if level:
                prof["level"] = level
            return prof
        return apply_overrides(prof, level=level)

    # ---------- flow
    def _start_check(self):
        if getattr(self, "coach", None):
            self.coach.close_tips()
        if self.out_pick.isChecked() and not self.out_custom:
            QMessageBox.information(self, "Папка не выбрана", "Выберите папку для результата или сохраните рядом с исходниками.")
            return
        try:
            self.prof = self._build_profile()
        except (ProfileError, ValueError) as e:
            QMessageBox.warning(self, "Профиль не подходит", str(e))
            return
        self.sku = None
        if self.drop.table:
            try:
                self.sku = load_sku(self.drop.table)
            except SkuError as e:
                QMessageBox.warning(self, "Таблица артикулов не подходит", str(e))
                return
        self._persist()
        self._cleanup_col()
        self.col = None
        self.check_tree.clear()
        self.check_busy.show()
        has_arc = any(Path(p).suffix.lower() in (".zip", ".7z", ".rar") for p in self.drop.paths)
        self.check_summary.setText("Распаковываю архивы и проверяю файлы…" if has_arc else "Проверяю файлы…")
        self.check_hint.setText("")
        self.start_btn.setEnabled(False)
        self.stack.setCurrentIndex(1)
        self.worker = CheckWorker(list(self.drop.paths), self.prof)
        self.worker.done.connect(self._check_done)
        self.worker.failed.connect(lambda m: (self.check_busy.hide(), self.check_summary.setText(f"Не удалось проверить: {m}")))
        self.worker.start()

    def _check_done(self, col, est):
        self.col = col
        self.check_busy.hide()
        n = len(col.sources)
        if not n:
            self.check_summary.setText("Не найдено ни одного фото, которое можно обработать.")
        else:
            secs = estimate_seconds(est)
            arcs = ""
            if col.archives:
                arcs = "\nИз архивов: " + ", ".join(
                    f"{Path(a).name} — {k if k else 'фото нет'}" for a, k in col.archives)
            self.check_summary.setText(
                f"Найдено {plural(n, ('фото', 'фото', 'фото'))} в {plural(est['folders'], ('папке', 'папках', 'папках'))}"
                f" ({human(est['src_bytes'])})\n"
                f"Будет создано ≈ {plural(est['files'], ('файл', 'файла', 'файлов'))}, ориентировочно {fmt_time(secs)}"
                + arcs)
        sku_groups = []
        if self.sku is not None and n:
            found, missing = self.sku.match(col.sources)
            self.check_summary.setText(
                self.check_summary.text() + f"\nАртикулы из «{Path(self.sku.path).name}»: найдены для "
                f"{len(found)} из {plural(n, ('фото', 'фото', 'фото'))} · колонки: {self.sku.columns}")
            sku_groups = [
                ("⚠ Нет в таблице артикулов — назову по папке", [(short(d), "") for d in missing], len(missing) <= 30),
                ("Строки таблицы, для которых нет фото", [(k, "") for k in self.sku.unused()], False),
            ]
        disp = {str(s.path): s.display for s in col.sources}
        self.check_hint.setText("Ниже то, что программа заметила. Запуск это не блокирует: она сама разберётся, как написано."
                                if (est["small"] or est["cmyk"] or col.duplicates or col.skipped or col.broken) else
                                "Всё в порядке, можно начинать.")
        if self.drop.paths == [getattr(self, "demo_dir", None)]:
            self.check_hint.setText("Это пример: 3 товара, по одному фото на товар. Нажмите «Начать» — результат "
                                    f"появится рядом с примером, в папке {Path(self.demo_dir).parent}")
        fill_tree(self.check_tree, [
            ("⚠ Мало пикселей для крупных размеров (их не будет, остальные сделаю)",
             [(short(disp.get(p, p)), f"{px} — не будет: {what}") for p, px, what in est["small"]], True),
            ("ℹ Маленькие исходники — увеличу (так включено в настройках)",
             [(short(disp.get(p, p)), f"{px} → {what}") for p, px, what in est["upscaled"]], False),
            ("⚠ CMYK (типографская цветовая модель) — переведу в RGB",
             [(short(disp.get(p, p)), "") for p in est["cmyk"]], True),
            ("⚠ Дубликаты — обработаю один раз",
             [(short(p), f"копия файла {short(o)}") for p, o in col.duplicates], True),
            ("✖ Пропущу", [(short(p), why) for p, why in col.skipped + col.broken], True),
            *sku_groups,
        ])
        self.start_btn.setEnabled(n > 0)

    def _ask_previous(self):
        """Эти же фото с теми же настройками уже обрабатывались → предложить продолжить в ту папку."""
        prev = find_previous(self.drop.paths, self.prof)
        if not prev:
            return None
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Question)
        if prev.get("finished") and prev.get("done", 0) >= prev.get("total", 0):
            box.setWindowTitle("Эти фото уже обрабатывались")
            box.setText(f"Эти фото с такими же настройками уже обработаны {prev['time']}.\n\n"
                        f"Папка: {prev['out_dir']}\n\n"
                        "Дополнить тот результат? Готовые фото не переделываются — "
                        "будут сделаны только новые и изменённые.")
            yes = box.addButton("Дополнить ту папку", QMessageBox.AcceptRole)
        else:
            box.setWindowTitle("Продолжить прошлую обработку?")
            box.setText(f"Обработка этих фото была прервана {prev['time']}: "
                        f"готово {prev.get('done', 0)} из {prev.get('total', 0)}.\n\n"
                        f"Папка: {prev['out_dir']}\n\n"
                        "Продолжить? Готовые фото не переделываются.")
            yes = box.addButton("Продолжить", QMessageBox.AcceptRole)
        box.addButton("Начать заново в новой папке", QMessageBox.RejectRole)
        box.setDefaultButton(yes)
        box.exec()
        return Path(prev["out_dir"]) if box.clickedButton() is yes else None

    def _start_run(self, tasks=None):
        if tasks is None:
            prev_dir = self._ask_previous()
            if prev_dir:
                self.out_dir = prev_dir
            elif self.out_pick.isChecked() and self.out_custom:
                stamp = time.strftime("%d-%m_%H%M")
                base = Path(self.out_custom) / f"PhotoPack_{stamp}"
                out, k = base, 2
                while out.exists():
                    out = Path(f"{base}_{k}")
                    k += 1
                self.out_dir = out
            else:
                self.out_dir = default_out_dir(self.drop.paths)
            self.out_dir.mkdir(parents=True, exist_ok=True)
            self.tasks = build_tasks(self.col, self.prof, self.out_dir, self.sku)
            self.results = []
            tasks = self.tasks
        self.pbar.setRange(0, len(tasks))
        self.pbar.setValue(0)
        self.p_count.setText(f"0 из {len(tasks)}")
        self.p_file.setText(f"Работает {plural(default_workers(), ('процесс', 'процесса', 'процессов'))}…")
        self.stop_btn.setEnabled(True)
        self.stop_btn.setText("Стоп")
        self.stack.setCurrentIndex(2)
        self.worker = RunWorker(tasks, Cache(self.out_dir))
        self.worker.progress.connect(self._on_progress)
        self.worker.finished_run.connect(self._run_done)
        self.worker.start()

    def _on_progress(self, done, total, name, elapsed):
        self.pbar.setValue(done)
        eta = elapsed / done * (total - done) if done else 0
        tail = f" · осталось ~{fmt_time(eta)}" if done < total else ""
        self.p_count.setText(f"{done} из {total}{tail}")
        self.p_file.setText(name)

    def _stop(self):
        if self.worker:
            self.worker.stop()
        self.stop_btn.setEnabled(False)
        self.stop_btn.setText("Останавливаю…")
        self.p_file.setText("Дорабатываю уже начатые фото…")

    def _run_done(self, results, elapsed):
        stopped = bool(self.worker and self.worker._stop)
        self.worker = None
        by_id = {r["id"]: r for r in self.results}
        for r in results:
            by_id[r["id"]] = r
        self.results = [by_id[k] for k in sorted(by_id)]
        n_ok = sum(1 for r in self.results if r["ok"])
        remember_run(self.drop.paths, self.prof, self.out_dir, len(self.tasks), n_ok,
                     finished=len(self.results) == len(self.tasks))
        try:
            applog.log_run(self.prof, self.drop.paths, self.out_dir, self.results, self.tasks, self.col,
                           elapsed, stopped)
        except Exception:
            pass
        self.out_files = {}
        try:
            self.out_files = write_all(self.results, self.tasks, self.col, self.prof, self.out_dir, elapsed,
                                       make_archive=self.zip_cb.isChecked() and not stopped)
        except Exception as e:
            QMessageBox.warning(self, "Отчёт не записан", str(e))
        self._show_done(elapsed, stopped)

    def _show_done(self, elapsed, stopped):
        res = self.results
        ok = [r for r in res if r["ok"]]
        errs = [r for r in res if r["error"]]
        not_done = len(self.tasks) - len(res)
        out_bytes = sum(o["bytes"] for r in res for o in r["outputs"])
        out_files = sum(len(r["outputs"]) for r in res)
        src_bytes = sum(r["src_bytes"] for r in ok)
        skipped = len(self.col.skipped) + len(self.col.broken)

        self.d_title.setText(("■ Остановлено" if stopped else "✔ Готово") + f" за {fmt_time(elapsed)}")
        stats = f"Исходники {human(src_bytes)} → результаты {human(out_bytes)}"
        if src_bytes and out_bytes < src_bytes:
            stats += f"  (−{round(100 - out_bytes * 100 / src_bytes)} %)"
        self.d_stats.setText(stats)
        more = (f"Обработано {plural(len(ok), ('фото', 'фото', 'фото'))} · "
                f"создано {plural(out_files, ('файл', 'файла', 'файлов'))} · "
                f"пропущено {skipped} · ошибок {len(errs)}")
        if not_done:
            more += f" · не начато {not_done}"
        cached = sum(1 for r in res if r.get("cached"))
        if cached:
            more += f"\nУже были готовы раньше (не переделывались): {plural(cached, ('фото', 'фото', 'фото'))}"
        retried = sum(1 for r in ok if r.get("retried"))
        if retried:
            more += f"\nПолучились со второй попытки: {plural(retried, ('фото', 'фото', 'фото'))}"
        if not_done:
            more += "\nМожно закрыть программу: при следующем запуске с этими фото она предложит продолжить."
        self.d_more.setText(more + f"\nПапка: {self.out_dir}")
        self.code_btn.setVisible(bool(self.out_files.get("code")))
        self.zip_btn.setVisible(bool(self.out_files.get("zip")))
        self.retry_btn.setVisible(bool(errs) or bool(not_done))
        self.report_btn.setVisible(bool(errs))
        self.retry_btn.setText("🔁  Доделать оставшиеся" if not_done and not errs else "🔁  Повторить ошибочные")

        fill_tree(self.d_tree, [
            ("✖ Ошибки", [(short(r["display"]), r["error"]) for r in errs], True),
            ("⚠ Замечания", [(short(r["display"]), w) for r in ok for w in r["warnings"]
                             if not w.startswith(UPSCALED_MARK)], True),
            ("ℹ Увеличены маленькие исходники", [(short(r["display"]), w[2:]) for r in ok for w in r["warnings"]
                                                 if w.startswith(UPSCALED_MARK)], False),
            ("Пропущено", [(short(p), why) for p, why in self.col.skipped + self.col.broken], False),
        ])
        self.stack.setCurrentIndex(3)

    def _retry(self):
        done_ok = {r["id"] for r in self.results if r["ok"]}
        tasks = [t for t in self.tasks if t["id"] not in done_ok]
        if tasks:
            self._start_run(tasks)

    def _new_batch(self):
        self._cleanup_col()
        self.col = None
        self.drop.clear()
        self.stack.setCurrentIndex(0)

    def closeEvent(self, e):
        if isinstance(self.worker, RunWorker) and self.worker.isRunning():
            if QMessageBox.question(self, "Идёт обработка",
                                    "Остановить обработку и закрыть программу?") != QMessageBox.Yes:
                e.ignore()
                return
            self.worker.stop()
            self.worker.wait()
        elif isinstance(self.worker, CheckWorker) and self.worker.isRunning():
            self.worker.wait()
        if self.hot is not None and self.hot.worker and self.hot.worker.isRunning():
            if QMessageBox.question(self, "Горячая папка работает",
                                    "Идёт слежение за горячей папкой. Остановить его и закрыть программу?"
                                    ) != QMessageBox.Yes:
                e.ignore()
                return
            self.hot.stop_and_wait()
        self._persist()
        self._cleanup_col()
        e.accept()


def app_icon() -> QIcon:
    from ..presets import _resource_dir
    return QIcon(str(_resource_dir() / "icon.ico"))


def _since_process_start() -> float | None:
    """Секунды от запуска процесса (вместе с распаковкой и импортом) — честное «окно открылось за»."""
    try:
        import ctypes
        from ctypes import wintypes
        ft = [wintypes.FILETIME() for _ in range(4)]
        k32 = ctypes.windll.kernel32
        k32.GetCurrentProcess.restype = wintypes.HANDLE  # 64-битный псевдо-дескриптор, иначе обрежется
        if not k32.GetProcessTimes(wintypes.HANDLE(k32.GetCurrentProcess()), *[ctypes.byref(f) for f in ft]):
            return None
        created = (ft[0].dwHighDateTime << 32 | ft[0].dwLowDateTime) / 1e7 - 11644473600
        return round(time.time() - created, 2)
    except Exception:
        return None


def _selftest(app, w, out: Path) -> int:
    """Проверка установки: пример из 3 фото проходит через окно целиком (проверка → обработка → отчёты).
    Итог — out/selftest.json. Настройки пользователя не меняются."""
    import shutil
    from ..presets import _resource_dir
    t_start = time.perf_counter()
    out.mkdir(parents=True, exist_ok=True)
    src = out / "Пример"
    shutil.copytree(_resource_dir() / "demo", src, dirs_exist_ok=True)
    w._persist = lambda: None  # не трогаем settings.json
    w.tips_seen = True
    w.drop.add([str(src)])
    w.scen_group.button(0).setChecked(True)
    w.out_custom = str(out)
    w.out_pick.setChecked(True)
    w._ask_previous = lambda: None
    from .. import cache as _cache
    _cache.HISTORY_PATH = out / "history.json"  # историю пользователя не трогаем
    report = {"version": __version__, "frozen": bool(getattr(sys, "frozen", False))}

    def finish(ok, msg=""):
        report.update(ok=ok, message=msg, seconds=round(time.perf_counter() - t_start, 2))
        (out / "selftest.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        applog.log.info("Самопроверка: %s", report)
        app.exit(0 if ok else 1)

    state = {"step": "check"}

    def tick():
        try:
            if state["step"] == "check":
                w._start_check()
                state["step"] = "wait_check"
            elif state["step"] == "wait_check" and w.col is not None and not w.check_busy.isVisible():
                report["found"] = len(w.col.sources)
                w.start_btn.click()
                state["step"] = "wait_run"
            elif state["step"] == "wait_run" and w.stack.currentIndex() == 3:
                res = w.results
                report.update(photos_ok=sum(r["ok"] for r in res), errors=[r["error"] for r in res if r["error"]],
                              files=sum(len(r["outputs"]) for r in res), out_dir=str(w.out_dir),
                              reports=sorted(k for k, v in (w.out_files or {}).items() if v))
                finish(report["photos_ok"] == 3 and not report["errors"])
                return
            if time.perf_counter() - t_start > 300:
                finish(False, "таймаут")
                return
        except Exception as e:
            finish(False, f"{type(e).__name__}: {e}")
            return
        QTimer.singleShot(200, tick)

    w.show()
    app.processEvents()
    report["window_shown_s"] = _since_process_start()
    QTimer.singleShot(200, tick)
    return app.exec()


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if os.name == "nt":
        try:  # своя иконка на панели задач и при запуске из исходников
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("PhotoPack")
        except Exception:
            pass
    applog.setup("gui")
    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setStyle("Fusion")
    app.setStyleSheet(STYLE)
    app.setWindowIcon(app_icon())

    if "--uninstall" in argv:  # из «Приложений» Windows
        if QMessageBox.question(None, "Удалить PhotoPack?",
                                "Удалить PhotoPack, его ярлыки и пункт «Отправить → PhotoPack»?\n"
                                "Профили и настройки останутся.") == QMessageBox.Yes:
            inst.uninstall()
            applog.log.info("Удалено через «Приложения»")
            QMessageBox.information(None, "Удалено", "PhotoPack удалён.")
        return 0

    w = MainWindow()
    if "--selftest" in argv:
        i = argv.index("--selftest")
        return _selftest(app, w, Path(argv[i + 1]) if i + 1 < len(argv) else Path(os.environ.get("TEMP", ".")))
    applog.install_excepthook(lambda m: QMessageBox.warning(
        w, "Что-то пошло не так",
        f"{m}\n\nПодробности записаны в лог. Если повторяется — меню «?» → «Сохранить отчёт для разработчика»."))
    # «Отправить → PhotoPack» и перетаскивание на ярлык: пути приходят аргументами
    paths = [a for a in argv if not a.startswith("--") and os.path.exists(a)]
    if paths:
        w.drop.add(paths)
        w.tips_seen = True  # человек уже знает, что делает: не перекрываем окно подсказками
    w.show()
    return app.exec()
