"""``ReelsClipper.app`` для macOS (research R8, contracts/cli.md › app install).

Бандл не содержит кода: скрипт внутри запускает ``.venv`` проекта, поэтому после
``git pull`` и ``uv sync`` приложение сразу работает на новой версии.
"""

from __future__ import annotations

import contextlib
import os
import plistlib
import shlex
import shutil
import stat
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

from reelsclipper import __version__
from reelsclipper.assets import ICON_ICNS, ICON_ICO

APP_NAME = "ReelsClipper"
BUNDLE_ID = "dev.reelsclipper.app"
# Из Finder у приложения нет PATH терминала: без этого не найти ffmpeg и Ollama.
EXTRA_PATH = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"


class BundleError(RuntimeError):
    pass


def venv_python(project_dir: Path, *, windows: bool | None = None, gui: bool = False) -> Path:
    """Интерпретатор из ``.venv`` проекта: ``bin/python`` или ``Scripts/pythonw.exe`` (Windows)."""
    if windows is None:
        windows = sys.platform == "win32"
    if windows:
        return project_dir / ".venv" / "Scripts" / ("pythonw.exe" if gui else "python.exe")
    return project_dir / ".venv" / "bin" / "python"


def default_dest() -> Path:
    return Path.home() / "Applications"


def app_path(dest: Path | None = None) -> Path:
    return (dest or default_dest()) / f"{APP_NAME}.app"


def info_plist() -> dict[str, object]:
    return {
        "CFBundleName": APP_NAME,
        "CFBundleDisplayName": APP_NAME,
        "CFBundleIdentifier": BUNDLE_ID,
        "CFBundleExecutable": APP_NAME,
        "CFBundleIconFile": APP_NAME,
        "CFBundlePackageType": "APPL",
        "CFBundleShortVersionString": __version__,
        "CFBundleVersion": __version__,
        "LSMinimumSystemVersion": "12.0",
        "NSHighResolutionCapable": True,
        "LSApplicationCategoryType": "public.app-category.video",
    }


def launcher(project_dir: Path) -> str:
    project = shlex.quote(str(project_dir))
    python = shlex.quote(str(project_dir / ".venv" / "bin" / "python"))
    return f"""#!/bin/bash
# ReelsClipper.app: запускает окно из проекта {project_dir}
export PATH="{EXTRA_PATH}:$PATH"
export PYTHONUNBUFFERED=1
cd {project} || exit 1
mkdir -p "$HOME/Library/Logs/ReelsClipper"
exec {python} -m reelsclipper gui >>"$HOME/Library/Logs/ReelsClipper/app.log" 2>&1
"""


def install(project_dir: Path, dest: Path | None = None) -> Path:
    """Создаёт или перезаписывает бандл. Проверяет, что у проекта есть ``.venv``."""
    project_dir = project_dir.resolve()
    if not (project_dir / "pyproject.toml").is_file():
        raise BundleError(
            f"Запусти из папки проекта ReelsClipper (нет pyproject.toml в {project_dir})"
        )
    if not (project_dir / ".venv" / "bin" / "python").exists():
        raise BundleError("Нет .venv в проекте: выполни uv sync")
    target = app_path(dest)
    if target.exists():
        shutil.rmtree(target)
    contents = target / "Contents"
    (contents / "MacOS").mkdir(parents=True)
    (contents / "Resources").mkdir()
    with (contents / "Info.plist").open("wb") as f:
        plistlib.dump(info_plist(), f)
    (contents / "PkgInfo").write_text("APPL????", encoding="ascii")
    exe = contents / "MacOS" / APP_NAME
    exe.write_text(launcher(project_dir), encoding="utf-8")
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    shutil.copyfile(ICON_ICNS, contents / "Resources" / f"{APP_NAME}.icns")
    return target


# Импорт всего, что грузит окно: Python один раз пишет .pyc, и первый запуск из Dock
# не тратит секунды на компиляцию (на Mac холодный старт был 5 с против 1,5–2,4 с).
WARM_UP = (
    "import contextlib, reelsclipper.gui.app, reelsclipper.gui.server, webview\n"
    "with contextlib.suppress(ImportError):\n"
    "    import AppKit, Foundation, objc\n"
)


def warm_up(project_dir: Path, run: Callable[..., object] = subprocess.run) -> None:
    """Прогревает байткод окна в ``.venv`` проекта; ошибка не мешает установке."""
    python = venv_python(project_dir.resolve())
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        run(
            [str(python), "-c", WARM_UP],
            cwd=project_dir,
            check=False,
            timeout=300,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )


def uninstall(dest: Path | None = None) -> Path | None:
    target = app_path(dest)
    if not target.exists():
        return None
    shutil.rmtree(target)
    return target


# --- Windows: ярлык в меню «Пуск» (фича 006 / A6) ---------------------------------------

SHORTCUT = f"{APP_NAME}.lnk"
LOG_NAME = "app.log"


def windows_dest() -> Path:
    """Папка «Программы» меню «Пуск» текущего пользователя (права администратора не нужны)."""
    appdata = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    return Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs"


def windows_log_dir() -> Path:
    local = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(local) / APP_NAME / "Logs"


def shortcut_path(dest: Path | None = None) -> Path:
    return (dest or windows_dest()) / SHORTCUT


def _ps(text: str) -> str:
    """Строка PowerShell в одинарных кавычках: внутри ``'`` удваивается."""
    return "'" + text.replace("'", "''") + "'"


def shortcut_script(project_dir: Path, lnk: Path) -> str:
    """Команда PowerShell, которая создаёт ярлык на ``pythonw -m reelsclipper gui``."""
    target = venv_python(project_dir, windows=True, gui=True)
    return (
        "$s = (New-Object -ComObject WScript.Shell).CreateShortcut("
        f"{_ps(str(lnk))}); "
        f"$s.TargetPath = {_ps(str(target))}; "
        "$s.Arguments = '-m reelsclipper gui'; "
        f"$s.WorkingDirectory = {_ps(str(project_dir))}; "
        f"$s.IconLocation = {_ps(str(ICON_ICO))}; "
        f"$s.Description = {_ps(APP_NAME)}; "
        "$s.Save()"
    )


def install_windows(
    project_dir: Path,
    dest: Path | None = None,
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> Path:
    """Создаёт ярлык в меню «Пуск». Как и ``.app``, не содержит кода: берёт ``.venv`` проекта."""
    project_dir = project_dir.resolve()
    if not (project_dir / "pyproject.toml").is_file():
        raise BundleError(
            f"Запусти из папки проекта ReelsClipper (нет pyproject.toml в {project_dir})"
        )
    if not venv_python(project_dir, windows=True, gui=True).exists():
        raise BundleError("Нет .venv в проекте: выполни uv sync")
    lnk = shortcut_path(dest)
    lnk.parent.mkdir(parents=True, exist_ok=True)
    try:
        result = run(
            [
                "powershell",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                shortcut_script(project_dir, lnk),
            ],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise BundleError(f"PowerShell не запустился: {exc}") from None
    if result.returncode != 0:
        raise BundleError(f"Ярлык не создан: {(result.stderr or '').strip()[:300]}")
    return lnk


def uninstall_windows(dest: Path | None = None) -> Path | None:
    lnk = shortcut_path(dest)
    if not lnk.exists():
        return None
    lnk.unlink()
    return lnk


def attach_log(log_dir: Path | None = None) -> Path | None:
    """У ``pythonw`` нет консоли (stdout/stderr = None): пишем их в файл, чтобы окно не падало.

    Ничего не делает, если потоки на месте (обычный запуск). Возвращает путь лога.
    """
    if sys.stdout is not None and sys.stderr is not None:
        return None
    directory = log_dir or windows_log_dir()
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / LOG_NAME
    handle = path.open("a", encoding="utf-8", buffering=1)
    if sys.stdout is None:
        sys.stdout = handle
    if sys.stderr is None:
        sys.stderr = handle
    return path
