"""Безопасная распаковка ZIP / 7z / RAR во временную папку.

ZIP — стандартной библиотекой (с исправлением кириллицы в именах из Windows).
7z / RAR — через 7-Zip, если он установлен, иначе через встроенный в Windows 10+ tar.exe (libarchive).
Защита: пути за пределы папки (zip-slip), лимит распакованного объёма, архивы с паролем, таймаут.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path

ARCHIVE_EXT = {".zip", ".7z", ".rar"}
MAX_TOTAL = 8 * 1024 ** 3        # 8 ГБ распакованного на один архив
MAX_FILES = 50_000
MAX_RATIO = 200                  # подозрительно сильное сжатие для крупного файла
TIMEOUT = 1800
_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


class ArchiveError(Exception):
    pass


def _tool_7z() -> str | None:
    for c in (shutil.which("7z"), shutil.which("7za"),
              r"C:\Program Files\7-Zip\7z.exe", r"C:\Program Files (x86)\7-Zip\7z.exe"):
        if c and Path(c).exists():
            return c
    return None


def _tool_tar() -> str | None:
    sys_tar = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "tar.exe"
    return str(sys_tar) if sys_tar.exists() else shutil.which("tar")


def _safe_target(dest: Path, name: str) -> Path | None:
    parts = [p for p in name.replace("\\", "/").split("/") if p not in ("", ".")]
    if not parts or any(p == ".." or ":" in p for p in parts):
        return None
    target = dest.joinpath(*parts)
    try:
        target.resolve().relative_to(dest.resolve())
    except ValueError:
        return None
    return target


def _junk(name: str) -> bool:
    n = name.replace("\\", "/")
    base = n.rsplit("/", 1)[-1]
    return n.startswith("__MACOSX/") or "/__MACOSX/" in n or base.startswith("._") or base in ("Thumbs.db", ".DS_Store", "desktop.ini")


def _extract_zip(path: Path, dest: Path) -> None:
    try:
        z = zipfile.ZipFile(path)
    except zipfile.BadZipFile:
        raise ArchiveError("архив повреждён") from None
    with z:
        infos = [i for i in z.infolist() if not i.is_dir()]
        if len(infos) > MAX_FILES:
            raise ArchiveError(f"в архиве больше {MAX_FILES} файлов")
        total = 0
        for i in infos:
            if i.flag_bits & 0x1:
                raise ArchiveError("архив защищён паролем — распакуйте вручную")
            total += i.file_size
            if total > MAX_TOTAL:
                raise ArchiveError(f"после распаковки больше {MAX_TOTAL // 1024 ** 3} ГБ")
            if i.file_size > 100 * 1024 ** 2 and i.compress_size and i.file_size / i.compress_size > MAX_RATIO:
                raise ArchiveError("подозрительный архив (zip-бомба)")
        for i in infos:
            name = i.filename
            if not i.flag_bits & 0x800:  # имя не в UTF-8: архиватор Windows пишет в cp866
                try:
                    name = name.encode("cp437").decode("cp866")
                except (UnicodeEncodeError, UnicodeDecodeError):
                    pass
            if _junk(name):
                continue
            target = _safe_target(dest, name)
            if target is None:
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with z.open(i) as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst, 1 << 20)


def _run(cmd: list[str]) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, timeout=TIMEOUT,
                              creationflags=_NO_WINDOW)
    except subprocess.TimeoutExpired:
        raise ArchiveError("распаковка заняла слишком много времени") from None


def _out(cp) -> str:
    return (cp.stdout or b"").decode("utf-8", "replace") + (cp.stderr or b"").decode("utf-8", "replace")


def _extract_external(path: Path, dest: Path) -> None:
    seven = _tool_7z()
    if seven:
        lst = _run([seven, "l", "-slt", "-p", "-sccUTF-8", str(path)])
        text = _out(lst)
        if "Wrong password" in text or "Encrypted = +" in text or "Can not open encrypted" in text:
            raise ArchiveError("архив защищён паролем — распакуйте вручную")
        if lst.returncode != 0:
            raise ArchiveError("архив повреждён или формат не поддерживается")
        sizes = [int(m) for m in re.findall(r"^Size = (\d+)", text, re.M)]
        _check_listing(sum(sizes), len(sizes))
        cp = _run([seven, "x", "-y", "-p", "-bso0", "-bsp0", "-sccUTF-8", f"-o{dest}", str(path)])
        if cp.returncode not in (0, 1):  # 1 = предупреждения
            msg = _out(cp)
            if "password" in msg.lower():
                raise ArchiveError("архив защищён паролем — распакуйте вручную")
            raise ArchiveError("не удалось распаковать архив")
        return

    if path.suffix.lower() == ".7z":
        try:
            import py7zr  # noqa: F401
        except ImportError:
            py7zr = None
        if py7zr is not None:
            _extract_py7zr(path, dest)
            return

    tar = _tool_tar()  # встроенный в Windows 10+; RAR читает сам, 7z — нет (нет LZMA)
    if not tar:
        raise ArchiveError("нет программы для распаковки 7z/RAR — установите 7-Zip")
    lst = _run([tar, "-tvf", str(path)])
    if lst.returncode != 0:
        msg = _out(lst).lower()
        if "encrypt" in msg or "passphrase" in msg:
            raise ArchiveError("архив защищён паролем — распакуйте вручную")
        raise ArchiveError("архив повреждён или формат не поддерживается — установите 7-Zip")
    total, count = 0, 0
    for line in _out(lst).splitlines():
        parts = line.split()
        if len(parts) > 5 and parts[4].isdigit():
            total += int(parts[4])
            count += 1
    _check_listing(total, count)
    cp = _run([tar, "-xf", str(path), "-C", str(dest)])
    if cp.returncode != 0:
        msg = _out(cp).lower()
        if "encrypt" in msg or "passphrase" in msg:
            raise ArchiveError("архив защищён паролем — распакуйте вручную")
        raise ArchiveError("не удалось распаковать архив — установите 7-Zip")


def _extract_py7zr(path: Path, dest: Path) -> None:
    import py7zr
    try:
        with py7zr.SevenZipFile(path, mode="r") as z:
            if z.needs_password():
                raise ArchiveError("архив защищён паролем — распакуйте вручную")
            infos = [i for i in z.list() if not i.is_directory]
            _check_listing(sum(i.uncompressed or 0 for i in infos), len(infos))
            safe = [i.filename for i in infos
                    if _safe_target(dest, i.filename) is not None and not _junk(i.filename)]
            if safe:
                z.extract(path=dest, targets=safe)
    except ArchiveError:
        raise
    except Exception as e:
        if "password" in str(e).lower():
            raise ArchiveError("архив защищён паролем — распакуйте вручную") from None
        raise ArchiveError("архив повреждён или формат не поддерживается") from None


def _check_listing(total: int, count: int) -> None:
    if count > MAX_FILES:
        raise ArchiveError(f"в архиве больше {MAX_FILES} файлов")
    if total > MAX_TOTAL:
        raise ArchiveError(f"после распаковки больше {MAX_TOTAL // 1024 ** 3} ГБ")


def _sanitize(dest: Path) -> None:
    """Убираем ссылки и мусор, проверяем итоговый объём."""
    total = 0
    for dirpath, dirnames, filenames in os.walk(dest):
        for d in list(dirnames):
            p = Path(dirpath) / d
            if p.is_symlink() or d == "__MACOSX":
                dirnames.remove(d)
                if p.is_symlink():
                    p.unlink()
                else:
                    shutil.rmtree(p, ignore_errors=True)
        for f in filenames:
            p = Path(dirpath) / f
            if p.is_symlink() or _junk(f):
                p.unlink()
                continue
            total += p.stat().st_size
    if total > MAX_TOTAL:
        raise ArchiveError(f"после распаковки больше {MAX_TOTAL // 1024 ** 3} ГБ")


def extract(path: Path) -> tuple[Path, Path]:
    """-> (временная папка для удаления, корень с фото).

    Если внутри архива одна папка верхнего уровня — корнем считается она.
    """
    tmp = Path(tempfile.mkdtemp(prefix="photopack_"))
    try:
        if path.suffix.lower() == ".zip":
            _extract_zip(path, tmp)
        else:
            _extract_external(path, tmp)
        _sanitize(tmp)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    root = tmp
    entries = [e for e in root.iterdir()]
    if len(entries) == 1 and entries[0].is_dir():
        root = entries[0]
    return tmp, root
