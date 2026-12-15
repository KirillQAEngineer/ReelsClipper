"""Здоровье аккаунтов: сводка и ежесуточная проверка токена (#134)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from reelsclipper import health, owner_notify, telegram
from reelsclipper.config import Settings
from reelsclipper.errors import IgAuthError, IgTransientError
from reelsclipper.joblog import JobLog
from reelsclipper.models import IgAccount, IgAccountStatus, IgAccountType, PublicationStatus
from reelsclipper.publisher import Publisher, queue_job
from reelsclipper.store import Store
from tests.fakes import FakeInstagram, FakeTelegram
from tests.publish_helpers import GOOD_PROBE, NOW, prepared_job

SLOT = datetime(2026, 12, 1, 15, 1, tzinfo=UTC)


@pytest.fixture
def cfg(settings: Settings) -> Settings:
    return settings.model_copy(update={"timezone": "Europe/Moscow", "publish_times": ["18:00"]})


@pytest.fixture
def store(cfg: Settings) -> Store:
    return Store(cfg.db_path)


def make_account(store: Store, days: int = 60, issued_days: int = 1) -> IgAccount:
    return store.upsert_account(
        IgAccount(
            ig_user_id="111",
            username="first",
            account_type=IgAccountType.BUSINESS,
            token_issued_at=NOW - timedelta(days=issued_days),
            token_expires_at=NOW + timedelta(days=days),
        )
    )


def test_token_levels(store: Store) -> None:
    ok = health.account_health(store, make_account(store, 60), NOW)
    assert ok["level"] == "ok" and ok["token"]["days_left"] == 60
    soon = health.account_health(store, make_account(store, 6), NOW)
    assert soon["level"] == "warn" and soon["token"]["days_left"] == 6
    edge = health.account_health(store, make_account(store, 7), NOW)
    assert edge["token"]["level"] == "ok"
    gone = health.account_health(
        store, make_account(store, 1, issued_days=70), NOW + timedelta(days=2)
    )
    assert gone["level"] == "bad"


def test_never_expires_and_problem(store: Store) -> None:
    forever = store.upsert_account(
        IgAccount(
            ig_user_id="111",
            username="first",
            account_type=IgAccountType.BUSINESS,
            token_issued_at=NOW,
            token_expires_at=NOW + timedelta(days=3650),
        )
    )
    assert health.account_health(store, forever, NOW)["token"]["text"] == "бессрочный"
    assert forever.id is not None
    store.set_token_check(forever.id, NOW, "Токен отозван")
    acc = store.get_account(forever.id)
    assert acc is not None
    got = health.account_health(store, acc, NOW)
    assert got["level"] == "bad" and got["token"]["text"] == "Токен отозван"


def test_due_for_check(store: Store) -> None:
    acc = make_account(store)
    assert health.due_for_check(acc, NOW)
    assert acc.id is not None
    store.set_token_check(acc.id, NOW, None)
    acc = store.get_account(acc.id)  # type: ignore[assignment]
    assert not health.due_for_check(acc, NOW + timedelta(hours=23))
    assert health.due_for_check(acc, NOW + timedelta(hours=24))


def test_quota_error_and_queue(store: Store, cfg: Settings) -> None:
    acc = make_account(store)
    job = prepared_job(store, cfg, (50, 40))
    queue_job(store, cfg, job, NOW)
    pubs = store.job_publications(job.id)
    first = health.account_health(store, acc, NOW)
    assert first["queued"] == 2 and first["quota"]["used"] == 0 and first["last_error"] is None
    store.update_publication(pubs[0].id, status=PublicationStatus.FAILED, error="Файл не принят")
    h = health.account_health(store, acc, NOW + timedelta(minutes=1))
    assert h["last_error"]["text"] == "Файл не принят" and h["level"] == "warn"
    assert h["queued"] == 1


def _publisher(store: Store, cfg: Settings, ig: FakeInstagram, notes: list[str]) -> Publisher:
    return Publisher(
        store=store,
        settings=cfg,
        ig_factory=lambda a: ig,
        probe=lambda p: GOOD_PROBE,
        notify=notes.append,
        log=JobLog(cfg.data_dir, name="publish.log"),
        sleep=lambda s: None,
    )


def test_publisher_probes_token_once_a_day(store: Store, cfg: Settings) -> None:
    acc = make_account(store)
    ig = FakeInstagram(user_id="111")
    pub = _publisher(store, cfg, ig, [])
    pub.run(SLOT)
    pub.run(SLOT + timedelta(hours=1))
    assert sum(1 for c in ig.calls if c[0] == "limit") == 1
    checked = store.get_account(acc.id)
    assert (
        checked is not None and checked.token_checked_at == SLOT and checked.token_problem is None
    )
    pub.run(SLOT + timedelta(hours=25))
    assert sum(1 for c in ig.calls if c[0] == "limit") == 2


def test_probe_auth_failure_pauses_and_notifies_owner(
    store: Store, cfg: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    acc = make_account(store)
    tg = FakeTelegram()
    monkeypatch.setattr(telegram, "make_client", lambda settings: tg)
    from reelsclipper.adapters.telegram import Channel

    owner_notify.bind(store, tg, Channel("555", "Я"))  # type: ignore[arg-type]
    tg.sent.clear()
    notes: list[str] = []
    ig = FakeInstagram(user_id="111", auth_error=IgAuthError("Session expired", 190))
    _publisher(store, cfg, ig, notes).run(SLOT)
    after = store.get_account(acc.id)
    assert after is not None and after.status != IgAccountStatus.ACTIVE
    assert after.token_problem
    assert notes and any(m["chat_id"] == "555" for m in tg.sent)


def test_probe_transient_error_does_not_blame_token(store: Store, cfg: Settings) -> None:
    acc = make_account(store)
    ig = FakeInstagram(user_id="111", auth_error=IgTransientError("сеть"))
    _publisher(store, cfg, ig, []).run(SLOT)
    after = store.get_account(acc.id)
    assert after is not None and after.status == IgAccountStatus.ACTIVE
    assert after.token_checked_at is None and after.token_problem is None


def test_relogin_clears_old_token_check(store: Store) -> None:
    acc = make_account(store)
    assert acc.id is not None
    store.set_token_check(acc.id, NOW, "Токен отозван")
    again = store.upsert_account(
        acc.model_copy(
            update={"token_issued_at": NOW, "token_expires_at": NOW + timedelta(days=60)}
        )
    )
    assert again.token_problem is None and again.token_checked_at is None
    same = store.upsert_account(again)  # тот же токен: проверка не сбрасывается
    store.set_token_check(acc.id, NOW, "x")
    store.upsert_account(same)
    kept = store.get_account(acc.id)
    assert kept is not None and kept.token_problem == "x"


def test_probe_unexpected_error_does_not_break_pass(store: Store, cfg: Settings) -> None:
    make_account(store)
    ig = FakeInstagram(user_id="111", auth_error=ValueError("странный ответ"))
    _publisher(store, cfg, ig, []).run(SLOT)  # не бросает


def test_youtube_health_row(store: Store) -> None:
    acc = make_account(store, 60)
    assert health.account_health(store, acc, NOW)["youtube"] is None
    acc = store.set_account_youtube(acc.id, "UC1", "Мой канал", NOW)
    row = health.account_health(store, acc, NOW)["youtube"]
    assert row["channel"] == "Мой канал" and row["level"] == "ok"
    assert row["quota"] == {"used": 0, "total": 100, "level": "ok"}
    store.set_yt_problem(acc.id, "войди заново")
    acc = store.get_account(acc.id)
    assert health.account_health(store, acc, NOW)["level"] == "bad"
    # привязка заново снимает проблему
    acc = store.set_account_youtube(acc.id, "UC1", "Мой канал", NOW)
    assert acc.yt_problem is None


def test_youtube_quota_counts_sent_last_day(store: Store, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(health, "YT_QUOTA_WARN", 4)
    acc = store.set_account_youtube(make_account(store, 60).id, "UC1", "К", NOW)
    with store._tx() as c:
        c.execute(
            "INSERT INTO jobs (id, url, job_dir, mode, status, created_at)"
            " VALUES ('j', 'u', 'd', 'auto', 'done', ?)",
            (NOW.isoformat(),),
        )
        for i in range(1, 6):
            c.execute(
                "INSERT INTO publications (job_id, clip_index, slot_at, status, media_id,"
                " published_at, queued_at, updated_at)"
                " VALUES ('j', ?, ?, 'published', 'm', ?, ?, ?)",
                (i, NOW.isoformat(), NOW.isoformat(), NOW.isoformat(), NOW.isoformat()),
            )
            c.execute(
                "INSERT INTO yt_posts (publication_id, channel_id, status, sent_at, updated_at)"
                " VALUES (?, 'UC1', 'sent', ?, ?)",
                (i, (NOW - timedelta(hours=1)).isoformat(), NOW.isoformat()),
            )
    row = health.account_health(store, acc, NOW)["youtube"]
    assert row["quota"]["used"] == 5 and row["quota"]["level"] == "warn"
