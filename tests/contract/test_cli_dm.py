"""Контракт CLI ``reelsclipper dm`` (#173)."""

from __future__ import annotations

from typing import Any

import pytest
from typer.testing import CliRunner

from reelsclipper import cli
from tests.fakes import FakeInstagram

TOKEN = "IGAAfirstAccountToken1234567890"


@pytest.fixture
def ig(cli_env: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> FakeInstagram:
    fake = FakeInstagram(user_id="111", username="first")
    monkeypatch.setattr(cli, "make_instagram", lambda settings, token, user_id=None: fake)
    monkeypatch.setattr("reelsclipper.osscheduler.platform_kind", lambda platform=None: "systemd")
    monkeypatch.setenv("HOME", cli_env["REELSCLIPPER_DATA_DIR"] + "/home")
    assert CliRunner().invoke(cli.app, ["ig", "login", "--token", TOKEN]).exit_code == 0
    return fake


def run(*args: str) -> Any:
    return CliRunner().invoke(cli.app, ["dm", *args])


def test_default_off_and_rules_lifecycle(ig: FakeInstagram) -> None:
    assert "выключен" in run("status").output
    assert run("check").exit_code == 2  # выключено
    add = run("add", "--words", "цена, прайс", "--reply", "Скоро отвечу")
    assert add.exit_code == 0 and "Правило 1" in add.output
    assert run("add", "--reply", "").exit_code == 2
    on = run("on")
    assert "включён" in on.output and "после включения" in on.output
    out = run("status").output
    assert "цена, прайс" in out and "Скоро отвечу" in out and "Это автоответ." in out
    chk = run("check")
    assert chk.exit_code == 0 and "отвечено 0" in chk.output
    assert run("remove", "1").exit_code == 0 and run("remove", "1").exit_code == 2
    assert run("off").exit_code == 0


def test_disclosure_options(ig: FakeInstagram) -> None:
    assert "выключена" in run("disclosure", "--off").output
    assert "Я бот" in run("disclosure", "--text", "Я бот").output
    assert "Это автоответ." in run("disclosure", "--default").output
