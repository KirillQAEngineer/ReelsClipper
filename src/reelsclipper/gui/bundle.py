"""``ReelsClipper.app`` для macOS (research R8, contracts/cli.md › app install).

Бандл не содержит кода: скрипт внутри запускает ``.venv`` проекта, поэтому после
``git pull`` и ``uv sync`` приложение сразу работает на новой версии.
"""

from __future__ import annotations

import contextlib
import plistlib
import shlex
import shutil
import stat
import subprocess
from collections.abc import Callable
from pathlib import Path

from reelsclipper import __version__
from reelsclipper.assets import ICON_ICNS

APP_NAME = "ReelsClipper"
BUNDLE_ID = "dev.reelsclipper.app"
# Из Finder у приложения нет PATH терминала: без этого не найти ffmpeg и Ollama.
EXTRA_PATH = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"


class BundleError(RuntimeError):
    pass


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
    python = project_dir.resolve() / ".venv" / "bin" / "python"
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
