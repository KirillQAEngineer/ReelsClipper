"""Автосторис (#116): сторис выходит вместе с Reel того же аккаунта на фейковом API."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from reelsclipper.config import Settings
from reelsclipper.errors import IgTransientError
from reelsclipper.joblog import JobLog
from reelsclipper.models import IgAccount, IgAccountType, StoryStatus
from reelsclipper.publisher import Publisher, queue_job
from reelsclipper.services import ServiceError
from reelsclipper.store import Store
from tests.fakes import FakeInstagram
from tests.publish_helpers import GOOD_PROBE, NOW, prepared_job

SLOT = datetime(2026, 12, 1, 15, 0, tzinfo=UTC)
SS = StoryStatus


class Env:
    def __init__(self, store: Store, settings: Settings) -> None:
        self.store, self.settings = store, settings
        self.account = store.upsert_account(
            IgAccount(
                ig_user_id="111",
                username="first",
                account_type=IgAccountType.BUSINESS,
                token_issued_at=NOW - timedelta(hours=1),
                token_expires_at=NOW + timedelta(days=60),
            )
        )
        self.ig = FakeInstagram(user_id="111")
        self.notes: list[str] = []
        self.cuts: list[float] = []
        self.duration = 30.0
        self.story_duration: float | None = None  # длина при втором ffprobe (в сторис)
        self.probes = 0
        self.log = JobLog(settings.data_dir, name="publish.log")

    def probe(self, path: Any) -> dict[str, Any]:
        self.probes += 1
        d = self.story_duration if self.probes > 1 and self.story_duration else self.duration
        return {**GOOD_PROBE, "format": {**GOOD_PROBE["format"], "duration": str(d)}}

    def cut(self, src: Path, dest: Path, seconds: float) -> None:
        self.cuts.append(seconds)
        dest.write_bytes(b"x")

    def run(self, now: datetime) -> Any:
        return Publisher(
            store=self.store,
            settings=self.settings,
            ig_factory=lambda a: self.ig,
            probe=self.probe,
            notify=self.notes.append,
            log=self.log,
            sleep=lambda s: None,
            cut=self.cut,
        ).run(now)

    def queue(self) -> None:
        queue_job(self.store, self.settings, prepared_job(self.store, self.settings, (50,)), NOW)


@pytest.fixture
def env(settings: Settings) -> Iterator[Env]:
    s = settings.model_copy(update={"timezone": "Europe/Moscow", "publish_times": ["18:00"]})
    with Store(s.db_path) as store:
        e = Env(store, s)
        yield e
        e.log.close()


def test_disabled_by_default_no_story(env: Env) -> None:
    env.queue()
    env.run(SLOT + timedelta(minutes=1))
    assert len(env.ig.media) == 1
    assert env.ig.stories == [] and env.store.list_stories() == []


def test_enabled_story_goes_out_with_reel(env: Env) -> None:
    env.store.set_stories_enabled(env.account.id, True)  # type: ignore[arg-type]
    env.queue()
    env.run(SLOT + timedelta(minutes=1))
    assert len(env.ig.media) == 1 and len(env.ig.stories) == 1
    (st,) = env.store.list_stories()
    assert st.status == SS.PUBLISHED and st.media_id
    assert env.store.count_stories(env.account.id) == 1  # type: ignore[arg-type]
    assert env.cuts == []  # 30 с укладываются в лимит


def test_story_not_duplicated_on_next_pass(env: Env) -> None:
    env.store.set_stories_enabled(env.account.id, True)  # type: ignore[arg-type]
    env.queue()
    env.run(SLOT + timedelta(minutes=1))
    env.run(SLOT + timedelta(minutes=10))
    assert len(env.ig.stories) == 1


def test_long_reel_is_cut_to_limit(env: Env) -> None:
    env.store.set_stories_enabled(env.account.id, True)  # type: ignore[arg-type]
    env.duration = 85.0
    env.queue()
    env.run(SLOT + timedelta(minutes=1))
    assert env.cuts == [59.5]
    assert len(env.ig.stories) == 1


def test_delay_setting_postpones_story(env: Env) -> None:
    env.settings = env.settings.model_copy(update={"story_delay_min": 180})
    env.store.set_stories_enabled(env.account.id, True)  # type: ignore[arg-type]
    env.queue()
    env.run(SLOT + timedelta(minutes=1))
    assert env.ig.stories == []
    env.run(SLOT + timedelta(hours=3, minutes=5))
    assert len(env.ig.stories) == 1


def test_transient_failure_retries_then_publishes(env: Env) -> None:
    env.store.set_stories_enabled(env.account.id, True)  # type: ignore[arg-type]
    env.queue()
    env.ig.fail["story_create"] = IgTransientError("сеть")
    env.run(SLOT + timedelta(minutes=1))
    (st,) = env.store.list_stories()
    assert st.status == SS.QUEUED and st.attempts == 1 and env.ig.stories == []
    env.run(SLOT + timedelta(minutes=20))
    assert env.store.list_stories()[0].status == SS.PUBLISHED


def test_failed_story_does_not_affect_reel(env: Env) -> None:
    env.store.set_stories_enabled(env.account.id, True)  # type: ignore[arg-type]
    env.story_duration = 2.0  # короче 3 с: сторис не пройдёт
    env.queue()
    env.run(SLOT + timedelta(minutes=1))
    assert len(env.ig.media) == 1
    assert env.store.list_stories()[0].status == SS.FAILED
    assert any("Сторис не вышла" in n for n in env.notes)


def test_disabling_skips_queued_story(env: Env) -> None:
    from reelsclipper import accounts

    env.settings = env.settings.model_copy(update={"story_delay_min": 180})
    env.store.set_stories_enabled(env.account.id, True)  # type: ignore[arg-type]
    env.queue()
    env.run(SLOT + timedelta(minutes=1))
    accounts.set_stories(env.store, env.account.id, False)  # type: ignore[arg-type]
    assert env.store.list_stories()[0].status == SS.SKIPPED
    env.run(SLOT + timedelta(hours=4))
    assert env.ig.stories == []


def test_unknown_account_toggle_errors(env: Env) -> None:
    from reelsclipper import accounts

    with pytest.raises(ServiceError):
        accounts.set_stories(env.store, 999, True)


def test_relogin_keeps_toggle(env: Env) -> None:
    env.store.set_stories_enabled(env.account.id, True)  # type: ignore[arg-type]
    env.store.upsert_account(env.account.model_copy(update={"stories_enabled": False}))
    assert env.store.get_account(env.account.id).stories_enabled  # type: ignore[union-attr]


def test_migration_adds_stories_column_to_old_db(tmp_path: Path) -> None:
    import sqlite3

    db = tmp_path / "old.db"
    with Store(db) as store:
        store.upsert_account(
            IgAccount(
                ig_user_id="1",
                username="a",
                account_type=IgAccountType.BUSINESS,
                token_issued_at=NOW,
                token_expires_at=NOW + timedelta(days=1),
            )
        )
    conn = sqlite3.connect(db)
    conn.executescript(
        "ALTER TABLE ig_accounts DROP COLUMN stories_enabled; DROP TABLE stories;"
        " PRAGMA user_version = 6;"
    )
    conn.close()
    with Store(db) as store:
        account = store.get_account()
        assert account is not None and account.stories_enabled is False
        assert store.list_stories() == []


def test_lost_publish_response_does_not_duplicate_story(env: Env) -> None:
    env.store.set_stories_enabled(env.account.id, True)  # type: ignore[arg-type]
    env.queue()
    env.ig.fail["story_publish"] = IgTransientError("таймаут после публикации")
    env.run(SLOT + timedelta(minutes=1))
    (st,) = env.store.list_stories()
    assert st.status == SS.PUBLISHING and st.container_id and st.attempts == 1
    # Сторис на самом деле вышла (ответ потерялся): повтор только сверяет статус.
    env.ig.containers[st.container_id]["status"] = "PUBLISHED"
    env.run(SLOT + timedelta(minutes=20))
    assert env.store.list_stories()[0].status == SS.PUBLISHED
    assert env.ig.stories == []  # второй сторис не создавали
    assert [c for c in env.ig.calls if c[0] == "story_create"] == [
        ("story_create", st.container_id)
    ]


def test_story_waits_when_daily_limit_used(env: Env) -> None:
    env.store.set_stories_enabled(env.account.id, True)  # type: ignore[arg-type]
    env.queue()
    env.run(SLOT + timedelta(minutes=1))
    assert len(env.ig.stories) == 1
    env.store.set_stories_enabled(env.account.id, True)  # type: ignore[arg-type]
    # Второй Reel: лимит занят полностью, сторис ждёт и не считается сбоем.
    env.queue()
    env.ig.quota_used = env.ig.quota_total - 1
    env.run(SLOT + timedelta(days=1, minutes=1))
    sts = env.store.list_stories()
    assert len(sts) == 2
    waiting = [s for s in sts if s.status == SS.QUEUED]
    assert waiting and waiting[0].attempts == 0 and waiting[0].next_attempt_at is not None
