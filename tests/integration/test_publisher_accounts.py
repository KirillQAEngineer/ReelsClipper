"""Публикация в несколько аккаунтов (фича 005, US3, T025, SC-004) на фейковом API."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from reelsclipper.config import Settings
from reelsclipper.errors import IgAuthError
from reelsclipper.joblog import JobLog
from reelsclipper.models import IgAccount, IgAccountStatus, IgAccountType, PublicationStatus
from reelsclipper.publisher import Publisher, queue_job
from reelsclipper.store import Store
from tests.fakes import FakeInstagram
from tests.publish_helpers import NOW, good_probe, prepared_job

S = PublicationStatus
SLOT1 = datetime(2026, 12, 1, 15, 0, tzinfo=UTC)  # 18:00 МСК


@pytest.fixture
def psettings(settings: Settings) -> Settings:
    return settings.model_copy(update={"timezone": "Europe/Moscow", "publish_times": ["18:00"]})


def _account(store: Store, uid: str, name: str) -> IgAccount:
    return store.upsert_account(
        IgAccount(
            ig_user_id=uid,
            username=name,
            account_type=IgAccountType.BUSINESS,
            token_issued_at=NOW - timedelta(hours=1),
            token_expires_at=NOW + timedelta(days=60),
        )
    )


class Two:
    def __init__(self, store: Store, settings: Settings) -> None:
        self.store, self.settings = store, settings
        self.a = _account(store, "111", "first")
        self.b = _account(store, "222", "second")
        self.ig = {self.a.id: FakeInstagram(user_id="111"), self.b.id: FakeInstagram(user_id="222")}
        self.used: list[int | None] = []
        self.notes: list[str] = []
        self.log = JobLog(settings.data_dir, name="publish.log")

    def factory(self, account: IgAccount | None) -> Any:
        assert account is not None
        self.used.append(account.id)
        return self.ig[account.id]

    def run(self, now: datetime) -> Any:
        return Publisher(
            store=self.store,
            settings=self.settings,
            ig_factory=self.factory,
            probe=good_probe,
            notify=self.notes.append,
            log=self.log,
            sleep=lambda s: None,
        ).run(now)


@pytest.fixture
def two(psettings: Settings) -> Iterator[Two]:
    with Store(psettings.db_path) as store:
        t = Two(store, psettings)
        yield t
        t.log.close()


def _queue_both(t: Two) -> None:
    queue_job(t.store, t.settings, prepared_job(t.store, t.settings, (50,)), NOW)
    queue_job(t.store, t.settings, prepared_job(t.store, t.settings, (50,)), NOW, account_id=t.b.id)


def test_same_slot_two_accounts_both_publish_each_with_own_client(two: Two) -> None:
    _queue_both(two)
    rows = two.store.list_publications()
    assert [p.slot_at for p in rows] == [SLOT1, SLOT1]
    result = two.run(SLOT1 + timedelta(minutes=1))
    assert len(result.published) == 2
    assert {p.status for p in two.store.list_publications()} == {S.PUBLISHED}
    assert set(two.used) == {two.a.id, two.b.id}
    assert len(two.ig[two.a.id].media) == 1 and len(two.ig[two.b.id].media) == 1


def test_expired_token_pauses_only_that_account(two: Two) -> None:
    _queue_both(two)
    two.ig[two.b.id].auth_error = IgAuthError("Invalid OAuth access token", 190)
    result = two.run(SLOT1 + timedelta(minutes=1))
    assert result.paused
    by_acc = {p.account_id: p for p in two.store.list_publications()}
    assert by_acc[None].status == S.PUBLISHED
    assert by_acc[two.b.id].status == S.PAUSED
    assert two.store.get_account(two.a.id).status == IgAccountStatus.ACTIVE  # type: ignore[union-attr]
    assert two.store.get_account(two.b.id).status == IgAccountStatus.EXPIRED  # type: ignore[union-attr]
    assert any("@second" in n for n in two.notes)


def test_daily_limit_counted_per_account(two: Two) -> None:
    _queue_both(two)
    two.ig[two.a.id].quota_used = two.ig[two.a.id].quota_total
    result = two.run(SLOT1 + timedelta(minutes=1))
    by_acc = {p.account_id: p for p in two.store.list_publications()}
    assert by_acc[two.b.id].status == S.PUBLISHED
    assert by_acc[None].status == S.QUEUED and by_acc[None].slot_at == SLOT1 + timedelta(days=1)
    assert result.postponed == [by_acc[None].id]


def test_queue_uses_reel_account_choice(two: Two) -> None:
    from reelsclipper.services import set_clip_account

    job = prepared_job(two.store, two.settings, (50, 90))
    from reelsclipper.models import CaptionEntry, Captions
    from reelsclipper.stages import atomic_write_json
    from reelsclipper.stages.prepare import captions_path

    atomic_write_json(
        captions_path(job),
        Captions(clips=[CaptionEntry(index=i, hook="Хук", text="Текст") for i in (1, 2)]),
    )
    out = set_clip_account(two.store, job, 2, two.b.id)
    assert out["account_id"] == two.b.id
    # Шаблон задачи от «по умолчанию», а у второго аккаунта свой «Стандартный».
    pubs = queue_job(two.store, two.settings, job, NOW)
    accs = {p.clip_index: p.account_id for p in pubs}
    assert accs == {1: None, 2: two.b.id}
    # Разные аккаунты: оба Reel в ближайший слот.
    assert {p.slot_at for p in pubs} == {SLOT1}
