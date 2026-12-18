"""Прогрев аккаунта (#184): норма Reels в сутки и перенос лишних на фейковом Instagram."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest

from reelsclipper import warmup
from reelsclipper.config import Settings
from reelsclipper.joblog import JobLog
from reelsclipper.models import PostKind, PostStatus, PublicationStatus
from reelsclipper.publisher import Publisher, queue_job
from reelsclipper.secrets import set_token
from reelsclipper.store import Store
from tests.fakes import FakeInstagram
from tests.publish_helpers import NOW, SECRET_TOKEN, connect, good_probe, prepared_job

S = PublicationStatus
SLOT1 = datetime(2026, 12, 1, 15, 0, tzinfo=UTC)  # 18:00 МСК
SLOT2 = SLOT1 + timedelta(hours=1)  # 19:00 МСК
DAY = timedelta(days=1)


@pytest.fixture
def psettings(settings: Settings) -> Settings:
    return settings.model_copy(
        update={"timezone": "Europe/Moscow", "publish_times": ["18:00", "19:00"]}
    )


class World:
    def __init__(self, store: Store, settings: Settings) -> None:
        self.store, self.settings = store, settings
        self.ig = FakeInstagram()
        self.notes: list[str] = []
        self.log = JobLog(settings.data_dir, name="publish.log")

    def run(self, now: datetime, only: int | None = None) -> Any:
        return Publisher(
            store=self.store,
            settings=self.settings,
            ig_factory=lambda *_: self.ig,
            probe=good_probe,
            notify=self.notes.append,
            log=self.log,
            sleep=lambda s: None,
        ).run(now, only=only)


@pytest.fixture
def world(psettings: Settings) -> Iterator[World]:
    with Store(psettings.db_path) as store:
        w = World(store, psettings)
        connect(store)
        set_token(SECRET_TOKEN)
        yield w
        w.log.close()


def _queue(world: World, scores: tuple[int, ...] = (90, 80, 70)) -> None:
    queue_job(world.store, world.settings, prepared_job(world.store, world.settings, scores), NOW)


def _start(world: World, **kw: int) -> None:
    acc = world.store.get_account()
    assert acc is not None and acc.id is not None
    warmup.start_plan(
        world.store,
        acc.id,
        start=kw.get("start", 1),
        target=kw.get("target", 1),
        days=kw.get("days", 7),
        today=date(2026, 12, 1),
    )


def test_cap_ramps_linearly_and_holds_target() -> None:
    plan = warmup.Plan(date(2026, 12, 1), 5, 1, 5)
    caps = [warmup.cap_for(plan, date(2026, 12, 1) + timedelta(days=i)) for i in range(7)]
    assert caps == [1, 2, 3, 4, 5, 5, 5]
    assert warmup.cap_for(plan, date(2026, 11, 20)) == 1
    one = warmup.Plan(date(2026, 12, 1), 1, 2, 4)
    assert warmup.cap_for(one, date(2026, 12, 1)) == 4


@pytest.mark.parametrize(
    ("start", "target", "days"), [(0, 3, 7), (3, 2, 7), (1, 26, 7), (1, 3, 0), (1, 3, 91)]
)
def test_validate_rejects_unsafe_plans(start: int, target: int, days: int) -> None:
    with pytest.raises(warmup.WarmupError):
        warmup.validate(start, target, days)


def test_without_plan_both_slots_publish(world: World) -> None:
    _queue(world)
    assert len(world.run(SLOT1 + timedelta(minutes=2)).published) == 1
    assert len(world.run(SLOT2 + timedelta(minutes=2)).published) == 1


def test_over_cap_reel_moves_to_next_day(world: World) -> None:
    _queue(world)
    _start(world, start=1, target=1)
    assert len(world.run(SLOT1 + timedelta(minutes=2)).published) == 1
    result = world.run(SLOT2 + timedelta(minutes=2))
    assert result.published == [] and len(result.postponed) == 1
    rows = {p.status: p for p in world.store.list_publications()}
    assert S.PUBLISHED in rows
    queued = [p for p in world.store.list_publications() if p.status == S.QUEUED]
    assert all(p.slot_at > SLOT2 for p in queued)
    assert any("Прогрев" in n for n in world.notes)
    # В тот же день повторный проход ничего не публикует.
    assert world.run(SLOT2 + timedelta(minutes=30)).published == []
    # Следующий день: норма снова 1.
    assert len(world.run(SLOT1 + DAY + timedelta(hours=2)).published) == 1


def test_publish_now_ignores_cap(world: World) -> None:
    _queue(world)
    _start(world, start=1, target=1)
    world.run(SLOT1 + timedelta(minutes=2))
    world.run(SLOT2 + timedelta(minutes=2))
    left = [p for p in world.store.list_publications() if p.status == S.QUEUED]
    assert left
    now = SLOT2 + timedelta(minutes=5)
    world.store.update_publication(left[0].id, slot_at=now)  # так «Сейчас» двигает слот
    res = world.run(now, only=left[0].id)
    assert res.published == [left[0].id]


def test_status_reports_today_and_week(world: World) -> None:
    _queue(world)
    _start(world, start=1, target=3, days=3)
    acc = world.store.get_account()
    assert acc is not None and acc.id is not None
    pubs = world.store.list_publications()
    st = warmup.status(world.store, acc.id, pubs, SLOT1, world.settings.tz)
    assert st is not None
    assert st["cap_today"] == 1 and st["days"] == 3 and not st["finished"]
    assert [d["cap"] for d in st["next_days"]][:3] == [1, 2, 3]
    assert warmup.stop_plan(world.store, acc.id) is True
    assert warmup.status(world.store, acc.id, pubs, SLOT1, world.settings.tz) is None


def test_carousel_counts_toward_daily_cap(world: World) -> None:
    """#195: опубликованная карусель занимает норму дня, Reel переезжает на завтра."""
    _queue(world)
    _start(world, start=1, target=1)
    acc = world.store.get_account()
    assert acc is not None and acc.id is not None
    post = world.store.add_post(acc.id, PostKind.CAROUSEL, "", SLOT1, [("a.mp4", "video", 5.0)])
    world.store.update_post(post.id, status=PostStatus.PUBLISHED, published_at=SLOT1)
    result = world.run(SLOT1 + timedelta(minutes=2))
    assert result.published == [] and len(result.postponed) == 1
    st = warmup.status(
        world.store, acc.id, world.store.list_publications(), SLOT1, world.settings.tz
    )
    assert st is not None and st["used_today"] >= 1
