"""Контракт CLI ``reelsclipper hashtags`` (#171)."""

from __future__ import annotations

from typing import Any

import pytest
from typer.testing import CliRunner

from reelsclipper import cli
from tests.fakes import FakeInstagram

EAA = "EAAfacebookLoginToken1234567890"


@pytest.fixture
def ig(cli_env: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> FakeInstagram:
    fake = FakeInstagram(user_id="111", username="first")
    monkeypatch.setattr(cli, "make_instagram", lambda settings, token, user_id=None: fake)
    monkeypatch.setattr("reelsclipper.osscheduler.platform_kind", lambda platform=None: "systemd")
    monkeypatch.setenv("HOME", cli_env["REELSCLIPPER_DATA_DIR"] + "/home")
    out = CliRunner().invoke(cli.app, ["ig", "login", "--token", EAA, "--ig-user-id", "111"])
    assert out.exit_code == 0, out.output
    return fake


def run(*args: str) -> Any:
    return CliRunner().invoke(cli.app, ["hashtags", *args])


def test_top_without_channels_says_so(ig: FakeInstagram) -> None:
    r = run("top")
    assert r.exit_code == 0 and "Хештегов нет" in r.output


def test_search_prints_media_and_quota(ig: FakeInstagram) -> None:
    ig.hashtags = {
        "кино": [{"id": "1", "permalink": "https://x/1", "caption": "#кино #хит", "likes": 5}]
    }
    r = run("search", "#кино")
    assert r.exit_code == 0, r.output
    assert "найдено 1" in r.output and "#хит" in r.output and "1 из 30" in r.output


def test_search_bad_tag_exit_code(ig: FakeInstagram) -> None:
    r = run("search", "не хештег")
    assert r.exit_code == 2
