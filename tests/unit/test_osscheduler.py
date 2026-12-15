"""Конфигурация автозапуска для launchd, systemd и Планировщика заданий (research.md R8)."""

from __future__ import annotations

import plistlib
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

import pytest
from typer.testing import CliRunner

from reelsclipper import cli, osscheduler

CMD = ["/Users/kirill/.local/bin/reelsclipper", "publish", "--due"]


def _plan(kind: str, tmp_path: Path) -> osscheduler.Plan:
    return osscheduler.render(
        kind,
        cmd=CMD,
        workdir=tmp_path / "proj",
        data_dir=tmp_path / "data",
        home=tmp_path / "home",
        uid=501,
    )


def test_platform_kind() -> None:
    assert osscheduler.platform_kind("darwin") == "launchd"
    assert osscheduler.platform_kind("linux") == "systemd"
    assert osscheduler.platform_kind("win32") == "schtasks"


def test_command_is_absolute() -> None:
    cmd = osscheduler.command()
    assert Path(cmd[0]).is_absolute() and cmd[-2:] == ["publish", "--due"]


def test_launchd_plist(tmp_path: Path) -> None:
    plan = _plan("launchd", tmp_path)
    ((path, body),) = plan.files.items()
    assert path == tmp_path / "home/Library/LaunchAgents/com.reelsclipper.publish.plist"
    data = plistlib.loads(body.encode())
    assert data["ProgramArguments"] == CMD
    assert data["StartInterval"] == 300 and data["RunAtLoad"] is True
    assert data["WorkingDirectory"] == str(tmp_path / "proj")
    assert data["StandardErrorPath"] == str(tmp_path / "data/scheduler.err.log")
    assert ["launchctl", "bootstrap", "gui/501", str(path)] in plan.install
    assert plan.uninstall == [["launchctl", "bootout", "gui/501", str(path)]]


def test_systemd_units(tmp_path: Path) -> None:
    plan = _plan("systemd", tmp_path)
    base = tmp_path / "home/.config/systemd/user"
    service = plan.files[base / "reelsclipper-publish.service"]
    timer = plan.files[base / "reelsclipper-publish.timer"]
    assert f"ExecStart={' '.join(CMD)}" in service
    assert f"WorkingDirectory={tmp_path / 'proj'}" in service and "Type=oneshot" in service
    assert "OnUnitActiveSec=5min" in timer and "Persistent=true" in timer
    assert ["systemctl", "--user", "enable", "--now", "reelsclipper-publish.timer"] in plan.install


def test_schtasks_command(tmp_path: Path) -> None:
    plan = osscheduler.render(
        "schtasks",
        cmd=[r"C:\Users\K\reelsclipper.exe", "publish", "--due"],
        workdir=Path(r"C:\Proj"),
        data_dir=tmp_path,
    )
    (create,) = plan.install
    assert create[:8] == ["schtasks", "/Create", "/F", "/SC", "MINUTE", "/MO", "5", "/TN"]
    assert create[-1] == r'cmd /c cd /d "C:\Proj" && C:\Users\K\reelsclipper.exe publish --due'
    assert not plan.files


def test_unknown_kind(tmp_path: Path) -> None:
    with pytest.raises(osscheduler.SchedulerError):
        _plan("cron", tmp_path)


def test_install_uninstall_writes_files_and_runs_commands(tmp_path: Path) -> None:
    plan = _plan("systemd", tmp_path)
    calls: list[list[str]] = []

    def runner(args: Sequence[str]) -> int:
        calls.append(list(args))
        return 0

    osscheduler.install(plan, runner)
    assert all(p.exists() for p in plan.files) and osscheduler.installed(plan)
    assert calls == plan.install
    osscheduler.uninstall(plan, runner)
    assert not any(p.exists() for p in plan.files) and not osscheduler.installed(plan)


def test_install_failure_and_launchd_first_bootout(tmp_path: Path) -> None:
    launchd = _plan("launchd", tmp_path)
    osscheduler.install(launchd, lambda args: 5 if "bootout" in args else 0)  # не падает
    with pytest.raises(osscheduler.SchedulerError):
        osscheduler.install(_plan("systemd", tmp_path), lambda args: 1)


def test_schtasks_installed_queries(tmp_path: Path) -> None:
    plan = osscheduler.render("schtasks", cmd=CMD, workdir=tmp_path, data_dir=tmp_path)
    assert osscheduler.installed(plan, lambda args: 0)
    assert not osscheduler.installed(plan, lambda args: 1)


def test_last_pass_from_stamp_or_log(tmp_path: Path) -> None:
    assert osscheduler.last_pass(tmp_path) is None
    (tmp_path / "publish.log").write_text(
        '{"ts": "2026-12-01T15:00:01.000Z", "event": "publish.done"}\nмусор\n', encoding="utf-8"
    )
    assert osscheduler.last_pass(tmp_path) == datetime(2026, 12, 1, 15, 0, 1, tzinfo=UTC)
    now = datetime(2026, 12, 2, 9, 30, tzinfo=UTC)
    osscheduler.touch_stamp(tmp_path, now)
    assert osscheduler.last_pass(tmp_path) == now


@pytest.mark.skipif(sys.platform == "win32", reason="имитация POSIX: HOME, симлинк, systemd")
def test_cli_scheduler_dry_run_and_status(
    cli_env: dict[str, str], runner: CliRunner, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setattr(osscheduler, "platform_kind", lambda platform=None: "systemd")
    monkeypatch.setattr(osscheduler, "_default_runner", lambda args: 0)
    monkeypatch.setattr(osscheduler.install, "__defaults__", (lambda args: 0,))
    dry = runner.invoke(cli.app, ["scheduler", "install", "--dry-run"])
    assert dry.exit_code == 0 and "OnUnitActiveSec=5min" in dry.output
    assert not (tmp_path / "home/.config").exists()  # dry-run ничего не пишет

    status = runner.invoke(cli.app, ["scheduler", "status"])
    assert status.exit_code == 1 and "Автозапуск: не установлен" in status.output
    assert "Последний проход: ещё не было" in status.output

    assert runner.invoke(cli.app, ["scheduler", "install"]).exit_code == 0
    assert runner.invoke(cli.app, ["publish", "--due"]).exit_code == 0
    status = runner.invoke(cli.app, ["scheduler", "status"])
    assert status.exit_code == 0 and "Автозапуск: установлен" in status.output
    assert "Ближайшая публикация: очередь пуста" in status.output
    assert "ещё не было" not in status.output

    monkeypatch.setattr(osscheduler.uninstall, "__defaults__", (lambda args: 0,))
    assert runner.invoke(cli.app, ["scheduler", "uninstall"]).exit_code == 0
    assert not (tmp_path / "home/.config/systemd/user/reelsclipper-publish.timer").exists()


@pytest.mark.skipif(sys.platform == "win32", reason="имитация POSIX: HOME, симлинк, systemd")
def test_command_keeps_venv_python_symlink(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Симлинк .venv/bin/python не разворачивается до базового Python без пакета."""
    import sys

    base = tmp_path / "uv-python" / "bin" / "python3.12"
    base.parent.mkdir(parents=True)
    base.write_text("")
    venv_bin = tmp_path / "proj" / ".venv" / "bin"
    venv_bin.mkdir(parents=True)
    (venv_bin / "python").symlink_to(base)
    monkeypatch.setattr(sys, "executable", str(venv_bin / "python"))
    monkeypatch.setattr(osscheduler.shutil, "which", lambda name: None)
    assert osscheduler.command()[:2] == [str(venv_bin / "python"), "-m"]
    (venv_bin / "reelsclipper").write_text("#!/bin/sh\n")
    assert osscheduler.command() == [str(venv_bin / "reelsclipper"), "publish", "--due"]
