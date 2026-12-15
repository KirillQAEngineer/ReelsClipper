"""Отправка опубликованного Reel в TikTok (спека #162, тикет #164)."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from reelsclipper import tiktok
from reelsclipper.adapters.tiktok import TikTokError
from reelsclipper.config import Settings
from reelsclipper.joblog import JobLog
from reelsclipper.models import IgAccount, IgAccountType, PublicationStatus, TtStatus
from reelsclipper.publisher import Publisher, queue_job
from reelsclipper.store import Store
from tests.fakes import FakeInstagram, FakeTikTok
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
        self.tt = FakeTikTok()
        self.notes: list[str] = []
        self.owner: list[tuple[str, str]] = []
        self.log = JobLog(settings.data_dir, name="publish.log")
        self.job = prepared_job(store, settings, (50,))

    def link(
        self, at: datetime | None = None, mode: str = "draft", privacy: str = "SELF_ONLY"
    ) -> None:
        assert self.account.id is not None
        self.store.set_account_tiktok(
            self.account.id, "OPEN1", "Мой TikTok", at or NOW - timedelta(days=1), mode, privacy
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
            tt_factory=lambda a: self.tt,
        )

    def queue(self) -> None:
        queue_job(self.store, self.settings, self.job, NOW)

    def run(self, now: datetime = SLOT + timedelta(minutes=1)) -> Any:
        return self.publisher().run(now)

    def post(self) -> Any:
        return self.store.get_tt_post(self.store.job_publications(self.job.id)[0].id)


@pytest.fixture
def env(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Iterator[Env]:
    s = settings.model_copy(update={"timezone": "Europe/Moscow", "publish_times": ["18:00"]})
    with Store(s.db_path) as store:
        e = Env(store, s)
        monkeypatch.setattr(
            "reelsclipper.publisher.owner_notify.dispatch",
            lambda st, se, event, text, **kw: e.owner.append((event, text)),
        )
        yield e
        e.log.close()


def test_draft_goes_to_inbox_and_owner_gets_caption(env: Env) -> None:
    env.link()
    env.queue()
    env.run()
    (pub,) = env.store.job_publications(env.job.id)
    assert pub.status == PublicationStatus.PUBLISHED
    (up,) = env.tt.uploads
    assert up["mode"] == "draft" and up.get("sent")
    post = env.post()
    assert post.status == TtStatus.SENT and post.publish_id == "v_pub~1" and post.sent_at
    assert any(e == "published" and "Описание клипа 1." in t for e, t in env.owner)


def test_direct_sends_caption_and_private_level(env: Env) -> None:
    env.link(mode="direct")
    env.queue()
    env.run()
    (up,) = env.tt.uploads
    assert up["mode"] == "direct" and up["privacy"] == "SELF_ONLY"
    assert "Описание клипа 1." in up["caption"]
    assert env.post().status == TtStatus.SENT
    assert not any(e == "published" and "Подпись" in t for e, t in env.owner)


def test_direct_unavailable_privacy_fails_before_upload(env: Env) -> None:
    env.link(mode="direct", privacy="PUBLIC_TO_EVERYONE")
    env.queue()
    env.run()
    post = env.post()
    assert post.status == TtStatus.FAILED and "недоступна" in post.error
    assert env.tt.uploads == []


def test_direct_long_reel_is_skipped(env: Env) -> None:
    env.tt.max_duration_s = 1
    env.link(mode="direct")
    env.queue()
    env.run()
    post = env.post()
    assert post.status == TtStatus.SKIPPED and "лимита автора" in post.error


def test_no_account_no_post(env: Env) -> None:
    env.queue()
    env.run()
    assert env.tt.uploads == [] and env.post() is None


def test_reel_published_before_linking_is_not_sent(env: Env) -> None:
    env.link(at=SLOT + timedelta(hours=1))
    env.queue()
    env.run()
    assert env.tt.uploads == [] and env.post() is None


def test_second_pass_does_not_duplicate(env: Env) -> None:
    env.link()
    env.queue()
    env.run()
    env.run(SLOT + timedelta(minutes=10))
    assert len(env.tt.uploads) == 1


def test_tiktok_failure_does_not_touch_instagram(env: Env) -> None:
    env.link()
    env.tt.fail = TikTokError("сеть", "net")
    env.queue()
    env.run()
    (pub,) = env.store.job_publications(env.job.id)
    assert pub.status == PublicationStatus.PUBLISHED and len(env.ig.media) == 1
    post = env.post()
    assert post.status == TtStatus.FAILED and "сеть" in post.error
    assert any("не ушёл в TikTok" in n and f"tt send {pub.id}" in n for n in env.notes)
    env.tt.fail = None
    env.run(SLOT + timedelta(minutes=10))  # без автоповторов
    assert env.post().status == TtStatus.FAILED and env.tt.uploads == []


def test_auth_failure_pauses_tiktok_of_account(env: Env) -> None:
    env.link()
    env.tt.fail = TikTokError("Доступ к TikTok отозван или истёк: войди заново (tt login)", "auth")
    env.queue()
    env.run()
    account = env.store.get_account(env.account.id)
    assert account.tt_problem and "войди заново" in account.tt_problem
    assert any(e == "token" for e, _ in env.owner)
    env.tt.fail = None
    (pub,) = env.store.job_publications(env.job.id)
    before = len(env.owner)
    tiktok.prepare_send(env.store, pub.id)
    env.publisher().run_tiktok(SLOT + timedelta(hours=1), only=pub.id)
    assert env.post().status == TtStatus.FAILED and env.tt.uploads == []
    assert not any(e == "token" for e, _ in env.owner[before:])


def test_changed_mode_is_not_sent_in_old_one(env: Env) -> None:
    env.link()
    env.queue()
    env.run()
    env.store.update_tt_post(env.post().id, status=TtStatus.PENDING, mode="direct")
    env.tt.uploads.clear()
    env.run(SLOT + timedelta(minutes=10))
    assert env.post().status == TtStatus.FAILED and "сменился" in env.post().error
    assert env.tt.uploads == []


def test_manual_resend_then_duplicate_guard(env: Env) -> None:
    env.link()
    env.tt.fail = TikTokError("сеть", "net")
    env.queue()
    env.run()
    (pub,) = env.store.job_publications(env.job.id)
    env.tt.fail = None
    tiktok.prepare_send(env.store, pub.id)
    env.publisher().run_tiktok(SLOT + timedelta(hours=1), only=pub.id)
    assert env.post().status == TtStatus.SENT and len(env.tt.uploads) == 1
    with pytest.raises(TikTokError, match="--again"):
        tiktok.prepare_send(env.store, pub.id)
    tiktok.prepare_send(env.store, pub.id, again=True)
    env.publisher().run_tiktok(SLOT + timedelta(hours=1), only=pub.id)
    assert len(env.tt.uploads) == 2


def test_interrupted_send_is_not_repeated_automatically(env: Env) -> None:
    env.link()
    env.queue()
    env.run()
    env.store.update_tt_post(env.post().id, status=TtStatus.SENDING)
    env.tt.uploads.clear()
    env.run(SLOT + timedelta(minutes=10))
    assert env.post().status == TtStatus.FAILED and "прервалась" in env.post().error
    assert env.tt.uploads == []


def test_daily_limit_is_checked_before_upload(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(__import__("reelsclipper.publisher", fromlist=["x"]).TT_DAILY, "draft", 0)
    env.link()
    env.queue()
    env.run()
    assert env.post().status == TtStatus.PENDING and env.tt.uploads == []
    assert sum("лимит" in n for n in env.notes) == 1
    env.run(SLOT + timedelta(minutes=10))
    assert sum("лимит" in n for n in env.notes) == 1  # в сутки одно сообщение
    monkeypatch.setitem(__import__("reelsclipper.publisher", fromlist=["x"]).TT_DAILY, "draft", 5)
    env.run(SLOT + timedelta(minutes=20))
    assert env.post().status == TtStatus.SENT and len(env.tt.uploads) == 1


def test_secrets_never_land_in_error_or_notification(env: Env) -> None:
    secret = "rft.superSecretRefreshToken1234"
    from reelsclipper.secrets import remember

    remember(secret)
    env.link()
    env.tt.fail = RuntimeError(f"refresh_token={secret} rejected")
    env.queue()
    env.run()
    assert secret not in env.post().error
    assert all(secret not in n for n in env.notes)


def test_prepare_send_rules(env: Env) -> None:
    env.queue()
    (pub,) = env.store.job_publications(env.job.id)
    with pytest.raises(TikTokError, match="не опубликован"):
        tiktok.prepare_send(env.store, pub.id)
    with pytest.raises(TikTokError, match="Нет публикации"):
        tiktok.prepare_send(env.store, 999)
    env.run()
    with pytest.raises(TikTokError, match="tt login"):
        tiktok.prepare_send(env.store, pub.id)
    env.link()
    assert tiktok.prepare_send(env.store, pub.id).status == TtStatus.PENDING


def test_set_mode_validates(env: Env) -> None:
    with pytest.raises(TikTokError, match="нет TikTok"):
        tiktok.set_mode(env.store, env.account, "direct")
    env.link()
    account = env.store.get_account(env.account.id)
    assert tiktok.set_mode(env.store, account, "direct", "PUBLIC_TO_EVERYONE").tt_mode == "direct"
    with pytest.raises(TikTokError, match="Режим"):
        tiktok.set_mode(env.store, account, "bogus")
    with pytest.raises(TikTokError, match="Приватность"):
        tiktok.set_mode(env.store, account, None, "bogus")


def test_unlink_clears_link(env: Env) -> None:
    env.link()
    account = env.store.get_account(env.account.id)
    assert tiktok.unlink(env.store, account) is True
    assert env.store.get_account(env.account.id).tt_open_id is None
    assert tiktok.unlink(env.store, env.store.get_account(env.account.id)) is False


def test_instagram_failure_creates_no_post(env: Env) -> None:
    env.link()
    env.queue()
    env.ig.quota_used = env.ig.quota_total
    env.run()
    assert env.post() is None and env.tt.uploads == []


def test_report_mentions_tiktok(env: Env) -> None:
    env.link()
    env.queue()
    env.run()
    text = (env.job.job_dir / "report.md").read_text(encoding="utf-8")
    assert "TikTok: в TikTok" in text


def test_health_row_and_report_bundle_flags(env: Env) -> None:
    from reelsclipper import health

    assert health.tiktok_health(env.store, env.account, NOW) is None
    env.link(mode="direct")
    account = env.store.get_account(env.account.id)
    row = health.tiktok_health(env.store, account, NOW)
    assert row["level"] == "ok" and row["mode"] == "direct" and row["privacy"] == "SELF_ONLY"
    assert row["quota"] == {"used": 0, "total": 15, "level": "ok"}
    env.store.set_tt_problem(env.account.id, "войди заново")
    account = env.store.get_account(env.account.id)
    assert health.tiktok_health(env.store, account, NOW)["level"] == "bad"


def test_status_poll_failure_after_upload_still_counts_as_sent(env: Env) -> None:
    def broken(publish_id: str, **kw: Any) -> str:
        raise TikTokError("сеть", "net")

    env.tt.wait_done = broken  # type: ignore[method-assign]
    env.link()
    env.queue()
    env.run()
    assert env.post().status == TtStatus.SENT and len(env.tt.uploads) == 1


def test_rejected_file_is_failure(env: Env) -> None:
    def rejected(publish_id: str, **kw: Any) -> str:
        raise TikTokError("TikTok отклонил видео: формат", "rejected")

    env.tt.wait_done = rejected  # type: ignore[method-assign]
    env.link()
    env.queue()
    env.run()
    assert env.post().status == TtStatus.FAILED
