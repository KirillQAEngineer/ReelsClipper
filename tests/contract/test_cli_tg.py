"""Контракт CLI ``reelsclipper tg`` (issue #109)."""

from __future__ import annotations

from typing import Any

import pytest
from typer.testing import CliRunner

from reelsclipper import cli, telegram
from reelsclipper.adapters.telegram import TelegramError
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


def _published_pub(env: Settings) -> int:
    from datetime import UTC, datetime, timedelta

    from reelsclipper.joblog import JobLog
    from reelsclipper.publisher import Publisher, queue_job
    from tests.fakes import FakeInstagram as FI
    from tests.publish_helpers import GOOD_PROBE, NOW, prepared_job

    slot = datetime(2026, 12, 1, 15, 1, tzinfo=UTC)
    with Store(env.db_path) as store:
        account = store.get_account()
        assert account and account.id
        store.set_account_telegram(account.id, "-1001", "Кино", NOW - timedelta(days=1))
        job = prepared_job(store, env, (50,))
        queue_job(store, env, job, NOW)
        log = JobLog(env.data_dir, name="publish.log")
        Publisher(
            store=store,
            settings=env,
            ig_factory=lambda a: FI(user_id="111"),
            probe=lambda p: GOOD_PROBE,
            notify=lambda m: None,
            log=log,
            sleep=lambda s: None,
            tg_factory=lambda: (_ for _ in ()).throw(TelegramError("сеть", "net")),
        ).run(slot)
        log.close()
        return store.job_publications(job.id)[0].id


def test_send_resends_after_failure_and_guards_duplicates(
    env: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.fakes import FakeTelegram

    pub_id = _published_pub(env)
    with Store(env.db_path) as store:
        post = store.get_tg_post(pub_id)
        assert post is not None and post.status.value == "failed"
    fake = FakeTelegram()
    monkeypatch.setattr(telegram, "make_client", lambda settings: fake)
    result = run("send", str(pub_id))
    assert result.exit_code == 0, result.output
    assert len(fake.sent) == 1
    again = run("send", str(pub_id))
    assert again.exit_code == 2 and "--again" in again.output
    assert run("send", str(pub_id), "--again").exit_code == 0 and len(fake.sent) == 2
    assert run("send", "999").exit_code == 2


def test_send_reports_failure(env: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.fakes import FakeTelegram

    pub_id = _published_pub(env)
    monkeypatch.setattr(
        telegram,
        "make_client",
        lambda settings: FakeTelegram(fail=TelegramError("нет прав", "rights")),
    )
    result = run("send", str(pub_id))
    assert result.exit_code == 5 and "нет прав" in result.output


def test_notify_bind_status_toggle_test(env: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    from reelsclipper.adapters.telegram import Channel
    from tests.fakes import FakeTelegram

    fake = FakeTelegram(chats=[Channel("555", "Кирилл")])
    monkeypatch.setattr(telegram, "make_client", lambda settings: fake)
    assert "не привязан" in run("notify", "status").output
    assert run("notify", "bind").exit_code == 2  # чужой /start сам не привязывается
    bound = run("notify", "bind", "--chat", "555")
    assert bound.exit_code == 0, bound.output
    assert fake.sent and fake.sent[0]["chat_id"] == "555"
    assert run("notify", "off", "published").exit_code == 0
    status = run("notify", "status").output
    assert "Кирилл" in status and "выкл  published" in status
    assert run("notify", "on", "nope").exit_code == 2
    assert run("notify", "test").exit_code == 0 and len(fake.sent) == 2
    assert run("notify", "unbind").exit_code == 0
    assert run("notify", "test").exit_code == 2


def test_notify_bind_needs_choice_and_chat(env: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    from reelsclipper.adapters.telegram import Channel
    from tests.fakes import FakeTelegram

    fake = FakeTelegram()
    monkeypatch.setattr(telegram, "make_client", lambda settings: fake)
    assert run("notify", "bind", "--chat", "1").exit_code == 2  # чатов нет
    fake.chats = [Channel("1", "Один"), Channel("2", "Два")]
    many = run("notify", "bind")
    assert many.exit_code == 2 and "--chat" in many.output
    assert run("notify", "bind", "--chat", "2").exit_code == 0
