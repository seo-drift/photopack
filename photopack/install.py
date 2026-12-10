"""Установка портативной сборки «для текущего пользователя» — без прав администратора.

Что делает:
  - копирует папку программы в %LOCALAPPDATA%\\Programs\\PhotoPack;
  - ярлыки: меню «Пуск», рабочий стол (по желанию), «Отправить → PhotoPack» в меню Проводника;
  - запись в «Приложения» Windows (HKCU\\…\\Uninstall\\PhotoPack) с кнопкой «Удалить».
Удаление снимает всё это и стирает папку программы (настройки в %APPDATA%\\PhotoPack остаются).

Для тестов: переменная PHOTOPACK_TEST_ROOT перенаправляет все папки внутрь неё,
а запись в реестре — в HKCU\\Software\\PhotoPackTest.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from . import __publisher__, __version__

APP_NAME = "PhotoPack"
EXE_NAME = "PhotoPack.exe"
_TEST = os.environ.get("PHOTOPACK_TEST_ROOT")
UNINSTALL_KEY = (r"Software\PhotoPackTest\Uninstall\PhotoPack" if _TEST
                 else r"Software\Microsoft\Windows\CurrentVersion\Uninstall\PhotoPack")
_NO_WINDOW = 0x08000000


def _known(csidl: int, fallback: str) -> Path:
    if _TEST:
        return Path(_TEST) / fallback
    import ctypes
    buf = ctypes.create_unicode_buffer(260)
    if ctypes.windll.shell32.SHGetFolderPathW(None, csidl, None, 0, buf) == 0:
        return Path(buf.value)
    return Path.home() / fallback


def paths() -> dict[str, Path]:
    local = _known(0x1C, "LocalAppData")       # CSIDL_LOCAL_APPDATA
    return {
        "dir": local / "Programs" / APP_NAME,
        "start": _known(0x02, "StartMenu") / f"{APP_NAME}.lnk",            # CSIDL_PROGRAMS
        "desktop": _known(0x10, "Desktop") / f"{APP_NAME}.lnk",            # CSIDL_DESKTOPDIRECTORY
        "sendto": _known(0x09, "SendTo") / f"{APP_NAME}.lnk",              # CSIDL_SENDTO
    }


def app_dir() -> Path | None:
    """Папка собранной программы (только для .exe)."""
    return Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else None


def is_installed() -> bool:
    return (paths()["dir"] / EXE_NAME).exists()


def running_installed() -> bool:
    d = app_dir()
    return bool(d) and os.path.normcase(str(d)) == os.path.normcase(str(paths()["dir"].resolve()))


def _shortcut(lnk: Path, target: Path, desc: str) -> None:
    """Ярлык через WScript.Shell; пути передаются переменными окружения — кириллица и пробелы не страшны."""
    lnk.parent.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, PP_LNK=str(lnk), PP_TARGET=str(target), PP_DIR=str(target.parent), PP_DESC=desc)
    ps = ("$s=(New-Object -ComObject WScript.Shell).CreateShortcut($env:PP_LNK);"
          "$s.TargetPath=$env:PP_TARGET;$s.WorkingDirectory=$env:PP_DIR;"
          "$s.IconLocation=$env:PP_TARGET+',0';$s.Description=$env:PP_DESC;$s.Save()")
    subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps], env=env,
                   check=True, capture_output=True, creationflags=_NO_WINDOW, timeout=60)


def _dir_size_kb(d: Path) -> int:
    return sum(f.stat().st_size for f in d.rglob("*") if f.is_file()) // 1024


def _register(target_dir: Path) -> None:
    import winreg
    exe = target_dir / EXE_NAME
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY) as k:
        for name, val in (("DisplayName", APP_NAME), ("DisplayVersion", __version__),
                          ("Publisher", __publisher__), ("URLInfoAbout", "https://seo-drift.ru/"), ("DisplayIcon", f"{exe},0"),
                          ("InstallLocation", str(target_dir)),
                          ("UninstallString", f'"{exe}" --uninstall')):
            winreg.SetValueEx(k, name, 0, winreg.REG_SZ, val)
        winreg.SetValueEx(k, "EstimatedSize", 0, winreg.REG_DWORD, _dir_size_kb(target_dir))
        winreg.SetValueEx(k, "NoModify", 0, winreg.REG_DWORD, 1)
        winreg.SetValueEx(k, "NoRepair", 0, winreg.REG_DWORD, 1)


def install(source_dir: Path | None = None, desktop: bool = True, progress=None) -> Path:
    """Скопировать программу и создать ярлыки. Возвращает путь к установленному exe."""
    src = Path(source_dir or app_dir() or "")
    if not (src / EXE_NAME).exists():
        raise RuntimeError("Установка доступна только из собранной программы (PhotoPack.exe)")
    p = paths()
    dst = p["dir"]
    if os.path.normcase(str(src.resolve())) != os.path.normcase(str(dst.resolve())):
        if dst.exists():
            shutil.rmtree(dst)  # прошлая версия; настройки лежат отдельно, в %APPDATA%
        dst.parent.mkdir(parents=True, exist_ok=True)
        if progress:
            progress("Копирую файлы программы…")
        shutil.copytree(src, dst)
    exe = dst / EXE_NAME
    if progress:
        progress("Создаю ярлыки…")
    _shortcut(p["start"], exe, "Фото товаров для сайта: размеры, форматы, вес")
    _shortcut(p["sendto"], exe, "Обработать фото в PhotoPack")
    if desktop:
        _shortcut(p["desktop"], exe, "Фото товаров для сайта: размеры, форматы, вес")
    _register(dst)
    return exe


def uninstall(remove_files: bool = True) -> None:
    """Убрать ярлыки и запись в «Приложениях»; папку программы удалить после выхода (сами себя не стираем)."""
    import winreg
    p = paths()
    inno = p["dir"] / "unins000.exe"
    if inno.exists():  # ставили установщиком Inno Setup — пусть он сам себя и удаляет
        subprocess.Popen([str(inno)], cwd=tempfile.gettempdir())
        return
    for k in ("start", "desktop", "sendto"):
        p[k].unlink(missing_ok=True)
    try:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY)
    except OSError:
        pass
    if remove_files and p["dir"].exists():
        if running_installed():
            # .exe занят, пока программа работает: удаляем папку отдельным процессом через пару секунд
            # командная строка уходит в CreateProcessW как Unicode — кириллица в имени пользователя не мешает
            subprocess.Popen(f'cmd /c ping -n 4 127.0.0.1 >nul & rmdir /s /q "{p["dir"]}"',
                             cwd=tempfile.gettempdir(), creationflags=_NO_WINDOW | 0x00000008,  # DETACHED
                             close_fds=True)
        else:
            shutil.rmtree(p["dir"], ignore_errors=True)
