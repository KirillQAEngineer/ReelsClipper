"""Контракт CLI ``reelsclipper tt`` (спека #162, тикет #165)."""

from __future__ import annotations

from typing import Any

import pytest
from typer.testing import CliRunner

from reelsclipper import cli
from reelsclipper.adapters import tiktok as adapter
from reelsclipper.config import Settings, load_settings
from reelsclipper.secrets import get_tt_account_token, get_tt_credentials
from reelsclipper.store import Store
from tests.fakes import FakeInstagram

TOKEN_IG = "IGAAfirstAccountToken1234567890"
SECRET = "cliSecretValue123456"
REFRESH = "rft.cliRefreshToken123456"


@pytest.fixture
def env(cli_env: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> Settings:
    fake = FakeInstagram(user_id="111", username="first")
    monkeypatch.setattr(cli, "make_instagram", lambda settings, token, user_id=None: fake)
    monkeypatch.setattr("reelsclipper.osscheduler.platform_kind", lambda platform=None: "systemd")
    monkeypatch.setenv("HOME", cli_env["REELSCLIPPER_DATA_DIR"] + "/home")
    CliRunner().invoke(cli.app, ["ig", "login", "--token", TOKEN_IG])
    return load_settings()


def run(*args: str, input: str | None = None) -> Any:
    return CliRunner().invoke(cli.app, ["tt", *args], input=input)


class FakeClient:
    def __init__(self, creds: Any, **kw: Any) -> None:
        self.creds = creds

    def profile(self) -> tuple[str, str]:
        return "OPEN1", "Мой TikTok"

    def __enter__(self) -> FakeClient:
        return self

    def __exit__(self, *exc: object) -> None:
        pass


def fake_login(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    def login(creds: Any, **kw: Any) -> adapter.Login:
        calls.append(kw)
        return adapter.Login(REFRESH, "OPEN1", "user.info.basic")

    monkeypatch.setattr(adapter, "login", login)
    monkeypatch.setattr(adapter, "TikTokClient", FakeClient)
    return calls


def test_login_binds_account_and_hides_secrets(
    env: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = fake_login(monkeypatch)
    result = run("login", "--mode", "direct", input=f"key1\n{SECRET}\n")
    assert result.exit_code == 0, result.output
    assert "Мой TikTok" in result.output and SECRET not in result.output
    assert REFRESH not in result.output and "аудит" in result.output
    assert calls[0]["mode"] == "direct"
    assert get_tt_credentials(env)[:2] == ("key1", SECRET)
    with Store(env.db_path) as s:
        acc = s.get_account()
        assert acc.tt_display_name == "Мой TikTok" and acc.tt_mode == "direct"
        assert acc.tt_privacy == "SELF_ONLY"
        assert get_tt_account_token(env, acc.ig_user_id) == REFRESH
    status = run("status")
    assert "режим direct, SELF_ONLY" in status.output and "из 15" in status.output
    assert run("login", "--remove").exit_code == 0
    assert get_tt_credentials(env) is None


def test_second_login_reuses_saved_keys_default_draft(
    env: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_login(monkeypatch)
    first = run("login", input=f"key1\n{SECRET}\n")
    assert "опубликуй его там" in first.output
    again = run("login")
    assert again.exit_code == 0, again.output
    assert "из 5" in run("status").output


def test_mode_privacy_unlink_and_errors(env: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    assert run("mode", "direct").exit_code != 0  # аккаунта TikTok ещё нет
    fake_login(monkeypatch)
    run("login", input=f"key1\n{SECRET}\n")
    assert run("mode", "bogus").exit_code != 0
    assert run("privacy", "bogus").exit_code != 0
    assert run("mode", "direct").exit_code == 0
    assert run("privacy", "MUTUAL_FOLLOW_FRIENDS").exit_code == 0
    with Store(env.db_path) as s:
        acc = s.get_account()
        assert acc.tt_mode == "direct" and acc.tt_privacy == "MUTUAL_FOLLOW_FRIENDS"
    assert "отвязан" in run("unlink").output
    with Store(env.db_path) as s:
        acc = s.get_account()
        assert acc.tt_open_id is None
        assert get_tt_account_token(env, acc.ig_user_id) is None


def test_test_command_needs_login(env: Settings) -> None:
    result = run("test")
    assert result.exit_code != 0 and "tt login" in result.output


def test_send_needs_published_reel(env: Settings) -> None:
    assert run("send", "999").exit_code != 0
    with Store(env.db_path) as s:
        assert s.get_tt_post(999) is None
