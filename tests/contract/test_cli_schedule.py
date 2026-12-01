"""T017: команды schedule show/set и queue at (contracts/cli.md фичи 005 › Расписание)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from reelsclipper import cli
from reelsclipper.config import Settings, load_settings
from reelsclipper.publisher import queue_job
from reelsclipper.store import Store
from tests.publish_helpers import NOW, connect, prepared_job


@pytest.fixture
def cfg(cli_env: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> Settings:
    monkeypatch.setattr(cli, "_now", lambda: NOW)
    return load_settings()


@pytest.fixture
def db(cfg: Settings) -> Iterator[Store]:
    with Store(cfg.db_path) as s:
        connect(s)
        yield s


def _run(runner: CliRunner, *args: str) -> Any:
    return runner.invoke(cli.app, list(args))


def test_schedule_show_defaults_to_daily(runner: CliRunner, cfg: Settings) -> None:
    result = _run(runner, "schedule", "show", "--days", "3")
    assert result.exit_code == 0, result.output
    assert "Часовой пояс ПК: Europe/Moscow (UTC+03:00)" in result.output
    assert "1. каждый день 18:00" in result.output
    assert "Ближайшие: 01.12 18:00, 02.12 18:00, 03.12 18:00" in result.output


def test_schedule_set_writes_env_and_json(runner: CliRunner, cfg: Settings) -> None:
    result = _run(runner, "schedule", "set", "пн,ср 18:00", "1,15 12:00", "31 09:00")
    assert result.exit_code == 0, result.output
    assert "Слоты: пн,ср 18:00; 1,15 12:00; 31 09:00" in result.output
    assert "31 числа бывают не в каждом месяце" in result.output
    assert "REELSCLIPPER_SCHEDULE='[" in Path(".env").read_text(encoding="utf-8")

    shown = _run(runner, "schedule", "show", "--json", "--days", "2")
    assert shown.exit_code == 0, shown.output
    data = json.loads(shown.output)
    assert data["text"] == ["пн,ср 18:00", "1,15 12:00", "31 09:00"]
    assert data["slots"][0] == {"time": "18:00", "kind": "weekdays", "days": [1, 3]}
    assert data["tz"] == {"name": "Europe/Moscow", "offset": "UTC+03:00"}
    assert data["upcoming"] == ["02.12 18:00", "07.12 18:00"]


@pytest.mark.parametrize("bad", ["пн 25:00", "пн,1 18:00"])
def test_schedule_set_bad_slot_exit_2(runner: CliRunner, cfg: Settings, bad: str) -> None:
    result = _run(runner, "schedule", "set", "18:00", bad)
    assert result.exit_code == 2
    assert not Path(".env").exists() or "SCHEDULE" not in Path(".env").read_text()


def test_queue_at_and_back_to_slot(runner: CliRunner, cfg: Settings, db: Store) -> None:
    job = prepared_job(db, cfg, (90, 80))
    queue_job(db, cfg, job, NOW)
    pub_id = db.list_publications()[1].id

    result = _run(runner, "queue", "at", str(pub_id), "05.12.2026", "11:15")
    assert result.exit_code == 0, result.output
    assert "выйдет точно в 05.12 11:15" in result.output
    listed = _run(runner, "queue", "list")
    assert "точно" in listed.output

    back = _run(runner, "queue", "at", str(pub_id), "--slot")
    assert back.exit_code == 0, back.output
    assert "вернулась в слоты" in back.output
    assert "точно" not in _run(runner, "queue", "list").output


def test_queue_at_errors(runner: CliRunner, cfg: Settings, db: Store) -> None:
    job = prepared_job(db, cfg, (90,))
    queue_job(db, cfg, job, NOW)
    pub_id = db.list_publications()[0].id
    assert _run(runner, "queue", "at", str(pub_id)).exit_code == 2
    past = _run(runner, "queue", "at", str(pub_id), "30.11.2026", "10:00")
    assert past.exit_code == 2 and "прошлое" in past.output
