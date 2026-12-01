"""Очередь и публикация Reels по расписанию (фича 002, US2; research.md R2, R7–R11).

``queue_job`` ставит подготовленную задачу в общую очередь. ``Publisher.run`` это один
проход планировщика (``reelsclipper publish --due``): продление токена, восстановление
прерванных публикаций, публикация всего, чему пора. Каждый шаг пишется в базу до
следующего вызова API, поэтому сбой в любой точке не даёт второй публикации (FR-019).
"""

from __future__ import annotations

import contextlib
import json
import time
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from reelsclipper.config import Settings
from reelsclipper.core.publish_state import (
    ErrorKind,
    Recovery,
    check_transition,
    classify_error,
    error_phrase,
    next_retry_at,
    recovery_action,
)
from reelsclipper.core.reels_limits import publish_problems
from reelsclipper.core.schedule import assign_slots, next_slots, plan_catch_up
from reelsclipper.errors import IgAuthError, IgError, IgTransientError
from reelsclipper.joblog import JobLog
from reelsclipper.locks import try_lock
from reelsclipper.models import (
    IgAccountStatus,
    Job,
    Publication,
    PublicationStatus,
    PublishAsset,
    utcnow,
)
from reelsclipper.secrets import can_store, mask, set_token
from reelsclipper.store import INFLIGHT, JobNotFound, Store

S = PublicationStatus
PUBLISH_LOG = "publish.log"
ACTIVE = (S.QUEUED, S.UPLOADING, S.PROCESSING, S.PUBLISHING, S.PAUSED)
POLL_INTERVAL_S = 20.0
POLL_TIMEOUT_S = 600.0
PROCESSING_GIVE_UP = timedelta(hours=1)
REFRESH_AFTER = timedelta(hours=24)
REFRESH_BEFORE = timedelta(days=30)
WARN_BEFORE = timedelta(days=7)
WARN_EVERY = timedelta(hours=24)
MEDIA_LOOKBACK = timedelta(days=1)
# Планировщик ОС запускает проход каждые 5 минут: слот старше 15 минут считается пропущенным.
CATCH_UP_GRACE = timedelta(minutes=15)

PAUSE_TEXT = "Доступ к Instagram истёк. Очередь на паузе: reelsclipper ig login."


class QueueError(ValueError):
    """Задачу нельзя поставить в очередь; текст понятен владельцу."""


class _Stop(Exception):
    """Проход прерван: доступ к Instagram потерян."""


# --- блокировка ---------------------------------------------------------------------------


def publish_lock(path: Path) -> AbstractContextManager[bool]:
    """Файловая блокировка прохода: ``False``, если другой проход уже идёт (R8)."""
    return try_lock(path)


# --- очередь ------------------------------------------------------------------------------


def taken_slots(store: Store, exclude: int | None = None) -> list[datetime]:
    return [p.slot_at for p in store.list_publications(ACTIVE) if p.id != exclude]


def _scores(job: Job) -> dict[int, int]:
    path = job.job_dir / "report.json"
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return {int(c["index"]): int(c.get("score") or 0) for c in data.get("clips", [])}
    except (ValueError, KeyError, TypeError):
        return {}


def clip_order(job: Job, assets: list[PublishAsset]) -> list[int]:
    """Клипы по убыванию оценки момента, при равенстве по номеру (FR-017)."""
    scores = _scores(job)
    return sorted((a.clip_index for a in assets), key=lambda i: (-scores.get(i, 0), i))


def queue_job(
    store: Store,
    settings: Settings,
    job: Job,
    now: datetime,
    clips: list[int] | None = None,
) -> list[Publication]:
    """Ставит Reels задачи в свободные слоты. Пустой список: выбранное уже в очереди.

    ``clips`` это номера Reels; без него берутся отмеченные «Публиковать» (фича 004, FR-027).
    """
    from reelsclipper.stages.prepare import load_assets, load_captions

    assets = load_assets(job)
    if not assets:
        raise QueueError(f"Сначала подготовь задачу: reelsclipper stage prepare {job.id}")
    have = {a.clip_index for a in assets}
    if clips is not None:
        unknown = sorted(set(clips) - have)
        if unknown:
            raise QueueError(f"Нет таких Reels в задаче {job.id}: {', '.join(map(str, unknown))}")
        chosen = set(clips)
    else:
        off = {c.index for c in load_captions(job).clips if not c.publish}
        chosen = have - off
    if not chosen:
        raise QueueError("Не отмечено ни одного Reel для публикации")
    known = {p.clip_index for p in store.job_publications(job.id)}
    order = [i for i in clip_order(job, assets) if i in chosen and i not in known]
    if not order:
        return []
    slots = assign_slots(
        order, now=now, times=settings.slot_rules, tz=settings.tz, taken=taken_slots(store)
    )
    return store.add_publications(job.id, slots)


def next_free_slot(store: Store, settings: Settings, now: datetime, exclude: int) -> datetime:
    """Слот в конце плана: после последнего занятого (restore)."""
    taken = taken_slots(store, exclude=exclude)
    (slot,) = next_slots(
        1, after=max([now, *taken]), times=settings.slot_rules, tz=settings.tz, taken=taken
    )
    return slot


def replan(store: Store, settings: Settings, now: datetime) -> int:
    """Будущие строки по слотам заново раскладываются по текущим слотам и поясу (R9).

    Порядок строк сохраняется; строки с точным временем (``fixed``) не двигаются и
    занимают своё время. Возвращает число сдвинутых строк.
    """
    rows = sorted(
        (p for p in store.list_publications((S.QUEUED, S.PAUSED)) if p.slot_at > now),
        key=lambda p: (p.slot_at, p.id),
    )
    movable = [p for p in rows if not p.fixed and p.next_attempt_at is None]
    if not movable:
        return 0
    ids = {p.id for p in movable}
    taken = [p.slot_at for p in store.list_publications(ACTIVE) if p.id not in ids]
    slots = next_slots(
        len(movable), after=now, times=settings.slot_rules, tz=settings.tz, taken=taken
    )
    moved = 0
    for pub, slot in zip(movable, slots, strict=True):
        # Строку могли взять в работу после чтения: двигаем только ждущие.
        if slot != pub.slot_at and store.move_publication(pub.id, slot, (S.QUEUED, S.PAUSED)):
            moved += 1
    return moved


def schedule_state_path(settings: Settings) -> Path:
    return settings.data_dir / "schedule_state.json"


# Пояс последнего расчёта в этом процессе: если ``schedule_state.json`` не записался,
# перестройка и запись в лог не повторяются на каждом проходе планировщика.
_TZ_SEEN: dict[Path, str] = {}


def replan_if_tz_changed(store: Store, settings: Settings, now: datetime) -> int | None:
    """Пояс ПК сменился с прошлого расчёта: перестроить план. ``None``: пояс тот же."""
    path = schedule_state_path(settings)
    previous = _TZ_SEEN.get(path)
    if previous is None:
        try:
            previous = json.loads(path.read_text(encoding="utf-8")).get("tz")
        except (OSError, ValueError, AttributeError):
            previous = None
    current = settings.timezone
    if previous == current:
        return None
    moved = replan(store, settings, now) if previous else 0
    _TZ_SEEN[path] = current
    with contextlib.suppress(OSError):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"tz": current}), encoding="utf-8")
    return moved


def pause_queue(store: Store) -> int:
    """Все ждущие публикации на паузу; начатые не трогаются, их разберёт восстановление."""
    queued = store.list_publications((S.QUEUED,))
    for p in queued:
        store.update_publication(p.id, status=S.PAUSED)
    return len(queued)


def resume_queue(store: Store) -> int:
    paused = store.list_publications((S.PAUSED,))
    for p in paused:
        store.update_publication(p.id, status=S.QUEUED, next_attempt_at=None)
    return len(paused)


# --- проход планировщика -----------------------------------------------------------------


@dataclass
class PassResult:
    published: list[int] = field(default_factory=list)
    failed: list[int] = field(default_factory=list)
    postponed: list[int] = field(default_factory=list)
    paused: bool = False


# --- шаг и прогресс публикации для окна (приёмка 003) ---------------------------------


def progress_path(data_dir: Path, pub_id: int) -> Path:
    return data_dir / "publish_progress" / f"{pub_id}.json"


def write_progress(
    data_dir: Path,
    pub_id: int,
    step: str,
    done: int | None = None,
    total: int | None = None,
    since: str | None = None,
) -> None:
    """Шаг публикации (статус), когда он начался и сколько байт ушло; ошибки не мешают."""
    path = progress_path(data_dir, pub_id)
    data = {"step": str(step), "since": since or utcnow().isoformat(), "done": done, "total": total}
    with contextlib.suppress(OSError):
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        tmp.replace(path)


def read_progress(data_dir: Path, pub_id: int) -> dict[str, Any] | None:
    try:
        data = json.loads(progress_path(data_dir, pub_id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def upload_progress(data_dir: Path, pub_id: int) -> Callable[[int, int], None]:
    """Колбэк загрузки: пишет прогресс не чаще раза в секунду и в конце."""
    since = utcnow().isoformat()
    last = [0.0]

    def report(done: int, total: int) -> None:
        now = time.monotonic()
        if done < total and now - last[0] < 1.0:
            return
        last[0] = now
        write_progress(data_dir, pub_id, S.UPLOADING, done, total, since)

    return report


@dataclass
class Publisher:
    """Один проход ``publish --due``. ``ig_factory`` создаёт клиент только при работе."""

    store: Store
    settings: Settings
    ig_factory: Callable[[], Any]
    probe: Callable[[Path], dict[str, Any]]
    notify: Callable[[str], None]
    log: JobLog
    sleep: Callable[[float], None] = time.sleep
    poll_interval_s: float = POLL_INTERVAL_S
    poll_timeout_s: float = POLL_TIMEOUT_S
    _ig: Any = field(default=None, init=False)
    _result: PassResult = field(default_factory=PassResult, init=False)

    # --- служебное ----------------------------------------------------------------------

    def ig(self) -> Any:
        if self._ig is None:
            self._ig = self.ig_factory()
        return self._ig

    def _set(self, pub: Publication, **fields: Any) -> Publication:
        status = fields.get("status")
        if status is not None and status != pub.status:
            check_transition(pub.status, status)
            write_progress(self.settings.data_dir, pub.id, status)
        return self.store.update_publication(pub.id, **fields)

    def _job_asset(self, pub: Publication) -> tuple[Job, PublishAsset]:
        from reelsclipper.stages.prepare import load_asset

        try:
            job = self.store.get_job(pub.job_id)
        except JobNotFound:
            raise FileNotFoundError(f"задача {pub.job_id} удалена") from None
        asset = load_asset(job, pub.clip_index)
        if asset is None:
            raise FileNotFoundError(f"Reel клипа {pub.clip_index} не подготовлен")
        return job, asset

    def _hook(self, pub: Publication) -> str:
        try:
            return self._job_asset(pub)[1].hook
        except Exception:
            return f"клип {pub.clip_index}"

    def _report(self, pub: Publication) -> None:
        from reelsclipper.stages.report import update_publications

        try:
            job = self.store.get_job(pub.job_id)
            update_publications(job, self.settings, self.store.job_publications(job.id))
        except Exception as exc:  # отчёт не должен ломать публикацию
            self.log.warning("publish.report_failed", pub=pub.id, error=mask(str(exc)))

    def _local(self, when: datetime) -> str:
        return f"{when.astimezone(self.settings.tz):%d.%m %H:%M}"

    # --- проход -------------------------------------------------------------------------

    def run(self, now: datetime | None = None, only: int | None = None) -> PassResult:
        now = now or utcnow()
        self._result = PassResult()
        moved = replan_if_tz_changed(self.store, self.settings, now)
        if moved:
            self.log.info("publish.replan_tz", tz=self.settings.timezone, moved=moved)
        account = self.store.get_account()
        if account is None or account.status != IgAccountStatus.ACTIVE:
            if self.store.due_publications(now):
                self.log.warning("publish.no_account", status=account and account.status)
            return self._result
        try:
            if not self._check_token(now):
                return self._result
            for pub in self._recoverable(now, only):
                self._recover(pub, now)
            if only is None:
                self._catch_up(now)
            for pub in self.store.due_publications(now):
                if only is None or pub.id == only:
                    self._publish(pub, now)
        except _Stop:
            self._result.paused = True
        return self._result

    def _recoverable(self, now: datetime, only: int | None) -> list[Publication]:
        return [
            p
            for p in self.store.list_publications(INFLIGHT)
            if (only is None or p.id == only)
            and (p.next_attempt_at is None or p.next_attempt_at <= now)
        ]

    # --- догон (US3, FR-023, research.md R7) ---------------------------------------------

    def _catch_up(self, now: datetime) -> None:
        """ПК был выключен: пропущенные слоты выходят по одному через ``catchup_gap_min``."""
        queued = self.store.list_publications((S.QUEUED,))
        due = [p for p in queued if p.slot_at <= now and p.next_attempt_at is None]
        missed = [p for p in due if p.slot_at < now - CATCH_UP_GRACE]
        if not missed and len(due) <= 1:
            return  # обычный слот, догонять нечего
        # Точное время (фича 005, R9) не сдвигается: двигаются только строки по слотам.
        upcoming = [p for p in queued if p.slot_at > now and not p.fixed]
        plan = plan_catch_up(
            now=now,
            overdue=[(p.id, p.slot_at) for p in due],
            upcoming=[(p.id, p.slot_at) for p in upcoming],
            gap=timedelta(minutes=self.settings.catchup_gap_min),
            times=self.settings.slot_rules,
            tz=self.settings.tz,
            taken=[p.slot_at for p in queued if p.slot_at > now and p.fixed],
        )
        for pub_id, slot in plan.catch_up:
            self.store.update_publication(pub_id, slot_at=slot, caught_up=True)
        for pub_id, slot in plan.shifted:
            self.store.update_publication(pub_id, slot_at=slot)
        self.log.info("publish.catch_up", missed=len(plan.catch_up), shifted=len(plan.shifted))

    # --- токен (T038, FR-013) -----------------------------------------------------------

    def _check_token(self, now: datetime) -> bool:
        account = self.store.get_account()
        assert account is not None
        left = account.token_expires_at - now
        if left <= timedelta(0):
            self._lose_access(IgAuthError("срок токена истёк", 190))
            return False
        age = now - account.token_issued_at
        if age > REFRESH_AFTER and left < REFRESH_BEFORE and can_store():
            try:
                token, expires_in = self.ig().refresh_token()
                if set_token(token, account.ig_user_id):
                    account = self.store.update_account(
                        token_issued_at=now,
                        token_expires_at=now + timedelta(seconds=expires_in or 60 * 86400),
                        last_warned_at=None,
                    )
                    left = account.token_expires_at - now
                    self.log.info("publish.token_refreshed", expires_at=account.token_expires_at)
            except IgAuthError as exc:
                self._lose_access(exc)
                return False
            except Exception as exc:
                self.log.warning("publish.token_refresh_failed", error=mask(str(exc)))
        if left < WARN_BEFORE and (
            account.last_warned_at is None or now - account.last_warned_at >= WARN_EVERY
        ):
            days = max(1, left.days + (1 if left.seconds else 0))
            self.notify(
                f"Доступ к Instagram истекает через {days} дн. Запусти reelsclipper ig login."
            )
            self.store.update_account(last_warned_at=now)
        return True

    def _lose_access(self, exc: BaseException) -> None:
        code = getattr(exc, "code", None)
        status = IgAccountStatus.EXPIRED if code in (None, 190) else IgAccountStatus.REVOKED
        if self.store.get_account() is not None:
            self.store.set_account_status(status)
        n = pause_queue(self.store)
        self.log.error("publish.paused", error=error_phrase(exc), paused=n)
        self.notify(PAUSE_TEXT)
        self._result.paused = True

    # --- публикация одного клипа --------------------------------------------------------

    def _publish(self, pub: Publication, now: datetime) -> None:
        try:
            job, asset = self._job_asset(pub)
            reel = job.job_dir / asset.file
            if not reel.exists():
                raise FileNotFoundError(reel)
            problems = publish_problems(self.probe(reel), reel.stat().st_size, asset.caption)
            if problems:
                raise _Unfit("; ".join(problems))
            used, total = self.ig().publishing_limit()
            if used >= total:
                self._postpone(pub, now)
                return
            pub = self._set(pub, status=S.UPLOADING, started_at=now, container_id=None, error=None)
            self.log.info("publish.start", pub=pub.id, job=pub.job_id, clip=pub.clip_index)
            container_id = self.ig().create_reel_container(asset.caption, asset.thumb_offset_ms)
            pub = self._set(pub, container_id=container_id)
            client = self.ig()
            client.on_upload_progress = upload_progress(self.settings.data_dir, pub.id)
            client.upload(container_id, reel)
            pub = self._set(pub, status=S.PROCESSING)
            self._finish(pub, asset, now)
        except _Stop:
            raise
        except Exception as exc:
            self._handle(pub.id, exc, now)

    def _finish(self, pub: Publication, asset: PublishAsset, now: datetime) -> None:
        """Ждёт обработку контейнера и публикует его (шаги 3–5 R2)."""
        assert pub.container_id is not None
        waited = 0.0
        while True:
            code, detail = self.ig().container_status(pub.container_id)
            code = code.upper()
            if code == "FINISHED":
                break
            if code == "PUBLISHED":
                self._found_or_fail(pub, asset)
                return
            if code in ("ERROR", "EXPIRED"):
                raise IgTransientError(f"Instagram не обработал видео: {detail or code}")
            if waited >= self.poll_timeout_s:
                started = pub.started_at or now
                if now - started > PROCESSING_GIVE_UP:
                    raise IgTransientError("Instagram слишком долго обрабатывает видео")
                self.log.info("publish.still_processing", pub=pub.id)
                return
            self.sleep(self.poll_interval_s)
            waited += self.poll_interval_s
        pub = self._set(pub, status=S.PUBLISHING)
        media_id = self.ig().publish(pub.container_id)
        self._published(pub, asset, media_id, now)

    def _published(
        self, pub: Publication, asset: PublishAsset, media_id: str, when: datetime, link: str = ""
    ) -> None:
        pub = self._set(
            pub,
            status=S.PUBLISHED,
            media_id=media_id,
            published_at=when,
            permalink=link or None,
            error=None,
            next_attempt_at=None,
        )
        if not link:
            try:
                link = self.ig().permalink(media_id)
                pub = self._set(pub, permalink=link or None)
            except Exception as exc:
                self.log.warning("publish.permalink_failed", pub=pub.id, error=mask(str(exc)))
        self._result.published.append(pub.id)
        self.log.info("publish.done", pub=pub.id, media=media_id, permalink=link)
        self._report(pub)
        if pub.caught_up:
            left = sum(1 for p in self.store.list_publications((S.QUEUED,)) if p.caught_up)
            self.notify(
                f"Пропущенная публикация вышла сейчас: «{asset.hook}». Ещё в догоне: {left}."
            )
        else:
            self.notify(f"Reel опубликован: «{asset.hook}». {link}".rstrip())

    # --- сбои ---------------------------------------------------------------------------

    def _handle(self, pub_id: int, exc: BaseException, now: datetime) -> None:
        pub = self.store.get_publication(pub_id)
        kind = ErrorKind.FATAL if isinstance(exc, _Unfit) else classify_error(exc)
        if pub.status == S.PUBLISHING and kind == ErrorKind.FATAL and not isinstance(exc, IgError):
            # Непонятно, вышел ли Reel: решит восстановление по статусу контейнера.
            kind = ErrorKind.TRANSIENT
        reason = error_phrase(exc)
        self.log.warning("publish.error", pub=pub.id, kind=kind.value, error=reason)
        if kind == ErrorKind.AUTH:
            self._lose_access(exc)
            raise _Stop from None
        if kind == ErrorKind.QUOTA and pub.status != S.PUBLISHING:
            self._postpone(pub, now)
            return
        if kind in (ErrorKind.TRANSIENT, ErrorKind.QUOTA):
            attempts = min(pub.attempts + 1, 3)
            retry = next_retry_at(attempts, now)
            if retry is not None or pub.status == S.PUBLISHING:
                # Публикация могла пройти: статус не трогаем, восстановление проверит контейнер.
                fallback = now + timedelta(minutes=15)
                self._set(pub, attempts=attempts, next_attempt_at=retry or fallback, error=reason)
                return
            self._set(pub, attempts=attempts)
        self._fail(self.store.get_publication(pub.id), reason)

    def _fail(self, pub: Publication, reason: str) -> None:
        pub = self._set(pub, status=S.FAILED, error=reason, next_attempt_at=None)
        self._result.failed.append(pub.id)
        self.log.error("publish.failed", pub=pub.id, error=reason)
        self._report(pub)
        self.notify(f"Reel «{self._hook(pub)}» не опубликован: {reason.rstrip('.')}.")

    def _postpone(self, pub: Publication, now: datetime) -> None:
        slot = next_free_slot(self.store, self.settings, now, exclude=pub.id)
        self._set(pub, status=S.QUEUED, slot_at=slot, container_id=None, next_attempt_at=None)
        self._result.postponed.append(pub.id)
        self.log.warning("publish.quota", pub=pub.id, slot_at=slot)
        self.notify(
            f"Instagram: дневной лимит публикаций исчерпан, Reel перенесён на {self._local(slot)}."
        )

    # --- восстановление (R9) ------------------------------------------------------------

    def _recover(self, pub: Publication, now: datetime) -> None:
        try:
            code = None
            if pub.status != S.UPLOADING and pub.container_id:
                code, _ = self.ig().container_status(pub.container_id)
            action = recovery_action(pub.status, code)
            self.log.info("publish.recover", pub=pub.id, status=pub.status, action=action.value)
            if action == Recovery.NEW_CONTAINER:
                self._set(pub, status=S.QUEUED, container_id=None)
                return
            _, asset = self._job_asset(pub)
            if action == Recovery.FIND_MEDIA:
                self._found_or_fail(pub, asset)
            else:
                self._finish(pub, asset, now)
        except _Stop:
            raise
        except Exception as exc:
            self._handle(pub.id, exc, now)

    def _found_or_fail(self, pub: Publication, asset: PublishAsset) -> None:
        """Reel уже вышел: находит его среди свежих медиа и не публикует второй раз."""
        since = (pub.started_at or utcnow()) - MEDIA_LOOKBACK
        for media in self.ig().recent_media(25):
            if (media.get("caption") or "").strip() != asset.caption.strip():
                continue
            when = _parse_ts(media.get("timestamp")) or pub.started_at or utcnow()
            if when < since:
                continue
            if pub.status == S.PROCESSING:
                pub = self._set(pub, status=S.PUBLISHING)
            self._published(pub, asset, str(media["id"]), when, str(media.get("permalink") or ""))
            return
        if pub.status == S.PROCESSING:
            pub = self._set(pub, status=S.PUBLISHING)
        self._fail(pub, "Reel уже вышел в Instagram, но найти его не удалось: проверь профиль")


class _Unfit(ValueError):
    """Reel не проходит требования Instagram (FR-020)."""


def _parse_ts(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    for fmt in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%S.%f%z"):
        try:
            return datetime.strptime(value, fmt)
        except ValueError:
            continue
    return None
