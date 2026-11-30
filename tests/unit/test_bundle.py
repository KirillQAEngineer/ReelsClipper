"""ReelsClipper.app (contracts/cli.md › app install, research R8)."""

from __future__ import annotations

import os
import plistlib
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
