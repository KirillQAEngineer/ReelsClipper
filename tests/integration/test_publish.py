"""Публикация по расписанию с фейковым Instagram и фиктивными часами (US2, SC-003)."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from reelsclipper.config import Settings
from reelsclipper.errors import IgAuthError, IgError, IgQuotaError, IgTransientError
from reelsclipper.joblog import JobLog
from reelsclipper.models import IgAccountStatus, JobReport, PublicationStatus
from reelsclipper.publisher import Publisher, publish_lock, queue_job, resume_queue
from reelsclipper.secrets import set_token
from reelsclipper.store import Store
from tests.fakes import IG_FAIL_POINTS, FakeInstagram
from tests.publish_helpers import NOW, SECRET_TOKEN, connect, good_probe, prepared_job

S = PublicationStatus
SLOT1 = datetime(2026, 12, 1, 15, 0, tzinfo=UTC)  # 18:00 МСК
DAY = timedelta(days=1)


@pytest.fixture
def psettings(settings: Settings) -> Settings:
    return settings.model_copy(update={"timezone": "Europe/Moscow", "publish_times": ["18:00"]})


@pytest.fixture
def pstore(psettings: Settings) -> Iterator[Store]:
    with Store(psettings.db_path) as s:
        yield s


class World:
    def __init__(self, store: Store, settings: Settings) -> None:
        self.store = store
        self.settings = settings
        self.ig = FakeInstagram()
        self.notes: list[str] = []
        self.log = JobLog(settings.data_dir, name="publish.log")

    def publisher(self) -> Publisher:
        return Publisher(
            store=self.store,
            settings=self.settings,
            ig_factory=lambda *_: self.ig,
            probe=good_probe,
            notify=self.notes.append,
            log=self.log,
            sleep=lambda s: None,
        )

    def run(self, now: datetime, only: int | None = None) -> Any:
        return self.publisher().run(now, only=only)

    def pubs(self) -> list[Any]:
        return self.store.list_publications()


@pytest.fixture
def world(pstore: Store, psettings: Settings) -> Iterator[World]:
    w = World(pstore, psettings)
    connect(pstore)
    set_token(SECRET_TOKEN)
    yield w
    w.log.close()


def _queue(world: World, scores: tuple[int, ...] = (50, 90, 70)) -> Any:
    job = prepared_job(world.store, world.settings, scores)
    queue_job(world.store, world.settings, job, NOW)
    return job


def test_queue_add_orders_by_score_into_daily_slots(world: World) -> None:
    job = _queue(world)
    plan = [(p.clip_index, p.slot_at) for p in world.pubs()]
    assert plan == [(2, SLOT1), (3, SLOT1 + DAY), (1, SLOT1 + 2 * DAY)]
    assert queue_job(world.store, world.settings, job, NOW) == []  # повтор не добавляет
    job2 = prepared_job(world.store, world.settings, (10, 20, 30))
    queue_job(world.store, world.settings, job2, NOW)
    slots = [p.slot_at for p in world.pubs()]
    assert len(slots) == len(set(slots)) == 6  # общая очередь без удвоения слотов
    assert min(p.slot_at for p in world.store.job_publications(job2.id)) == SLOT1 + 3 * DAY


def test_publishes_only_when_slot_comes(world: World) -> None:
    job = _queue(world)
    assert world.run(NOW).published == []
    # до слота ничего не публикует; ходит только ежесуточная проверка токена (#134)
    assert [c for c in world.ig.calls if c[0] != "limit"] == []

    result = world.run(SLOT1 + timedelta(minutes=2))
    assert len(result.published) == 1
    pub = world.store.get_publication(result.published[0])
    assert pub.status == S.PUBLISHED and pub.clip_index == 2
    assert pub.permalink and pub.permalink.startswith("https://www.instagram.com/reel/")
    container = world.ig.containers[pub.container_id or ""]
    assert container["caption"] == "Описание клипа 2.\n\n#reels"
    assert container["thumb_offset_ms"] == 1000
    assert world.notes == [f"Reel опубликован: «Хук номер 2». {pub.permalink}"]

    report = JobReport.model_validate_json(
        (job.job_dir / "report.json").read_text(encoding="utf-8"),
        context={"settings": world.settings},
    )
    clip2 = next(c for c in report.clips if c.index == 2)
    assert clip2.publication is not None and clip2.publication.permalink == pub.permalink
    assert "Публикация: опубликован · 01.12 18:" in (job.job_dir / "report.md").read_text(
        encoding="utf-8"
    )
    # Следующий проход в тот же день ничего не публикует.
    assert world.run(SLOT1 + timedelta(minutes=10)).published == []


@pytest.mark.parametrize("point", IG_FAIL_POINTS)
def test_crash_at_any_point_never_publishes_twice(world: World, point: str) -> None:
    _queue(world, (90,))
    world.ig.fail[point] = IgTransientError(f"сбой в {point}")
    t = SLOT1 + timedelta(minutes=1)
    for _ in range(6):
        world.run(t)
        t += timedelta(minutes=20)
    (pub,) = world.pubs()
    assert pub.status == S.PUBLISHED, (point, pub)
    assert world.ig.published_count == 1
    assert len(world.ig.media) == 1


def test_crash_between_publish_and_db_write_finds_media(world: World) -> None:
    """Процесс умер сразу после media_publish: статус publishing, медиа уже есть."""
    _queue(world, (90,))
    world.ig.fail["after_publish"] = RuntimeError("питание пропало")
    world.run(SLOT1)
    (pub,) = world.pubs()
    assert pub.status == S.PUBLISHING
    world.run(SLOT1 + timedelta(minutes=30))
    (pub,) = world.pubs()
    assert pub.status == S.PUBLISHED and pub.media_id == world.ig.media[0]["id"]
    assert world.ig.published_count == 1


def test_transient_errors_exhaust_retries(world: World) -> None:
    _queue(world, (90,))
    t = SLOT1
    for _ in range(3):
        world.ig.fail["create"] = IgTransientError("Сервис временно недоступен")
        world.run(t)
        t += timedelta(minutes=20)
    (pub,) = world.pubs()
    assert pub.status == S.FAILED and pub.attempts == 3
    assert world.notes[-1] == "Reel «Хук номер 1» не опубликован: Сервис временно недоступен."
    assert world.ig.published_count == 0


def test_retry_waits_for_backoff(world: World) -> None:
    _queue(world, (90,))
    world.ig.fail["create"] = IgTransientError("нет связи")
    world.run(SLOT1)
    (pub,) = world.pubs()
    assert pub.attempts == 1 and pub.next_attempt_at == SLOT1 + timedelta(minutes=1)
    world.run(SLOT1 + timedelta(seconds=30))
    assert world.ig.published_count == 0
    world.run(SLOT1 + timedelta(minutes=2))
    assert world.ig.published_count == 1


def test_auth_error_pauses_queue_until_login(world: World) -> None:
    _queue(world)
    world.ig.auth_error = IgAuthError("Error validating access token", 190)
    world.run(SLOT1)
    assert {p.status for p in world.pubs()} == {S.PAUSED}
    account = world.store.get_account()
    assert account is not None and account.status == IgAccountStatus.EXPIRED
    assert world.notes == ["Доступ к Instagram истёк. Очередь на паузе: reelsclipper ig login."]
    # Пока аккаунт не переподключён, проход ничего не делает.
    world.ig.auth_error = None
    world.run(SLOT1 + timedelta(minutes=5))
    assert world.ig.published_count == 0
    # ig login: аккаунт снова активен, пауза снята.
    world.store.set_account_status(IgAccountStatus.ACTIVE)
    assert resume_queue(world.store) == 3
    world.run(SLOT1 + timedelta(minutes=10))
    assert world.ig.published_count == 1


def test_quota_exhausted_moves_to_next_slot(world: World) -> None:
    _queue(world, (90, 80))
    world.ig.quota_used = 100
    world.run(SLOT1)
    pubs = world.pubs()
    first = next(p for p in pubs if p.clip_index == 1)
    assert first.status == S.QUEUED and first.slot_at == SLOT1 + 2 * DAY
    assert world.notes == [
        "Instagram: дневной лимит публикаций исчерпан, Reel перенесён на 03.12 18:00."
    ]
    assert world.ig.published_count == 0


def test_quota_error_from_api_postpones(world: World) -> None:
    _queue(world, (90,))
    world.ig.fail["create"] = IgQuotaError("лимит", 9, 2207042)
    world.run(SLOT1)
    (pub,) = world.pubs()
    assert pub.status == S.QUEUED and pub.slot_at == SLOT1 + DAY


def test_missing_reel_file_fails_others_continue(world: World) -> None:
    job = _queue(world, (90, 80))
    (job.job_dir / "publish" / f"reel_01_{1:08x}.mp4").unlink()
    world.store.update_publication(world.pubs()[1].id, slot_at=SLOT1)
    world.run(SLOT1 + timedelta(minutes=1))
    world.run(SLOT1 + timedelta(minutes=62))  # два клипа в одном слоте идут с паузой
    by_clip = {p.clip_index: p for p in world.pubs()}
    assert by_clip[1].status == S.FAILED
    assert by_clip[1].error == "файл Reel не найден на диске"
    assert by_clip[2].status == S.PUBLISHED


def test_unfit_reel_fails_without_upload(world: World) -> None:
    _queue(world, (90,))
    pub_world = world.publisher()
    pub_world.probe = lambda path: {"format": {"format_name": "matroska", "duration": "1.0"}}
    pub_world.run(SLOT1)
    (pub,) = world.pubs()
    assert pub.status == S.FAILED and "MP4" in (pub.error or "")
    assert world.ig.calls == [] or all(c[0] != "create" for c in world.ig.calls)


def test_fatal_api_error_fails_immediately(world: World) -> None:
    _queue(world, (90,))
    world.ig.fail["create"] = IgError("Неверный параметр caption", 100)
    world.run(SLOT1)
    (pub,) = world.pubs()
    assert pub.status == S.FAILED and pub.attempts == 0


def test_processing_timeout_waits_for_next_pass(world: World) -> None:
    _queue(world, (90,))
    world.ig.processing_polls = 50
    p = world.publisher()
    p.poll_timeout_s = 60
    p.run(SLOT1)
    (pub,) = world.pubs()
    assert pub.status == S.PROCESSING
    world.ig.processing_polls = 0
    world.run(SLOT1 + timedelta(minutes=5))
    (pub,) = world.pubs()
    assert pub.status == S.PUBLISHED and world.ig.published_count == 1


def test_only_publishes_selected(world: World) -> None:
    _queue(world)
    target = world.pubs()[2]
    world.store.update_publication(target.id, slot_at=NOW)
    result = world.run(NOW, only=target.id)
    assert result.published == [target.id]
    assert world.ig.published_count == 1


def test_token_refresh_and_expiry_warning(world: World) -> None:
    _queue(world, (90,))
    world.store.update_account(
        token_issued_at=NOW - timedelta(days=40), token_expires_at=NOW + timedelta(days=20)
    )
    world.run(NOW)
    account = world.store.get_account()
    assert account is not None and account.token_expires_at == NOW + timedelta(days=60)
    assert world.ig.refreshed == 1

    # Продлить нельзя (хранилища секретов нет), осталось 5 дней: предупреждение раз в сутки.
    world.store.update_account(
        token_issued_at=NOW - timedelta(days=55), token_expires_at=NOW + timedelta(days=5)
    )
    world.ig.auth_error = None
    w = world.publisher()
    import reelsclipper.publisher as publisher_mod

    original = publisher_mod.can_store
    publisher_mod.can_store = lambda: False  # type: ignore[assignment]
    try:
        w.run(NOW)
        w.run(NOW + timedelta(hours=1))
        w.run(NOW + timedelta(hours=25))
    finally:
        publisher_mod.can_store = original  # type: ignore[assignment]
    warns = [n for n in world.notes if n.startswith("Доступ к Instagram истекает")]
    assert warns[0] == "Доступ к Instagram истекает через 5 дн. Запусти reelsclipper ig login."
    assert len(warns) == 2


def test_expired_token_pauses(world: World) -> None:
    _queue(world, (90,))
    world.store.update_account(token_issued_at=NOW - 61 * DAY, token_expires_at=NOW - DAY)
    world.run(SLOT1)
    assert {p.status for p in world.pubs()} == {S.PAUSED}
    assert world.ig.calls == []


def test_token_never_leaks(world: World, psettings: Settings) -> None:
    job = _queue(world, (90,))
    world.ig.fail["create"] = IgError(f"bad request access_token={SECRET_TOKEN}")
    world.run(SLOT1)
    world.log.error("probe", header=f"Authorization: OAuth {SECRET_TOKEN}", raw=SECRET_TOKEN)
    world.log.close()
    texts = [
        (psettings.data_dir / "publish.log").read_text(encoding="utf-8"),
        (job.job_dir / "report.json").read_text(encoding="utf-8"),
        (job.job_dir / "report.md").read_text(encoding="utf-8"),
        *world.notes,
        *(str(p.error) for p in world.pubs()),
    ]
    for text in texts:
        assert SECRET_TOKEN not in text


def test_lock_is_exclusive(psettings: Settings) -> None:
    with publish_lock(psettings.publish_lock) as first:
        assert first
        with publish_lock(psettings.publish_lock) as second:
            assert not second
    with publish_lock(psettings.publish_lock) as again:
        assert again


def test_no_account_does_nothing(pstore: Store, psettings: Settings, tmp_path: Path) -> None:
    w = World(pstore, psettings)
    _queue(w, (90,))
    assert w.run(SLOT1).published == []
    assert w.ig.calls == []
    w.log.close()


def test_auto_queue_after_pipeline(world: World) -> None:
    from reelsclipper.pipeline import Pipeline
    from reelsclipper.stages import Adapters

    job = prepared_job(world.store, world.settings, (40, 60))
    lines: list[str] = []
    settings = world.settings.model_copy(update={"auto_queue": True})
    pipeline = Pipeline(world.store, settings, Adapters(), progress=lines.append)
    pipeline._auto_queue(job, world.log)
    assert [p.clip_index for p in world.store.job_publications(job.id)] == [1, 2]
    assert lines[0].startswith("В очереди: клип 2 → ")
    # Задача без Reels не ставится и не роняет конвейер.
    empty = world.store.create_job("https://youtu.be/y", world.settings.jobs_dir)
    pipeline._auto_queue(empty, world.log)
    assert world.store.job_publications(empty.id) == []


# --- догон (US3) -------------------------------------------------------------------------


def test_catch_up_after_pc_was_off(world: World) -> None:
    _queue(world, (90, 80, 70, 60))  # слоты 1.12, 2.12, 3.12, 4.12 в 18:00 МСК
    # ПК был выключен до 3.12 09:00 МСК: пропущены 1.12 и 2.12.
    back = datetime(2026, 12, 3, 6, 0, tzinfo=UTC)
    world.run(back)
    by_clip = {p.clip_index: p for p in world.pubs()}
    assert by_clip[1].status == S.PUBLISHED and by_clip[1].caught_up
    assert by_clip[2].status == S.QUEUED and by_clip[2].slot_at == back + timedelta(hours=1)
    # 3.12 уже две публикации из догона: будущие слоты сдвинуты, в сутки не больше одной.
    assert by_clip[3].slot_at == SLOT1 + 3 * DAY
    assert by_clip[4].slot_at == SLOT1 + 4 * DAY
    assert world.notes == ["Пропущенная публикация вышла сейчас: «Хук номер 1». Ещё в догоне: 1."]

    # Через 30 минут рано, через 60 выходит второй.
    world.run(back + timedelta(minutes=30))
    assert world.ig.published_count == 1
    world.run(back + timedelta(minutes=61))
    assert world.ig.published_count == 2
    assert world.notes[-1] == "Пропущенная публикация вышла сейчас: «Хук номер 2». Ещё в догоне: 0."
    times = sorted(p.published_at for p in world.pubs() if p.published_at)
    assert times[1] - times[0] >= timedelta(minutes=world.settings.catchup_gap_min)


def test_normal_slot_is_not_catch_up(world: World) -> None:
    _queue(world, (90, 80))
    world.run(SLOT1 + timedelta(minutes=4))
    (first, second) = sorted(world.pubs(), key=lambda p: p.clip_index)
    assert first.status == S.PUBLISHED and not first.caught_up
    assert second.slot_at == SLOT1 + DAY


def test_paused_queue_is_not_caught_up_until_login(world: World) -> None:
    _queue(world, (90, 80))
    world.store.set_account_status(IgAccountStatus.EXPIRED)
    for p in world.pubs():
        world.store.update_publication(p.id, status=S.PAUSED)
    later = SLOT1 + 2 * DAY + timedelta(hours=1)
    world.run(later)
    assert {p.status for p in world.pubs()} == {S.PAUSED}
    assert world.ig.published_count == 0
    world.store.set_account_status(IgAccountStatus.ACTIVE)
    resume_queue(world.store)
    world.run(later + timedelta(minutes=1))
    assert world.ig.published_count == 1
    assert sum(p.caught_up for p in world.pubs()) == 2


def test_busy_job_is_not_uploaded_until_lock_free(world: World) -> None:
    """Пересборка Reel (обрезка, баннеры) держит замок задачи: публикатор ждёт её."""
    from reelsclipper.locks import job_lock

    job = _queue(world)
    with job_lock(job.job_dir) as got:
        assert got
        result = world.run(SLOT1 + timedelta(minutes=2))
        assert result.published == [] and len(result.busy) == 1
        assert all(p.status == S.QUEUED for p in world.pubs())
        assert world.ig.containers == {}
    assert len(world.run(SLOT1 + timedelta(minutes=7)).published) == 1
