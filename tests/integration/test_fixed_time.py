"""T016: точное время публикации и перестройка плана (фича 005, US4, research.md R9)."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from reelsclipper import publisher, services
from reelsclipper.config import Settings
from reelsclipper.joblog import JobLog
from reelsclipper.models import PublicationStatus
from reelsclipper.publisher import Publisher, queue_job, replan_if_tz_changed
from reelsclipper.secrets import set_token
from reelsclipper.services import ServiceError
from reelsclipper.store import Store
from tests.fakes import FakeInstagram
from tests.publish_helpers import NOW, SECRET_TOKEN, connect, good_probe, prepared_job

S = PublicationStatus
SLOT1 = datetime(2026, 12, 1, 15, 0, tzinfo=UTC)  # 18:00 МСК
DAY = timedelta(days=1)


@pytest.fixture
def msettings(settings: Settings) -> Settings:
    return settings.model_copy(update={"timezone": "Europe/Moscow", "publish_times": ["18:00"]})


@pytest.fixture
def mstore(msettings: Settings) -> Iterator[Store]:
    with Store(msettings.db_path) as s:
        connect(s)
        set_token(SECRET_TOKEN)
        yield s


def _queue(store: Store, settings: Settings, n: int = 3) -> dict[int, int]:
    job = prepared_job(store, settings, tuple(range(90, 90 - 10 * n, -10)))
    queue_job(store, settings, job, NOW)
    return {p.clip_index: p.id for p in store.list_publications()}


def _by_clip(store: Store) -> dict[int, object]:
    return {p.clip_index: p for p in store.list_publications()}


def test_fixed_row_keeps_time_when_slots_change(
    mstore: Store, msettings: Settings, tmp_path: Path
) -> None:
    ids = _queue(mstore, msettings)  # 1.12, 2.12, 3.12 в 18:00 МСК
    pub = services.queue_at(mstore, msettings, ids[2], "05.12.2026 11:15", NOW)
    assert pub.fixed and pub.slot_at == datetime(2026, 12, 5, 8, 15, tzinfo=UTC)

    slots = services.parse_slots(["каждый день 10:00"])
    new, moved = services.schedule_set(mstore, msettings, slots, NOW, tmp_path / ".env")
    assert moved == 2
    rows = _by_clip(mstore)
    assert rows[1].slot_at == datetime(2026, 12, 2, 7, 0, tzinfo=UTC)  # 1.12 10:00 уже прошло
    assert rows[3].slot_at == datetime(2026, 12, 3, 7, 0, tzinfo=UTC)
    assert rows[2].slot_at == datetime(2026, 12, 5, 8, 15, tzinfo=UTC) and rows[2].fixed
    assert "REELSCLIPPER_SCHEDULE=" in (tmp_path / ".env").read_text(encoding="utf-8")
    assert new.slot_rules == slots


def test_back_to_slots_clears_fixed(mstore: Store, msettings: Settings) -> None:
    ids = _queue(mstore, msettings, 2)
    services.queue_at(mstore, msettings, ids[1], "2026-12-10T09:00", NOW)
    pub = services.queue_at(mstore, msettings, ids[1], None, NOW)
    assert not pub.fixed
    assert pub.slot_at == SLOT1 + 2 * DAY  # конец плана: после 2.12


def test_past_and_taken_time_rejected(mstore: Store, msettings: Settings) -> None:
    ids = _queue(mstore, msettings, 2)
    with pytest.raises(ServiceError, match="прошлое"):
        services.queue_at(mstore, msettings, ids[1], "30.11.2026 10:00", NOW)
    with pytest.raises(ServiceError, match="уже стоит публикация"):
        services.queue_at(mstore, msettings, ids[2], "01.12.2026 18:00", NOW)  # слот Reel 1
    with pytest.raises(ServiceError, match="Не понял"):
        services.queue_at(mstore, msettings, ids[2], "завтра", NOW)


def test_move_also_fixes_time(mstore: Store, msettings: Settings) -> None:
    ids = _queue(mstore, msettings, 1)
    pub = services.queue_move(mstore, msettings, ids[1], "+2d", NOW)
    assert pub.fixed


def test_tz_change_replans_only_slot_rows(mstore: Store, msettings: Settings) -> None:
    ids = _queue(mstore, msettings, 2)
    services.queue_at(mstore, msettings, ids[2], "06.12.2026 12:00", NOW)
    replan_if_tz_changed(mstore, msettings, NOW)  # первый расчёт запоминает пояс
    assert replan_if_tz_changed(mstore, msettings, NOW) is None  # пояс тот же
    bkk = msettings.model_copy(update={"timezone": "Asia/Bangkok"})
    assert replan_if_tz_changed(mstore, bkk, NOW) == 1
    rows = _by_clip(mstore)
    assert rows[1].slot_at == datetime(2026, 12, 2, 11, 0, tzinfo=UTC)  # 1.12 18:00 BKK прошло
    assert rows[2].slot_at == datetime(2026, 12, 6, 9, 0, tzinfo=UTC)  # точное время МСК


def test_catch_up_does_not_shift_fixed(mstore: Store, msettings: Settings) -> None:
    ids = _queue(mstore, msettings, 3)
    fixed_at = datetime(2026, 12, 3, 7, 30, tzinfo=UTC)  # 3.12 10:30 МСК
    services.queue_at(mstore, msettings, ids[3], "03.12.2026 10:30", NOW)
    ig = FakeInstagram()
    log = JobLog(msettings.data_dir, name="publish.log")
    try:
        pub = Publisher(
            store=mstore,
            settings=msettings,
            ig_factory=lambda *_: ig,
            probe=good_probe,
            notify=lambda _t: None,
            log=log,
            sleep=lambda s: None,
        )
        back = datetime(2026, 12, 3, 6, 0, tzinfo=UTC)  # пропущены 1.12 и 2.12
        pub.run(back)
    finally:
        log.close()
    rows = _by_clip(mstore)
    assert rows[1].status == S.PUBLISHED and rows[1].caught_up
    assert rows[2].caught_up
    assert rows[3].slot_at == fixed_at and rows[3].fixed


def test_replan_skips_row_taken_by_scheduler(mstore: Store, msettings: Settings) -> None:
    # Строку взяли в работу между чтением и записью: её слот replan не трогает.
    ids = _queue(mstore, msettings, 1)
    pub = mstore.get_publication(ids[1])
    mstore.update_publication(pub.id, status=S.UPLOADING)
    assert not mstore.move_publication(pub.id, pub.slot_at + DAY, (S.QUEUED, S.PAUSED))
    assert mstore.get_publication(pub.id).slot_at == pub.slot_at


def test_tz_state_unwritable_replans_once(
    mstore: Store, msettings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    _queue(mstore, msettings, 1)
    replan_if_tz_changed(mstore, msettings, NOW)
    calls: list[int] = []
    real = publisher.replan

    def counting(store: Store, settings: Settings, now: datetime) -> int:
        calls.append(1)
        return real(store, settings, now)

    monkeypatch.setattr("reelsclipper.publisher.replan", counting)
    monkeypatch.setattr(Path, "write_text", lambda *a, **k: (_ for _ in ()).throw(OSError("ro")))
    bkk = msettings.model_copy(update={"timezone": "Asia/Bangkok"})
    assert replan_if_tz_changed(mstore, bkk, NOW) == 1
    assert replan_if_tz_changed(mstore, bkk, NOW) is None  # файл не записался, но повтора нет
    assert calls == [1]


def test_schedule_set_restores_env_when_replan_fails(
    mstore: Store, msettings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = tmp_path / ".env"
    env.write_text("REELSCLIPPER_PUBLISH_TIMES=18:00\n", encoding="utf-8")

    calls: list[str | None] = []

    def boom(store: Store, settings: Settings, now: datetime) -> int:
        calls.append(settings.schedule)
        if settings.schedule:
            raise RuntimeError("db locked")
        return 0

    monkeypatch.setattr("reelsclipper.publisher.replan", boom)
    slots = services.parse_slots(["пн 12:00"])
    with pytest.raises(RuntimeError):
        services.schedule_set(mstore, msettings, slots, NOW, env)
    assert env.read_text(encoding="utf-8") == "REELSCLIPPER_PUBLISH_TIMES=18:00\n"
    assert calls[-1] == msettings.schedule  # очередь разложена обратно по старым слотам
