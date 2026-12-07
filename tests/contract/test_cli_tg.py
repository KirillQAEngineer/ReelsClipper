"""Контракт CLI ``reelsclipper tg`` (issue #109)."""

from __future__ import annotations

from typing import Any

import pytest
from typer.testing import CliRunner

from reelsclipper import cli, telegram
from reelsclipper.config import Settings, load_settings
from reelsclipper.secrets import get_tg_token
from reelsclipper.store import Store
from tests.fakes import FakeInstagram
from tests.unit.test_telegram import CHAT, TOKEN, _resolve_handler, admin_update, client_for, ok

TOKEN_IG = "IGAAfirstAccountToken1234567890"


@pytest.fixture
def env(cli_env: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> Settings:
    fake = FakeInstagram(user_id="111", username="first")
    monkeypatch.setattr(cli, "make_instagram", lambda settings, token, user_id=None: fake)
    monkeypatch.setattr("reelsclipper.osscheduler.platform_kind", lambda platform=None: "systemd")
    monkeypatch.setenv("HOME", cli_env["REELSCLIPPER_DATA_DIR"] + "/home")
    CliRunner().invoke(cli.app, ["ig", "login", "--token", TOKEN_IG])
    return load_settings()


def run(*args: str, input: str | None = None) -> Any:
    return CliRunner().invoke(cli.app, ["tg", *args], input=input)


def use_client(monkeypatch: pytest.MonkeyPatch, handler: Any) -> None:
    monkeypatch.setattr(telegram, "make_client", lambda settings: client_for(handler))


def test_login_checks_and_stores_token(env: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    from reelsclipper.adapters import telegram as adapter

    real = adapter.TelegramClient
    monkeypatch.setattr(
        adapter,
        "TelegramClient",
        lambda token: client_for(lambda m, p: ok({"id": 7, "username": "clipbot"})),
    )
    result = run("login", input=TOKEN + "\n")
    monkeypatch.setattr(adapter, "TelegramClient", real)
    assert result.exit_code == 0, result.output
    assert "@clipbot" in result.output and TOKEN not in result.output
    assert get_tg_token(env) == TOKEN
    assert run("login", "--remove").exit_code == 0
    assert get_tg_token(env) is None


def test_link_status_test_unlink(env: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[dict[str, Any]] = []

    def handler(method: str, params: dict[str, Any]) -> Any:
        if method == "sendMessage":
            sent.append(params)
            return ok({"message_id": 5})
        return _resolve_handler({"status": "administrator", "can_post_messages": True})(
            method, params
        )

    use_client(monkeypatch, handler)
    result = run("link", "@kino")
    assert result.exit_code == 0, result.output
    assert "Кино" in result.output
    assert run("test").exit_code == 0
    assert sent and sent[0]["chat_id"] == "-1001"
    assert "Кино" in run("status").output
    assert run("unlink").exit_code == 0
    with Store(env.db_path) as store:
        assert store.get_account().tg_chat_id is None  # type: ignore[union-attr]
    assert run("test").exit_code == 2


def test_channels_lists_and_hints(env: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    use_client(monkeypatch, lambda m, p: ok([admin_update(CHAT)]))
    assert "Кино" in run("channels").output
    use_client(monkeypatch, lambda m, p: ok([]))
    assert "tg link" in run("channels").output


def test_link_without_token_explains(env: Settings) -> None:
    result = run("link", "@kino")
    assert result.exit_code == 2
    assert "tg login" in result.output
