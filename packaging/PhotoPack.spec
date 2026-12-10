# -*- mode: python ; coding: utf-8 -*-
# Сборка: pyinstaller packaging/PhotoPack.spec --noconfirm   (из корня проекта; удобнее packaging/build.ps1)
# Результат: dist/PhotoPack/  — PhotoPack.exe (окно) + photopack-cli.exe (командная строка) + _internal/
import re
from pathlib import Path

from PyInstaller.utils.win32.versioninfo import (FixedFileInfo, StringFileInfo, StringStruct, StringTable,
                                                 VarFileInfo, VarStruct, VSVersionInfo)

ROOT = Path(SPECPATH).parent
PKG = ROOT / "photopack"
VERSION = re.search(r'"([\d.]+)"', (PKG / "__init__.py").read_text(encoding="utf-8")).group(1)
nums = tuple(int(x) for x in (VERSION.split(".") + ["0"] * 4)[:4])

DATAS = [
    (str(PKG / "presets.json"), "photopack"),
    (str(PKG / "icon.ico"), "photopack"),
    (str(PKG / "demo"), "photopack/demo"),
]
# Лишнее из Qt и Python — сборка меньше и запускается быстрее
EXCLUDES = [
    "tkinter", "unittest", "pydoc", "numpy", "matplotlib", "IPython", "pytest",
    "lxml", "PIL.ImageQt",  # openpyxl читает xlsx и без lxml; lxml — +6 МБ и пути длиннее 260 символов
    "PySide6.QtNetwork", "PySide6.QtQml", "PySide6.QtQuick", "PySide6.QtQuickWidgets", "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineWidgets", "PySide6.QtWebChannel", "PySide6.QtMultimedia", "PySide6.QtCharts",
    "PySide6.QtDataVisualization", "PySide6.QtPdf", "PySide6.QtSql", "PySide6.QtTest", "PySide6.Qt3DCore",
    "PySide6.QtBluetooth", "PySide6.QtPositioning", "PySide6.QtSensors", "PySide6.QtSerialPort",
    "PySide6.QtOpenGL", "PySide6.QtOpenGLWidgets", "PySide6.QtSvg", "PySide6.QtXml", "PySide6.QtDBus",
]
HIDDEN = ["PIL.AvifImagePlugin", "PIL.WebPImagePlugin"]


def version_info(desc, name):
    return VSVersionInfo(
        ffi=FixedFileInfo(filevers=nums, prodvers=nums),
        kids=[StringFileInfo([StringTable("041904B0", [
            StringStruct("CompanyName", "SEO Drift"),
            StringStruct("LegalCopyright", "Автор: Роман Михальчук (SEO Drift)"),
            StringStruct("FileDescription", desc),
            StringStruct("FileVersion", VERSION),
            StringStruct("InternalName", name),
            StringStruct("OriginalFilename", name + ".exe"),
            StringStruct("ProductName", "PhotoPack"),
            StringStruct("ProductVersion", VERSION)])]),
            VarFileInfo([VarStruct("Translation", [0x0419, 1200])])])


def analysis(script):
    return Analysis([str(script)], pathex=[str(ROOT)], datas=DATAS, hiddenimports=HIDDEN,
                    excludes=EXCLUDES, noarchive=False)


a_gui = analysis(ROOT / "PhotoPack.pyw")
a_cli = analysis(ROOT / "packaging" / "cli_entry.py")

exe_gui = EXE(PYZ(a_gui.pure), a_gui.scripts, [], exclude_binaries=True, name="PhotoPack",
              console=False, icon=str(PKG / "icon.ico"), version=version_info("PhotoPack — фото товаров для сайта", "PhotoPack"),
              upx=False)
exe_cli = EXE(PYZ(a_cli.pure), a_cli.scripts, [], exclude_binaries=True, name="photopack-cli",
              console=True, icon=str(PKG / "icon.ico"), version=version_info("PhotoPack — командная строка", "photopack-cli"),
              upx=False)


def drop_qt_junk(toc):
    """Переводы Qt и тяжёлые плагины, которые окну не нужны."""
    bad = ("translations", "qtwebengine", "opengl32sw", "qt6quick", "qt6qml", "qt6pdf", "qt6network",
           "virtualkeyboard", "imageformats\\qpdf", "imageformats/qpdf")
    return [e for e in toc if not any(b in e[0].lower() for b in bad)]


coll = COLLECT(exe_gui, exe_cli,
               drop_qt_junk(a_gui.binaries + a_cli.binaries), drop_qt_junk(a_gui.datas + a_cli.datas),
               strip=False, upx=False, name="PhotoPack")
