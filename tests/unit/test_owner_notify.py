"""Уведомления владельцу в личный чат Telegram (#133)."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest

from reelsclipper import owner_notify, telegram
from reelsclipper.adapters.telegram import Channel, TelegramError
from reelsclipper.config import Settings
from reelsclipper.models import IgAccount, IgAccountType, PublicationStatus
from reelsclipper.publisher import Publisher, queue_job
from reelsclipper.store import Store
from tests.fakes import FakeInstagram, FakeTelegram
from tests.publish_helpers import GOOD_PROBE, NOW, prepared_job

ME = Channel(chat_id="555", title="Кирилл", username="kirill")


@pytest.fixture
def store(tmp_path: Path) -> Store:
    return Store(tmp_path / "db.sqlite")


def patch_client(monkeypatch: pytest.MonkeyPatch, fake: FakeTelegram) -> None:
    monkeypatch.setattr(telegram, "make_client", lambda settings: fake)


def test_state_unlinked_then_bound(store: Store) -> None:
    st = owner_notify.state(store)
    assert not st["linked"] and [e["id"] for e in st["events"]] == list(owner_notify.EVENTS)
    assert all(e["enabled"] for e in st["events"])
    fake = FakeTelegram()
    owner_notify.bind(store, fake, ME)  # type: ignore[arg-type]
    assert fake.sent[0]["chat_id"] == "555"  # проверочное сообщение
    st = owner_notify.state(store)
    assert st["linked"] and st["chat_title"] == "Кирилл (@kirill)"
    owner_notify.unbind(store)
    assert not owner_notify.state(store)["linked"]


def test_dispatch_respects_link_and_toggles(
    store: Store, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeTelegram()
    patch_client(monkeypatch, fake)
    assert not owner_notify.dispatch(store, settings, "published", "x")  # чат не привязан
    owner_notify.bind(store, fake, ME)  # type: ignore[arg-type]
    fake.sent.clear()
    assert owner_notify.dispatch(store, settings, "published", "готово")
    owner_notify.set_event(store, "published", False)
    assert not owner_notify.dispatch(store, settings, "published", "ещё")
    assert owner_notify.dispatch(store, settings, "job", "задача")
    assert [m["text"] for m in fake.sent] == ["готово", "задача"]
    with pytest.raises(ValueError):
        owner_notify.set_event(store, "nope", True)


def test_dispatch_never_raises_and_masks(
    store: Store, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeTelegram()
    owner_notify.bind(store, fake, ME)  # type: ignore[arg-type]
    patch_client(monkeypatch, FakeTelegram(fail=TelegramError("сеть", "net")))
    assert owner_notify.dispatch(store, settings, "published", "x") is False


def test_send_test_requires_chat(store: Store) -> None:
    with pytest.raises(TelegramError):
        owner_notify.send_test(store, FakeTelegram())  # type: ignore[arg-type]


def _publisher(store: Store, settings: Settings, ig: FakeInstagram) -> Publisher:
    from reelsclipper.joblog import JobLog

    return Publisher(
        store=store,
        settings=settings,
        ig_factory=lambda a: ig,
        probe=lambda p: GOOD_PROBE,
        notify=lambda m: None,
        log=JobLog(settings.data_dir, name="publish.log"),
        sleep=lambda s: None,
    )


def test_publish_sends_published_and_queue_empty(
    store: Store, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datetime import UTC, datetime

    settings = settings.model_copy(update={"timezone": "Europe/Moscow", "publish_times": ["18:00"]})
    store.upsert_account(
        IgAccount(
            ig_user_id="111",
            username="first",
            account_type=IgAccountType.BUSINESS,
            token_issued_at=NOW - timedelta(hours=1),
            token_expires_at=NOW + timedelta(days=60),
        )
    )
    fake = FakeTelegram()
    patch_client(monkeypatch, fake)
    owner_notify.bind(store, fake, ME)  # type: ignore[arg-type]
    fake.sent.clear()
    job = prepared_job(store, settings, (50,))
    queue_job(store, settings, job, NOW)
    slot = datetime(2026, 12, 1, 15, 1, tzinfo=UTC)
    _publisher(store, settings, FakeInstagram(user_id="111")).run(slot)
    pub = store.job_publications(job.id)[0]
    assert pub.status == PublicationStatus.PUBLISHED
    texts = [m["text"] for m in fake.sent]
    assert any("Reel опубликован" in t for t in texts)
    assert any("Очередь публикаций пуста" in t for t in texts)
