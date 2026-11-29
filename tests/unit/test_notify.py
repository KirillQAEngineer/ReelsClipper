from __future__ import annotations

from pathlib import Path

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
