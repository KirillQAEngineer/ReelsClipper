"""Контракт CLI аккаунтов (фича 005, US3, T026; contracts/cli.md › Аккаунты, План)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

import pytest
from typer.testing import CliRunner

from reelsclipper import cli
from reelsclipper.config import Settings, load_settings
from reelsclipper.models import PublicationStatus
from reelsclipper.store import Store
from tests.fakes import FakeInstagram
from tests.publish_helpers import NOW, prepared_job

S = PublicationStatus
TOKEN_A = "IGAAfirstAccountToken1234567890"
TOKEN_B = "IGAAsecondAccountToken123456789"


@pytest.fixture
def fakes(cli_env: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> dict[str, FakeInstagram]:
    f = {
        TOKEN_A: FakeInstagram(user_id="111", username="first"),
        TOKEN_B: FakeInstagram(user_id="222", username="second"),
    }
    monkeypatch.setattr(cli, "make_instagram", lambda settings, token, user_id=None: f[token])
    monkeypatch.setattr(cli, "_now", lambda: NOW)
    monkeypatch.setenv("HOME", cli_env["REELSCLIPPER_DATA_DIR"] + "/home")
    monkeypatch.setattr("reelsclipper.osscheduler.platform_kind", lambda platform=None: "systemd")
    return f


@pytest.fixture
def cfg(cli_env: dict[str, str]) -> Settings:
    return load_settings()


@pytest.fixture
def db(cfg: Settings) -> Iterator[Store]:
    with Store(cfg.db_path) as s:
        yield s


def _run(runner: CliRunner, *args: str) -> Any:
    return runner.invoke(cli.app, list(args))


@pytest.fixture
def two(runner: CliRunner, fakes: dict[str, FakeInstagram], db: Store) -> None:
    for token in (TOKEN_A, TOKEN_B):
        r = _run(runner, "ig", "login", "--token", token)
        assert r.exit_code == 0, r.output


def test_ig_accounts_lists_both_without_token(runner: CliRunner, two: None) -> None:
    r = _run(runner, "ig", "accounts")
    assert r.exit_code == 0, r.output
    assert "@first" in r.output and "@second" in r.output and "основной" in r.output
    data = json.loads(_run(runner, "ig", "accounts", "--json").output)
    assert [a["username"] for a in data["accounts"]] == ["first", "second"]
    assert data["default_id"] == data["accounts"][0]["id"]
    for out in (r.output, json.dumps(data)):
        assert TOKEN_A not in out and TOKEN_B not in out


def test_ig_health_lists_both(runner: CliRunner, two: None) -> None:
    r = _run(runner, "ig", "health")
    assert r.exit_code == 0, r.output
    assert "@first" in r.output and "@second" in r.output
    assert "токен:" in r.output and "из 50" in r.output and "последняя ошибка: нет" in r.output
    data = json.loads(_run(runner, "ig", "accounts", "--json").output)
    assert data["accounts"][0]["health"]["level"] in ("ok", "warn", "bad")
    assert TOKEN_A not in r.output


def test_ig_default_switches(runner: CliRunner, two: None, db: Store) -> None:
    r = _run(runner, "ig", "default", "@second")
    assert r.exit_code == 0 and "@second" in r.output
    assert db.get_account().username == "second"  # type: ignore[union-attr]
    assert _run(runner, "ig", "default", "@nobody").exit_code == 2


def test_ig_stories_toggle(runner: CliRunner, two: None, db: Store) -> None:
    assert not db.get_account().stories_enabled  # type: ignore[union-attr]
    r = _run(runner, "ig", "stories", "@second", "on")
    assert r.exit_code == 0 and "включены" in r.output
    assert db.find_account("second").stories_enabled  # type: ignore[union-attr]
    assert not db.get_account().stories_enabled  # type: ignore[union-attr]
    assert _run(runner, "ig", "stories", "@second", "off").exit_code == 0
    assert not db.find_account("second").stories_enabled  # type: ignore[union-attr]
    assert _run(runner, "ig", "stories", "@second", "maybe").exit_code == 2
    data = json.loads(_run(runner, "ig", "accounts", "--json").output)
    assert all(a["stories_enabled"] is False for a in data["accounts"])


def test_queue_add_account_and_change(
    runner: CliRunner, two: None, db: Store, cfg: Settings
) -> None:
    job = prepared_job(db, cfg, (50, 90))
    r = _run(runner, "queue", "add", job.id, "--account", "@second")
    assert r.exit_code == 0, r.output
    assert "@second" in r.output
    second = db.find_account("second")
    assert {p.account_id for p in db.list_publications()} == {second.id}  # type: ignore[union-attr]
    pub = db.list_publications()[0]
    r = _run(runner, "queue", "account", str(pub.id), "@first")
    assert r.exit_code == 0, r.output
    assert "@first" in r.output
    listed = json.loads(_run(runner, "queue", "list", "--json").output)
    assert {row["account"]["username"] for row in listed} == {"first", "second"}


def test_ig_logout_account_needs_decision(
    runner: CliRunner, two: None, db: Store, cfg: Settings
) -> None:
    job = prepared_job(db, cfg, (50,))
    assert _run(runner, "queue", "add", job.id, "--account", "@second").exit_code == 0
    r = _run(runner, "ig", "logout", "@second")
    assert r.exit_code == 4
    assert "--move-to" in r.output
    r = _run(runner, "ig", "logout", "@second", "--move-to", "@first")
    assert r.exit_code == 0, r.output
    assert "Переведено на @first: 1" in r.output
    assert db.find_account("second") is None


def test_ig_logout_unqueue(runner: CliRunner, two: None, db: Store, cfg: Settings) -> None:
    job = prepared_job(db, cfg, (50,))
    _run(runner, "queue", "add", job.id, "--account", "@second")
    r = _run(runner, "ig", "logout", "@second", "--unqueue")
    assert r.exit_code == 0 and "Снято с плана: 1" in r.output
    assert db.list_publications()[0].status == S.REMOVED


def test_ig_status_of_account(runner: CliRunner, two: None) -> None:
    r = _run(runner, "ig", "status", "@second")
    assert r.exit_code == 0, r.output
    assert "@second" in r.output and "Квота за сутки" in r.output
