"""Отправка опубликованного Reel на YouTube как Short (спека #140, тикет #143)."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from reelsclipper import youtube
from reelsclipper.adapters.youtube import YouTubeError
from reelsclipper.config import Settings
from reelsclipper.joblog import JobLog
from reelsclipper.models import IgAccount, IgAccountType, PublicationStatus, YtStatus
from reelsclipper.publisher import Publisher, queue_job
from reelsclipper.store import Store
from tests.fakes import FakeInstagram, FakeTelegram, FakeYouTube
from tests.publish_helpers import GOOD_PROBE, NOW, prepared_job

SLOT = datetime(2026, 12, 1, 15, 0, tzinfo=UTC)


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
        self.yt = FakeYouTube()
        self.tg = FakeTelegram()
        self.notes: list[str] = []
        self.log = JobLog(settings.data_dir, name="publish.log")
        self.job = prepared_job(store, settings, (50,))

    def link(self, at: datetime | None = None, privacy: str = "public") -> None:
        assert self.account.id is not None
        self.store.set_account_youtube(
            self.account.id, "UC1", "Мой канал", at or NOW - timedelta(days=1), privacy
        )

    def publisher(self) -> Publisher:
        return Publisher(
            store=self.store,
            settings=self.settings,
            ig_factory=lambda a: self.ig,
            probe=lambda p: GOOD_PROBE,
            notify=self.notes.append,
            log=self.log,
            sleep=lambda s: None,
            tg_factory=lambda: self.tg,
            yt_factory=lambda a: self.yt,
        )

    def queue(self) -> None:
        queue_job(self.store, self.settings, self.job, NOW)

    def run(self, now: datetime = SLOT + timedelta(minutes=1)) -> Any:
        return self.publisher().run(now)

    def post(self) -> Any:
        return self.store.get_yt_post(self.store.job_publications(self.job.id)[0].id)


@pytest.fixture
def env(settings: Settings) -> Iterator[Env]:
    s = settings.model_copy(update={"timezone": "Europe/Moscow", "publish_times": ["18:00"]})
    with Store(s.db_path) as store:
        e = Env(store, s)
        yield e
        e.log.close()


def test_short_goes_to_channel_after_instagram(env: Env) -> None:
    env.link(privacy="unlisted")
    env.queue()
    env.run()
    (pub,) = env.store.job_publications(env.job.id)
    assert pub.status == PublicationStatus.PUBLISHED
    (up,) = env.yt.uploads
    assert up["title"] == "Хук номер 1 #Shorts"
    assert "Описание клипа 1." in up["description"]
    assert up["privacy"] == "unlisted" and up["category"] == "24"
    post = env.post()
    assert post.status == YtStatus.SENT and post.video_id == "VID1" and post.sent_at


def test_no_channel_no_post(env: Env) -> None:
    env.queue()
    env.run()
    assert env.yt.uploads == [] and env.post() is None


def test_reel_published_before_linking_is_not_sent(env: Env) -> None:
    env.link(at=SLOT + timedelta(hours=1))
    env.queue()
    env.run()
    assert env.yt.uploads == [] and env.post() is None


def test_second_pass_does_not_duplicate(env: Env) -> None:
    env.link()
    env.queue()
    env.run()
    env.run(SLOT + timedelta(minutes=10))
    assert len(env.yt.uploads) == 1


def test_youtube_failure_does_not_touch_instagram_or_telegram(env: Env) -> None:
    env.link()
    env.yt.fail = YouTubeError("сеть", "net")
    env.queue()
    env.run()
    (pub,) = env.store.job_publications(env.job.id)
    assert pub.status == PublicationStatus.PUBLISHED and len(env.ig.media) == 1
    post = env.post()
    assert post.status == YtStatus.FAILED and "сеть" in post.error
    assert any("не ушёл на YouTube" in n and f"yt send {pub.id}" in n for n in env.notes)
    env.run(SLOT + timedelta(minutes=10))  # без автоповторов
    assert env.post().status == YtStatus.FAILED and env.yt.uploads == []


def test_auth_failure_pauses_youtube_of_account(env: Env) -> None:
    env.link()
    env.yt.fail = YouTubeError("Доступ к YouTube отозван: войди заново (yt login)", "auth")
    env.queue()
    env.run()
    account = env.store.get_account(env.account.id)
    assert account.yt_problem and "войди заново" in account.yt_problem
    # пока проблема не снята, новые отправки не стартуют
    env.yt.fail = None
    (pub,) = env.store.job_publications(env.job.id)
    notes = len(env.notes)
    youtube.prepare_send(env.store, pub.id)
    env.publisher().run_youtube(SLOT + timedelta(hours=1), only=pub.id)
    assert env.post().status == YtStatus.FAILED and env.yt.uploads == []
    assert not any(n.startswith("YouTube @") for n in env.notes[notes:])  # без повторов token


def test_changed_channel_is_not_sent_to_new_one(env: Env) -> None:
    env.link()
    env.queue()
    env.run()
    env.store.update_yt_post(env.post().id, status=YtStatus.PENDING, channel_id="OLD")
    env.yt.uploads.clear()
    env.run(SLOT + timedelta(minutes=10))
    assert env.post().status == YtStatus.FAILED and "сменился" in env.post().error
    assert env.yt.uploads == []


def test_manual_resend_after_failure_then_duplicate_guard(env: Env) -> None:
    env.link()
    env.yt.fail = YouTubeError("сеть", "net")
    env.queue()
    env.run()
    (pub,) = env.store.job_publications(env.job.id)
    env.yt.fail = None
    youtube.prepare_send(env.store, pub.id)
    env.publisher().run_youtube(SLOT + timedelta(hours=1), only=pub.id)
    assert env.post().status == YtStatus.SENT and len(env.yt.uploads) == 1
    with pytest.raises(YouTubeError, match="--again"):
        youtube.prepare_send(env.store, pub.id)
    youtube.prepare_send(env.store, pub.id, again=True)
    env.publisher().run_youtube(SLOT + timedelta(hours=1), only=pub.id)
    assert len(env.yt.uploads) == 2


def test_interrupted_send_is_not_repeated_automatically(env: Env) -> None:
    env.link()
    env.queue()
    env.run()
    env.store.update_yt_post(env.post().id, status=YtStatus.SENDING)
    env.yt.uploads.clear()
    env.run(SLOT + timedelta(minutes=10))
    assert env.post().status == YtStatus.FAILED and "прервалась" in env.post().error
    assert env.yt.uploads == []


def test_long_reel_is_skipped_with_reason(env: Env) -> None:
    from reelsclipper.stages import atomic_write_json
    from reelsclipper.stages.prepare import asset_path, load_asset

    asset = load_asset(env.job, 1)
    atomic_write_json(asset_path(env.job, 1), asset.model_copy(update={"duration_s": 200.0}))
    env.link()
    env.queue()
    env.run()
    post = env.post()
    assert post.status == YtStatus.SKIPPED and "3 минут" in post.error
    assert env.yt.uploads == []


def test_daily_limit_is_checked_before_upload(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("reelsclipper.publisher.DAILY_UPLOADS", 0)
    env.link()
    env.queue()
    env.run()
    assert env.post().status == YtStatus.PENDING and env.yt.uploads == []
    assert sum("лимит" in n for n in env.notes) == 1
    env.run(SLOT + timedelta(minutes=10))
    assert sum("лимит" in n for n in env.notes) == 1  # в сутки одно сообщение
    monkeypatch.setattr("reelsclipper.publisher.DAILY_UPLOADS", 100)
    env.run(SLOT + timedelta(minutes=20))  # лимит освободился: уходит сам
    assert env.post().status == YtStatus.SENT and len(env.yt.uploads) == 1


def test_secrets_never_land_in_error_or_notification(env: Env) -> None:
    secret = "1//superSecretRefreshToken1234"
    from reelsclipper.secrets import remember

    remember(secret)
    env.link()
    env.yt.fail = RuntimeError(f"refresh_token={secret} rejected")
    env.queue()
    env.run()
    assert secret not in env.post().error
    assert all(secret not in n for n in env.notes)


def test_prepare_send_rules(env: Env) -> None:
    env.queue()
    (pub,) = env.store.job_publications(env.job.id)
    with pytest.raises(YouTubeError, match="не опубликован"):
        youtube.prepare_send(env.store, pub.id)
    with pytest.raises(YouTubeError, match="Нет публикации"):
        youtube.prepare_send(env.store, 999)
    env.run()
    with pytest.raises(YouTubeError, match="yt login"):
        youtube.prepare_send(env.store, pub.id)
    env.link()
    assert youtube.prepare_send(env.store, pub.id).status == YtStatus.PENDING


def test_instagram_failure_creates_no_post(env: Env) -> None:
    env.link()
    env.queue()
    env.ig.quota_used = env.ig.quota_total
    env.run()
    assert env.post() is None and env.yt.uploads == []


def test_report_mentions_youtube(env: Env) -> None:
    env.link()
    env.queue()
    env.run()
    text = (env.job.job_dir / "report.md").read_text(encoding="utf-8")
    assert "YouTube: на YouTube" in text
