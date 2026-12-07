"""Отправка опубликованного Reel в канал Telegram (issue #109, тикет 2/4)."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from reelsclipper import telegram
from reelsclipper.adapters.telegram import TelegramError
from reelsclipper.config import Settings
from reelsclipper.joblog import JobLog
from reelsclipper.models import IgAccount, IgAccountType, PublicationStatus, TgStatus
from reelsclipper.publisher import Publisher, queue_job
from reelsclipper.store import Store
from tests.fakes import FakeInstagram, FakeTelegram
from tests.publish_helpers import GOOD_PROBE, NOW, prepared_job

SLOT = datetime(2026, 12, 1, 15, 0, tzinfo=UTC)
TOKEN = "123456789:AAH_fakeTokenForTestsOnly_1234567890"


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
        self.tg = FakeTelegram()
        self.notes: list[str] = []
        self.log = JobLog(settings.data_dir, name="publish.log")
        self.job = prepared_job(store, settings, (50,))

    def link(self, at: datetime | None = None) -> None:
        assert self.account.id is not None
        self.store.set_account_telegram(
            self.account.id, "-1001", "Кино", at or NOW - timedelta(days=1)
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
        )

    def queue(self) -> None:
        queue_job(self.store, self.settings, self.job, NOW)

    def run(self, now: datetime = SLOT + timedelta(minutes=1)) -> Any:
        return self.publisher().run(now)

    def post(self) -> Any:
        return self.store.get_tg_post(self.store.job_publications(self.job.id)[0].id)


@pytest.fixture
def env(settings: Settings) -> Iterator[Env]:
    s = settings.model_copy(update={"timezone": "Europe/Moscow", "publish_times": ["18:00"]})
    with Store(s.db_path) as store:
        e = Env(store, s)
        yield e
        e.log.close()


def test_reel_goes_to_linked_channel_after_instagram(env: Env) -> None:
    env.link()
    env.queue()
    env.run()
    (pub,) = env.store.job_publications(env.job.id)
    assert pub.status == PublicationStatus.PUBLISHED and pub.permalink
    (sent,) = env.tg.sent
    assert sent["chat_id"] == "-1001"
    assert str(sent["video"]).endswith(".mp4") and str(sent["thumb"]).endswith("cover_01.jpg")
    assert "Описание клипа 1." in sent["caption"] and pub.permalink in sent["caption"]
    post = env.post()
    assert post.status == TgStatus.SENT and post.message_id == sent["id"] and post.sent_at


def test_no_channel_no_post(env: Env) -> None:
    env.queue()
    env.run()
    assert env.tg.sent == [] and env.post() is None


def test_reel_published_before_linking_is_not_sent(env: Env) -> None:
    env.link(at=SLOT + timedelta(hours=1))
    env.queue()
    env.run()
    assert env.tg.sent == [] and env.post() is None


def test_second_pass_does_not_duplicate(env: Env) -> None:
    env.link()
    env.queue()
    env.run()
    env.run(SLOT + timedelta(minutes=10))
    assert len(env.tg.sent) == 1


def test_telegram_failure_does_not_touch_instagram(env: Env) -> None:
    env.link()
    env.tg.fail = TelegramError("У бота нет доступа к каналу: сделай его админом", "rights")
    env.queue()
    env.run()
    (pub,) = env.store.job_publications(env.job.id)
    assert pub.status == PublicationStatus.PUBLISHED and len(env.ig.media) == 1
    post = env.post()
    assert post.status == TgStatus.FAILED and "админом" in post.error
    assert any("не ушёл в Telegram" in n and f"tg send {pub.id}" in n for n in env.notes)
    env.run(SLOT + timedelta(minutes=10))  # без автоповторов
    assert env.post().status == TgStatus.FAILED and env.tg.sent == []


def test_manual_resend_after_failure_then_duplicate_guard(env: Env) -> None:
    env.link()
    env.tg.fail = TelegramError("сеть", "net")
    env.queue()
    env.run()
    (pub,) = env.store.job_publications(env.job.id)
    env.tg.fail = None
    telegram.prepare_send(env.store, pub.id)
    env.publisher().run_telegram(SLOT + timedelta(hours=1), only=pub.id)
    assert env.post().status == TgStatus.SENT and len(env.tg.sent) == 1
    with pytest.raises(TelegramError, match="--again"):
        telegram.prepare_send(env.store, pub.id)
    telegram.prepare_send(env.store, pub.id, again=True)
    env.publisher().run_telegram(SLOT + timedelta(hours=1), only=pub.id)
    assert len(env.tg.sent) == 2


def test_interrupted_send_is_not_repeated_automatically(env: Env) -> None:
    env.link()
    env.queue()
    env.run()
    post = env.post()
    env.store.update_tg_post(post.id, status=TgStatus.SENDING)
    env.tg.sent.clear()
    env.run(SLOT + timedelta(minutes=10))
    assert env.post().status == TgStatus.FAILED and "прервалась" in env.post().error
    assert env.tg.sent == []


def test_pending_post_is_delivered_on_next_pass(env: Env) -> None:
    env.link()
    env.queue()
    env.run()
    (pub,) = env.store.job_publications(env.job.id)
    env.store.update_tg_post(env.post().id, status=TgStatus.PENDING)
    env.run(SLOT + timedelta(minutes=10))
    assert env.post().status == TgStatus.SENT and len(env.tg.sent) == 2
    assert pub.id


def test_token_never_lands_in_error_or_notification(env: Env) -> None:
    env.link()
    env.tg.fail = RuntimeError(f"POST https://api.telegram.org/bot{TOKEN}/sendVideo failed")
    env.queue()
    env.run()
    assert TOKEN not in env.post().error
    assert all(TOKEN not in n for n in env.notes)


def test_instagram_failure_creates_no_post(env: Env) -> None:
    env.link()
    env.queue()
    env.ig.quota_used = env.ig.quota_total
    env.run()
    assert env.post() is None and env.tg.sent == []


def test_prepare_send_rules(env: Env) -> None:
    env.queue()
    (pub,) = env.store.job_publications(env.job.id)
    with pytest.raises(TelegramError, match="не опубликован"):
        telegram.prepare_send(env.store, pub.id)
    with pytest.raises(TelegramError, match="Нет публикации"):
        telegram.prepare_send(env.store, 999)
    env.run()
    with pytest.raises(TelegramError, match="tg link"):
        telegram.prepare_send(env.store, pub.id)
    env.link()
    assert telegram.prepare_send(env.store, pub.id).status == TgStatus.PENDING


def _big_reel(env: Env) -> Any:
    from reelsclipper.models import PublishAsset
    from reelsclipper.stages import read_json

    asset = PublishAsset.model_validate(read_json(env.job.job_dir / "publish" / "clip_01.json"))
    reel = env.job.job_dir / asset.file
    with reel.open("wb") as f:
        f.truncate(60 * 1024 * 1024)
    return reel


def _publisher_with(env: Env, compress: Any) -> Publisher:
    pub = env.publisher()
    pub.tg_compress = compress
    return pub


def test_big_reel_is_compressed_and_cached(env: Env) -> None:
    env.link()
    reel = _big_reel(env)
    calls: list[tuple[float, int]] = []

    def compress(src: Any, dest: Any, secs: float, size: int) -> None:
        calls.append((secs, size))
        dest.write_bytes(b"s" * 1000)

    env.queue()
    _publisher_with(env, compress).run(SLOT + timedelta(minutes=1))
    (sent,) = env.tg.sent
    assert sent["video"].name == f"tg_{reel.name}" and calls == [(5.0, 48 * 1024 * 1024)]
    assert env.post().status == TgStatus.SENT and env.post().error is None
    (pub,) = env.store.job_publications(env.job.id)
    env.store.update_tg_post(env.post().id, status=TgStatus.PENDING)
    _publisher_with(env, compress).run_telegram(SLOT + timedelta(hours=1), only=pub.id)
    assert len(calls) == 1 and len(env.tg.sent) == 2  # копия взята из кеша


def test_stale_cached_copy_is_rebuilt(env: Env) -> None:
    import os

    env.link()
    reel = _big_reel(env)
    old = reel.with_name(f"tg_{reel.name}")
    old.write_bytes(b"old")
    os.utime(old, (1, 1))  # старше Reel
    calls: list[int] = []

    def compress(src: Any, dest: Any, secs: float, size: int) -> None:
        calls.append(1)
        dest.write_bytes(b"new")

    env.queue()
    _publisher_with(env, compress).run(SLOT + timedelta(minutes=1))
    assert calls == [1] and old.read_bytes() == b"new"
    assert not list(env.job.job_dir.glob("publish/*.part.mp4"))


def test_big_reel_without_compressor_sends_cover_with_note(env: Env) -> None:
    env.link()
    _big_reel(env)
    cover = env.job.job_dir / "publish" / "cover_01.jpg"
    cover.write_bytes(b"jpg")
    env.queue()
    env.run()
    (sent,) = env.tg.sent
    assert sent["photo"] == cover and "Instagram:" in sent["caption"]
    post = env.post()
    assert post.status == TgStatus.SENT and "больше лимита" in post.error
    assert any("пост без видео" in n for n in env.notes)


def test_compression_failure_falls_back_to_cover(env: Env) -> None:
    env.link()
    _big_reel(env)
    (env.job.job_dir / "publish" / "cover_01.jpg").write_bytes(b"jpg")

    def boom(src: Any, dest: Any, secs: float, size: int) -> None:
        dest.write_bytes(b"partial")
        raise RuntimeError("ffmpeg упал")

    env.queue()
    _publisher_with(env, boom).run(SLOT + timedelta(minutes=1))
    assert "photo" in env.tg.sent[0] and "ffmpeg упал" in env.post().error
    assert not list(env.job.job_dir.glob("publish/tg_*"))


def test_still_too_big_after_compression_falls_back(env: Env) -> None:
    env.link()
    _big_reel(env)

    def not_small(src: Any, dest: Any, secs: float, size: int) -> None:
        with dest.open("wb") as f:
            f.truncate(55 * 1024 * 1024)

    env.queue()
    _publisher_with(env, not_small).run(SLOT + timedelta(minutes=1))
    assert "всё ещё больше" in env.post().error and not list(env.job.job_dir.glob("publish/tg_*"))


def test_big_reel_without_cover_sends_text(env: Env) -> None:
    env.link()
    _big_reel(env)
    env.queue()
    env.run()
    assert "text" in env.tg.sent[0] and "Instagram:" in env.tg.sent[0]["text"]


def test_report_md_shows_telegram_but_json_schema_untouched(env: Env) -> None:
    import json

    from reelsclipper.stages.report import tg_by_clip

    env.link()
    env.queue()
    env.run()
    job = env.store.get_job(env.job.id)
    md = (job.job_dir / "report.md").read_text(encoding="utf-8")
    assert "Telegram: отправлен в канал" in md
    publication = json.loads((job.job_dir / "report.json").read_text("utf-8"))["clips"][0][
        "publication"
    ]
    assert "telegram" not in publication  # схема report.json (архив 001) не расширяется
    pubs = env.store.job_publications(job.id)
    assert tg_by_clip(env.store, pubs) == {1: "sent"}
