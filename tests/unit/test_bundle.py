"""ReelsClipper.app (contracts/cli.md › app install, research R8)."""

from __future__ import annotations

import os
import plistlib
import subprocess
import sys
from pathlib import Path

import pytest

from reelsclipper.gui import bundle


def _project(tmp_path: Path) -> Path:
    proj = tmp_path / "My Projects" / "ReelsClipper"
    (proj / ".venv" / "bin").mkdir(parents=True)
    (proj / ".venv" / "bin" / "python").write_text("", encoding="utf-8")
    (proj / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
    return proj


def test_install_creates_bundle(tmp_path: Path) -> None:
    proj = _project(tmp_path)
    app = bundle.install(proj, dest=tmp_path / "Apps")
    assert app == tmp_path / "Apps" / "ReelsClipper.app"
    info = plistlib.loads((app / "Contents" / "Info.plist").read_bytes())
    assert info["CFBundleName"] == "ReelsClipper"
    assert info["CFBundleIdentifier"] == "dev.reelsclipper.app"
    assert info["CFBundleExecutable"] == "ReelsClipper"
    assert (app / "Contents" / "Resources" / "ReelsClipper.icns").stat().st_size > 1000
    exe = app / "Contents" / "MacOS" / "ReelsClipper"
    assert os.access(exe, os.X_OK)
    script = exe.read_text("utf-8")
    assert "/opt/homebrew/bin" in script
    assert f"cd '{proj}'" in script
    assert f"exec '{proj / '.venv' / 'bin' / 'python'}' -m reelsclipper gui" in script


def test_reinstall_overwrites_and_uninstall_removes_only_bundle(tmp_path: Path) -> None:
    proj = _project(tmp_path)
    dest = tmp_path / "Apps"
    (dest / "Other.app").mkdir(parents=True)
    bundle.install(proj, dest=dest)
    bundle.install(proj, dest=dest)
    assert bundle.uninstall(dest=dest) == dest / "ReelsClipper.app"
    assert (dest / "Other.app").exists()
    assert bundle.uninstall(dest=dest) is None


def test_install_needs_project_with_venv(tmp_path: Path) -> None:
    with pytest.raises(bundle.BundleError):
        bundle.install(tmp_path, dest=tmp_path / "Apps")
    (tmp_path / "pyproject.toml").write_text("", encoding="utf-8")
    with pytest.raises(bundle.BundleError, match="uv sync"):
        bundle.install(tmp_path, dest=tmp_path / "Apps")


def test_warm_up_imports_window_modules_and_never_raises(tmp_path: Path) -> None:
    calls: list[list[str]] = []

    def run(argv: list[str], **kw: object) -> None:
        calls.append(argv)

    bundle.warm_up(tmp_path, run=run)
    assert calls[0][0] == str(tmp_path.resolve() / ".venv" / "bin" / "python")
    assert "reelsclipper.gui.app" in calls[0][2]

    def boom(argv: list[str], **kw: object) -> None:
        raise OSError("нет python")

    bundle.warm_up(tmp_path, run=boom)


# --- Windows: ярлык в меню «Пуск» (A6) ----------------------------------------------------


def _win_project(tmp_path: Path) -> Path:
    proj = tmp_path / "Мои проекты" / "Reels Clipper"
    (proj / ".venv" / "Scripts").mkdir(parents=True)
    (proj / ".venv" / "Scripts" / "pythonw.exe").write_text("", encoding="utf-8")
    (proj / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
    return proj


def test_venv_python_by_platform(tmp_path: Path) -> None:
    assert bundle.venv_python(tmp_path, windows=False) == tmp_path / ".venv" / "bin" / "python"
    win = bundle.venv_python(tmp_path, windows=True)
    assert win == tmp_path / ".venv" / "Scripts" / "python.exe"
    gui = bundle.venv_python(tmp_path, windows=True, gui=True)
    assert gui.name == "pythonw.exe"


def test_shortcut_script_points_to_pythonw_and_escapes_quotes(tmp_path: Path) -> None:
    proj = tmp_path / "O'Brien"
    script = bundle.shortcut_script(proj, tmp_path / "ReelsClipper.lnk")
    assert "pythonw.exe" in script
    assert "-m reelsclipper gui" in script
    assert "O''Brien" in script
    assert "icon.ico" in script


def test_install_windows_runs_powershell_and_checks_result(tmp_path: Path) -> None:
    proj = _win_project(tmp_path)
    calls: list[list[str]] = []

    def run(args: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, "", "")

    dest = tmp_path / "Programs"
    lnk = bundle.install_windows(proj, dest=dest, run=run)
    assert lnk == dest / "ReelsClipper.lnk"
    assert dest.is_dir()
    assert calls[0][0] == "powershell"
    assert "WScript.Shell" in calls[0][-1]
    assert "Reels Clipper" in calls[0][-1]


def test_install_windows_reports_powershell_failure(tmp_path: Path) -> None:
    proj = _win_project(tmp_path)

    def run(args: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(args, 1, "", "нет доступа")

    with pytest.raises(bundle.BundleError, match="нет доступа"):
        bundle.install_windows(proj, dest=tmp_path / "P", run=run)

    def missing(args: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        raise FileNotFoundError("powershell")

    with pytest.raises(bundle.BundleError, match="PowerShell"):
        bundle.install_windows(proj, dest=tmp_path / "P", run=missing)


def test_install_windows_needs_project_with_venv(tmp_path: Path) -> None:
    with pytest.raises(bundle.BundleError):
        bundle.install_windows(tmp_path, dest=tmp_path / "P")
    (tmp_path / "pyproject.toml").write_text("", encoding="utf-8")
    with pytest.raises(bundle.BundleError, match="uv sync"):
        bundle.install_windows(tmp_path, dest=tmp_path / "P")


def test_uninstall_windows_removes_only_shortcut(tmp_path: Path) -> None:
    dest = tmp_path / "Programs"
    dest.mkdir()
    (dest / "ReelsClipper.lnk").write_text("x", encoding="utf-8")
    (dest / "Other.lnk").write_text("x", encoding="utf-8")
    assert bundle.uninstall_windows(dest) == dest / "ReelsClipper.lnk"
    assert (dest / "Other.lnk").exists()
    assert bundle.uninstall_windows(dest) is None


def test_attach_log_redirects_only_without_console(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert bundle.attach_log(tmp_path / "logs") is None  # обычный запуск: ничего не трогаем
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    path = bundle.attach_log(tmp_path / "logs")
    assert path == tmp_path / "logs" / "app.log"
    print("привет")
    sys.stdout.flush()  # type: ignore[union-attr]
    assert "привет" in path.read_text("utf-8")


def test_windows_dirs_follow_environment(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    assert bundle.windows_dest() == (
        tmp_path / "Roaming" / "Microsoft" / "Windows" / "Start Menu" / "Programs"
    )
    assert bundle.windows_log_dir() == tmp_path / "Local" / "ReelsClipper" / "Logs"


def test_install_script_is_idempotent_and_safe() -> None:
    script = (Path(__file__).parents[2] / "scripts" / "install.ps1").read_text("utf-8")
    assert "$ErrorActionPreference = 'Stop'" in script
    assert "winget install" in script
    assert "app install" in script and "scheduler install" in script
    assert "Test-Tool" in script  # уже установленное не ставится второй раз


@pytest.mark.skipif(sys.platform == "win32", reason="скрипт для macOS")
def test_mac_install_script_is_safe() -> None:
    path = Path(__file__).parents[2] / "scripts" / "install.sh"
    script = path.read_text("utf-8")
    assert os.access(path, os.X_OK)
    assert "set -euo pipefail" in script
    assert "brew install" in script and 'have "$1"' in script
    assert "app install" in script and "scheduler install" in script
    result = subprocess.run(["bash", "-n", str(path)], capture_output=True, check=False)
    assert result.returncode == 0, result.stderr
