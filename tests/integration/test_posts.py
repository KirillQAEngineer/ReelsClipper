"""Карусели и фото-сторис (этап 3, B3, #154): добавление, слоты, публикация на фейковом API."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from reelsclipper import posts
from reelsclipper.config import Settings
from reelsclipper.errors import IgTransientError
from reelsclipper.joblog import JobLog
from reelsclipper.models import IgAccount, IgAccountType, PostKind, PostStatus
from reelsclipper.publisher import Publisher, queue_job
from reelsclipper.store import Store
from tests.fakes import FakeInstagram
from tests.publish_helpers import GOOD_PROBE, NOW, prepared_job

SLOT = datetime(2026, 12, 1, 15, 0, tzinfo=UTC)  # 18:00 по Москве
PS = PostStatus


class FakeFfmpeg:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def fit_media(self, src: Path, dest: Path, **kw: Any) -> Path:
        self.calls.append({"src": src.name, **kw})
        dest.write_bytes(b"video")
        return dest


class Env:
    def __init__(self, store: Store, settings: Settings, tmp: Path) -> None:
        self.store, self.settings, self.tmp = store, settings, tmp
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
        self.ffmpeg = FakeFfmpeg()
        self.notes: list[str] = []
        self.video_s = 20.0
        self.log = JobLog(settings.data_dir, name="publish.log")

    def probe(self, path: Any) -> dict[str, Any]:
        return {**GOOD_PROBE, "format": {**GOOD_PROBE["format"], "duration": str(self.video_s)}}

    def files(self, *names: str) -> list[Path]:
        out = []
        for n in names:
            p = self.tmp / n
            p.write_bytes(b"data")
            out.append(p)
        return out

    def add(self, *names: str, kind: PostKind = PostKind.CAROUSEL, caption: str = "Привет") -> Any:
        return posts.add_post(
            self.store,
            self.settings,
            self.probe,
            account=self.account,
            kind=kind,
            files=self.files(*names),
            caption=caption,
            now=NOW,
        )

    def run(self, now: datetime) -> Any:
        return Publisher(
            store=self.store,
            settings=self.settings,
            ig_factory=lambda a: self.ig,
            probe=self.probe,
            notify=self.notes.append,
            log=self.log,
            sleep=lambda s: None,
            ffmpeg=self.ffmpeg,
        ).run(now)


@pytest.fixture
def env(settings: Settings, tmp_path: Path) -> Iterator[Env]:
    s = settings.model_copy(update={"timezone": "Europe/Moscow", "publish_times": ["18:00"]})
    src = tmp_path / "src"
    src.mkdir()
    with Store(s.db_path) as store:
        e = Env(store, s, src)
        yield e
        e.log.close()


# --- добавление -----------------------------------------------------------------------


def test_add_carousel_validates_item_count(env: Env) -> None:
    with pytest.raises(posts.PostError, match="от 2 до 10"):
        env.add("a.jpg")
    with pytest.raises(posts.PostError, match="от 2 до 10"):
        env.add(*[f"{i}.jpg" for i in range(11)])
    post = env.add("a.jpg", "b.mp4")
    assert [i.kind for i in post.items] == ["photo", "video"]
    assert post.status == PS.QUEUED
    assert (posts.post_dir(env.settings, post.id) / "item_0.jpg").exists()


def test_add_rejects_bad_files(env: Env) -> None:
    with pytest.raises(posts.PostError, match="нужен файл"):
        env.add("a.jpg", "b.txt")
    with pytest.raises(posts.PostError, match="файла нет"):
        posts.add_post(
            env.store,
            env.settings,
            env.probe,
            account=env.account,
            kind=PostKind.CAROUSEL,
            files=[env.tmp / "нет.jpg", env.tmp / "нет2.jpg"],
            caption="",
            now=NOW,
        )
    env.video_s = 90.0
    with pytest.raises(posts.PostError, match="от 3 до 60"):
        env.add("a.jpg", "b.mp4")
    assert env.store.list_posts() == []  # ничего не создано


def test_photo_story_is_single_photo(env: Env) -> None:
    with pytest.raises(posts.PostError, match="одно фото"):
        env.add("a.jpg", "b.jpg", kind=PostKind.PHOTO_STORY)
    with pytest.raises(posts.PostError, match=r"Свой ролик"):
        env.add("a.mp4", kind=PostKind.PHOTO_STORY)
    assert env.add("a.jpg", kind=PostKind.PHOTO_STORY).caption == ""


def test_caption_spintax_and_hashtags(env: Env) -> None:
    env.settings = env.settings.model_copy(update={"hashtags": ["кино"]})
    post = env.add("a.jpg", "b.jpg", caption="{Смотри|Глянь} это")
    assert post.caption in ("Смотри это\n\n#кино", "Глянь это\n\n#кино")
    with pytest.raises(posts.PostError, match="Описание"):
        env.add("a.jpg", "b.jpg", caption="{|x}")
    with pytest.raises(posts.PostError, match="2200"):
        env.add("a.jpg", "b.jpg", caption="я" * 2300)


def test_carousels_one_per_day_and_do_not_take_reel_slots(env: Env) -> None:
    first = env.add("a.jpg", "b.jpg")
    second = env.add("c.jpg", "d.jpg")
    assert second.slot_at - first.slot_at == timedelta(days=1)
    env.settings = env.settings.model_copy(update={"carousels_per_day": 2})
    # слот занят первой каруселью, второй в тот же день тот же слот не получит
    third = env.add("e.jpg", "f.jpg")
    assert third.slot_at not in (first.slot_at, second.slot_at)
    # Reel встаёт в свой слот независимо от каруселей
    queue_job(env.store, env.settings, prepared_job(env.store, env.settings, (50,)), NOW)
    (pub,) = env.store.list_publications()
    assert pub.slot_at == first.slot_at


# --- публикация -----------------------------------------------------------------------


def test_carousel_published_in_order(env: Env) -> None:
    post = env.add("a.jpg", "b.mp4", "c.png", caption="Три пункта")
    assert env.run(post.slot_at - timedelta(minutes=1)).published == []
    assert env.ig.media == []
    env.run(post.slot_at + timedelta(minutes=1))
    done = env.store.get_post(post.id)
    assert done.status == PS.PUBLISHED and done.media_id and done.permalink
    (media,) = env.ig.media
    assert media["caption"] == "Три пункта"
    assert len(media["children"]) == 3
    kinds = [c[0] for c in env.ig.calls if c[0] in ("item_create", "carousel_create")]
    assert kinds == ["item_create"] * 3 + ["carousel_create"]
    # фото стали видео 5 с, видео не режется, формат 4:5
    assert [c.get("photo_seconds") for c in env.ffmpeg.calls] == [5.0, None, 5.0]
    assert all((c["width"], c["height"]) == (1080, 1350) for c in env.ffmpeg.calls)
    assert any("опубликована" in n for n in env.notes)
    env.run(post.slot_at + timedelta(minutes=10))
    assert len(env.ig.media) == 1  # второй раз не выходит


def test_photo_story_published(env: Env) -> None:
    post = env.add("a.jpg", kind=PostKind.PHOTO_STORY)
    env.run(post.slot_at + timedelta(minutes=1))
    assert env.store.get_post(post.id).status == PS.PUBLISHED
    assert len(env.ig.stories) == 1 and env.ig.media == []
    assert env.ffmpeg.calls[0]["photo_seconds"] == 3.0
    assert (env.ffmpeg.calls[0]["width"], env.ffmpeg.calls[0]["height"]) == (1080, 1920)


def test_quota_full_keeps_post_queued(env: Env) -> None:
    env.ig.quota_used = env.ig.quota_total
    post = env.add("a.jpg", "b.jpg")
    env.run(post.slot_at + timedelta(minutes=1))
    got = env.store.get_post(post.id)
    assert got.status == PS.QUEUED and got.attempts == 0
    assert env.ig.media == []


def test_lost_publish_reply_does_not_duplicate(env: Env) -> None:
    post = env.add("a.jpg", "b.jpg")
    env.ig.fail["carousel_after_publish"] = IgTransientError("ответ потерян")
    env.run(post.slot_at + timedelta(minutes=1))
    mid = env.store.get_post(post.id)
    assert mid.status == PS.PUBLISHING and mid.container_id and len(env.ig.media) == 1
    env.run(post.slot_at + timedelta(minutes=6))
    assert env.store.get_post(post.id).status == PS.PUBLISHED
    assert len(env.ig.media) == 1  # контейнер сверен, второй пост не создан


def test_upload_failure_fails_post_without_touching_others(env: Env) -> None:
    bad = env.add("a.jpg", "b.jpg")
    good = env.add("c.jpg", "d.jpg", kind=PostKind.CAROUSEL)
    env.ig.fail["upload"] = IgTransientError("обрыв")
    env.run(bad.slot_at + timedelta(minutes=1))
    got = env.store.get_post(bad.id)
    assert got.status == PS.FAILED and got.error and got.container_id is None
    assert any("не вышла" in n for n in env.notes)
    assert env.store.get_post(good.id).status == PS.QUEUED
    # повтор ставит на ближайший свободный слот
    again = posts.retry(env.store, env.settings, bad.id, bad.slot_at + timedelta(minutes=2))
    assert again.status == PS.QUEUED and again.error is None and again.slot_at > bad.slot_at
    with pytest.raises(posts.PostError):
        posts.retry(env.store, env.settings, good.id, NOW)


def test_missing_ffmpeg_fails_clearly(env: Env) -> None:
    post = env.add("a.jpg", "b.jpg")
    pub = Publisher(
        store=env.store,
        settings=env.settings,
        ig_factory=lambda a: env.ig,
        probe=env.probe,
        notify=env.notes.append,
        log=env.log,
        sleep=lambda s: None,
    )
    pub.run(post.slot_at + timedelta(minutes=1))
    assert env.store.get_post(post.id).status == PS.FAILED


def test_publish_now_and_remove(env: Env) -> None:
    post = env.add("a.jpg", "b.jpg")
    moved = posts.publish_now(env.store, post.id, NOW)
    assert moved.slot_at == NOW
    posts.remove(env.store, env.settings, post.id)
    assert env.store.list_posts() == []
    assert not posts.post_dir(env.settings, post.id).exists()


def test_schema_upgrade_from_v12_keeps_data(settings: Settings) -> None:
    with Store(settings.db_path) as store:
        store._conn.executescript(
            "DROP TABLE post_items; DROP TABLE posts; PRAGMA user_version=12;"
        )
    with Store(settings.db_path) as store:
        assert store.list_posts() == []
        assert store._conn.execute("PRAGMA user_version").fetchone()[0] == 14


def test_exhausted_publish_retries_still_detect_published_post(env: Env) -> None:
    post = env.add("a.jpg", "b.jpg")
    env.ig.fail["carousel_after_publish"] = IgTransientError("ответ потерян")
    env.run(post.slot_at + timedelta(minutes=1))
    # дальше API отвечает на статус сбоем, пока попытки не кончатся
    for minute in (6, 11):
        env.ig.fail["status"] = IgTransientError("сеть")
        env.run(post.slot_at + timedelta(minutes=minute))
    got = env.store.get_post(post.id)
    assert got.status == PS.PUBLISHED  # контейнер сверен перед «ошибкой»
    assert len(env.ig.media) == 1
