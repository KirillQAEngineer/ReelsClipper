from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from reelsclipper import notify as notify_mod
from reelsclipper.joblog import JobLog, read_events
from reelsclipper.notify import TITLE, notify


def test_sends_with_title(tmp_path: Path) -> None:
    sent: list[tuple[str, str]] = []
    with JobLog(tmp_path) as log:
        ok = notify("Готово: 7 клипов", log=log, sender=lambda t, m: sent.append((t, m)))
    assert ok is True
    assert sent == [(TITLE, "Готово: 7 клипов")]
    assert TITLE == "ReelsClipper"
    assert read_events(tmp_path / "job.log")[0]["event"] == "notify.sent"


def test_disabled(tmp_path: Path) -> None:
    sent: list[str] = []
    assert notify("x", enabled=False, sender=lambda t, m: sent.append(m)) is False
    assert sent == []


def test_fallback_to_log_and_bell(tmp_path: Path) -> None:
    rang: list[bool] = []

    def broken(title: str, message: str) -> None:
        raise RuntimeError("D-Bus недоступен")

    with JobLog(tmp_path) as log:
        ok = notify("Ошибка: Прервано", log=log, sender=broken, bell=lambda: rang.append(True))
    assert ok is False
    assert rang == [True]
    event = read_events(tmp_path / "job.log")[0]
    assert event["event"] == "notify.fallback"
    assert event["level"] == "warning"
    assert event["text"] == "Ошибка: Прервано"
    assert "D-Bus" in event["error"]


def test_fallback_without_log() -> None:
    rang: list[bool] = []

    def broken(title: str, message: str) -> None:
        raise OSError("нет системы уведомлений")

    assert notify("x", sender=broken, bell=lambda: rang.append(True)) is False
    assert rang == [True]


def test_macos_uses_osascript_with_args(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    def fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(notify_mod.shutil, "which", lambda name: "/usr/bin/osascript")
    monkeypatch.setattr(notify_mod.subprocess, "run", fake_run)
    notify_mod.desktop_notify(TITLE, 'Готово: 6 клипов "в кавычках"')
    assert calls == [
        ["/usr/bin/osascript", "-e", notify_mod.OSASCRIPT, TITLE, 'Готово: 6 клипов "в кавычках"']
    ]


def test_macos_without_osascript_falls_back(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(notify_mod.shutil, "which", lambda name: None)
    rang: list[bool] = []
    with JobLog(tmp_path) as log:
        assert notify("x", log=log, bell=lambda: rang.append(True)) is False
    assert rang == [True]
