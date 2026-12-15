"""Контракт CLI ``reelsclipper yt`` (спека #140, тикет #143)."""

from __future__ import annotations

from typing import Any

import pytest
from typer.testing import CliRunner

from reelsclipper import cli
from reelsclipper.adapters import youtube as adapter
from reelsclipper.config import Settings, load_settings
from reelsclipper.models import YtStatus
from reelsclipper.secrets import get_yt_account_token, get_yt_credentials
from reelsclipper.store import Store
from tests.fakes import FakeInstagram

TOKEN_IG = "IGAAfirstAccountToken1234567890"
SECRET = "GOCSPX-cliSecretValue123"
REFRESH = "1//cliRefreshToken123456"


@pytest.fixture
def env(cli_env: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> Settings:
    fake = FakeInstagram(user_id="111", username="first")
    monkeypatch.setattr(cli, "make_instagram", lambda settings, token, user_id=None: fake)
    monkeypatch.setattr("reelsclipper.osscheduler.platform_kind", lambda platform=None: "systemd")
    monkeypatch.setenv("HOME", cli_env["REELSCLIPPER_DATA_DIR"] + "/home")
    CliRunner().invoke(cli.app, ["ig", "login", "--token", TOKEN_IG])
    return load_settings()


def run(*args: str, input: str | None = None) -> Any:
    return CliRunner().invoke(cli.app, ["yt", *args], input=input)


class FakeClient:
    def __init__(self, creds: Any) -> None:
        self.creds = creds

    def channel(self) -> adapter.Channel:
        return adapter.Channel("UC1", "Мой канал")

    def __enter__(self) -> FakeClient:
        return self

    def __exit__(self, *exc: object) -> None:
        pass


def fake_login(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(adapter, "login", lambda creds, **kw: REFRESH)
    monkeypatch.setattr(adapter, "YouTubeClient", FakeClient)


def test_login_binds_channel_and_hides_secrets(
    env: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_login(monkeypatch)
    result = run("login", "--privacy", "unlisted", input=f"cid\n{SECRET}\n")
    assert result.exit_code == 0, result.output
    assert (
        "Мой канал" in result.output
        and SECRET not in result.output
        and REFRESH not in result.output
    )
    assert get_yt_credentials(env)[:2] == ("cid", SECRET)
    with Store(env.db_path) as s:
        acc = s.get_account()
        assert acc.yt_channel_title == "Мой канал" and acc.yt_privacy == "unlisted"
        assert get_yt_account_token(env, acc.ig_user_id) == REFRESH
    status = run("status")
    assert "Мой канал (unlisted)" in status.output and "из 100" in status.output
    assert run("login", "--remove").exit_code == 0
    assert get_yt_credentials(env) is None


def test_second_login_reuses_saved_keys(env: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_login(monkeypatch)
    run("login", input=f"cid\n{SECRET}\n")
    again = run("login")  # ключи уже сохранены: ничего не спрашивает
    assert again.exit_code == 0, again.output


def test_privacy_unlink_and_errors(env: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    assert run("privacy", "public").exit_code != 0  # канала ещё нет
    fake_login(monkeypatch)
    run("login", input=f"cid\n{SECRET}\n")
    assert run("privacy", "bogus").exit_code != 0
    assert run("privacy", "private").exit_code == 0
    with Store(env.db_path) as s:
        assert s.get_account().yt_privacy == "private"
    assert "отвязан" in run("unlink").output
    with Store(env.db_path) as s:
        acc = s.get_account()
        assert acc.yt_channel_id is None
        assert get_yt_account_token(env, acc.ig_user_id) is None


def test_test_command_needs_login(env: Settings) -> None:
    result = run("test")
    assert result.exit_code != 0 and "yt login" in result.output


def test_send_needs_published_reel(env: Settings) -> None:
    result = run("send", "999")
    assert result.exit_code != 0
    with Store(env.db_path) as s:
        assert s.get_yt_post(999) is None and YtStatus.SENT
