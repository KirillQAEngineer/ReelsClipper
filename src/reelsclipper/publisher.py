"""Очередь и публикация Reels по расписанию (фича 002, US2; research.md R2, R7–R11).

``queue_job`` ставит подготовленную задачу в общую очередь. ``Publisher.run`` это один
проход планировщика (``reelsclipper publish --due``): продление токена, восстановление
прерванных публикаций, публикация всего, чему пора. Каждый шаг пишется в базу до
следующего вызова API, поэтому сбой в любой точке не даёт второй публикации (FR-019).
"""

from __future__ import annotations

import contextlib
import json
import os
import time
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from reelsclipper import health, owner_notify, posts, warmup
from reelsclipper.adapters.telegram import VIDEO_MAX_BYTES, VIDEO_TARGET_BYTES
from reelsclipper.adapters.tiktok import DAILY as TT_DAILY
from reelsclipper.adapters.tiktok import TikTokError
from reelsclipper.adapters.youtube import (
    DAILY_UPLOADS,
    SHORT_MAX_S,
    YouTubeError,
    clamp_description,
    clamp_title,
)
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
from reelsclipper.core.tg_caption import tg_caption
from reelsclipper.errors import IgAuthError, IgError, IgTransientError
from reelsclipper.joblog import JobLog
from reelsclipper.locks import job_lock, try_lock
from reelsclipper.models import (
    IgAccount,
    IgAccountStatus,
    Job,
    Post,
    PostKind,
    PostStatus,
    Publication,
    PublicationStatus,
    PublishAsset,
    Story,
    StoryStatus,
    TgPost,
    TgStatus,
    TtPost,
    TtStatus,
    YtPost,
    YtStatus,
    utcnow,
)
from reelsclipper.secrets import can_store, mask, set_token
from reelsclipper.store import INFLIGHT, JobNotFound, Store, StoreError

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

SS = StoryStatus
PS = PostStatus
POST_ATTEMPTS = 3
STORY_GIVE_UP = timedelta(hours=12)  # сторис старше этого уже не выкладывается (она живёт сутки)
STORY_ATTEMPTS = 3
POST_MAX_BYTES = 100 * 1024 * 1024
STORY_RETRY = timedelta(minutes=10)
STORY_MIN_S = 3.0
STORY_MAX_BYTES = 100 * 1024 * 1024
STORY_TAIL_S = 0.5  # запас при обрезке: «ровно 60 с» после -c copy бывает 60.02

PAUSE_TEXT = "Доступ к Instagram истёк. Очередь на паузе: reelsclipper ig login."


def pause_text(account: IgAccount | None, others: bool) -> str:
    """Уведомление о потере доступа: при нескольких аккаунтах на паузе только его Reels."""
    if account is None or not others:
        return PAUSE_TEXT
    return (
        f"Доступ к Instagram @{account.username} истёк. Его Reels на паузе, "
        "остальные аккаунты публикуются: reelsclipper ig login."
    )


class QueueError(ValueError):
    """Задачу нельзя поставить в очередь; текст понятен владельцу."""


class _Stop(Exception):
    """Проход прерван: доступ к Instagram потерян."""


# --- блокировка ---------------------------------------------------------------------------


def publish_lock(path: Path) -> AbstractContextManager[bool]:
    """Файловая блокировка прохода: ``False``, если другой проход уже идёт (R8)."""
    return try_lock(path)


# --- очередь ------------------------------------------------------------------------------


def account_of(store: Store) -> Callable[[int | None], int | None]:
    """Аккаунт строки плана: свой или (``NULL``) основной на этот момент (фича 005, R7)."""
    default = store.get_account()
    default_id = default.id if default else None
    return lambda account_id: account_id or default_id


def taken_slots(
    store: Store, exclude: int | None = None, account_id: int | None = None
) -> list[datetime]:
    """Занятые слоты аккаунта: в один слот по одному Reel на аккаунт (фича 005, US3)."""
    owner = account_of(store)
    mine = owner(account_id)
    return [
        p.slot_at
        for p in store.list_publications(ACTIVE)
        if p.id != exclude and owner(p.account_id) == mine
    ]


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
    account_id: int | None = None,
) -> list[Publication]:
    """Ставит Reels задачи в свободные слоты. Пустой список: выбранное уже в очереди.

    ``clips`` это номера Reels; без него берутся отмеченные «Публиковать» (фича 004, FR-027).
    ``account_id`` задаёт аккаунт всем Reels; без него у каждого Reel свой выбор из карточки
    (``CaptionEntry.account_id``, ``None`` = основной). Слоты считаются на аккаунт.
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
    captions = load_captions(job)
    if clips is None:
        off = {c.index for c in captions.clips if not c.publish}
        chosen = have - off
    if not chosen:
        raise QueueError("Не отмечено ни одного Reel для публикации")
    if account_id is not None and store.get_account(account_id) is None:
        raise QueueError(f"Нет аккаунта {account_id}")
    picked = {c.index: c.account_id for c in captions.clips}
    known = {p.clip_index for p in store.job_publications(job.id)}
    order = [i for i in clip_order(job, assets) if i in chosen and i not in known]
    groups: dict[int | None, list[int]] = {}
    for index in order:
        target = account_id if account_id is not None else picked.get(index)
        if target is not None and store.get_account(target) is None:
            target = None  # аккаунт из карточки уже удалён: основной
        groups.setdefault(target, []).append(index)
    added: list[Publication] = []
    for target, indexes in groups.items():
        slots = assign_slots(
            indexes,
            now=now,
            times=settings.slot_rules,
            tz=settings.tz,
            taken=taken_slots(store, account_id=target),
        )
        added += store.add_publications(job.id, slots, account_id=target)
    return sorted(added, key=lambda p: (p.slot_at, p.id))


def next_free_slot(store: Store, settings: Settings, now: datetime, exclude: int) -> datetime:
    """Слот в конце плана аккаунта строки ``exclude``: после последнего занятого (restore)."""
    try:
        account_id = store.get_publication(exclude).account_id
    except StoreError:
        account_id = None
    taken = taken_slots(store, exclude=exclude, account_id=account_id)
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
    owner = account_of(store)
    active = store.list_publications(ACTIVE)
    groups: dict[int | None, list[Publication]] = {}
    for p in movable:
        groups.setdefault(owner(p.account_id), []).append(p)
    moved = 0
    # Слоты считаются на аккаунт: строки разных аккаунтов могут стоять в одном слоте.
    for target, pubs in groups.items():
        ids = {p.id for p in pubs}
        taken = [p.slot_at for p in active if p.id not in ids and owner(p.account_id) == target]
        slots = next_slots(
            len(pubs), after=now, times=settings.slot_rules, tz=settings.tz, taken=taken
        )
        for pub, slot in zip(pubs, slots, strict=True):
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


def _rows_of(store: Store, statuses: tuple[S, ...], account: IgAccount | None) -> list[Publication]:
    rows = store.list_publications(statuses)
    if account is None:
        return rows
    owner = account_of(store)
    return [p for p in rows if owner(p.account_id) == account.id]


def pause_queue(store: Store, account: IgAccount | None = None) -> int:
    """Ждущие публикации на паузу; начатые не трогаются, их разберёт восстановление.

    С ``account`` только строки этого аккаунта (фича 005, FR-023), без него все.
    """
    queued = _rows_of(store, (S.QUEUED,), account)
    for p in queued:
        store.update_publication(p.id, status=S.PAUSED)
    return len(queued)


def resume_queue(store: Store, account: IgAccount | None = None) -> int:
    paused = _rows_of(store, (S.PAUSED,), account)
    for p in paused:
        store.update_publication(p.id, status=S.QUEUED, next_attempt_at=None)
    return len(paused)


# --- проход планировщика -----------------------------------------------------------------


@dataclass
class PassResult:
    published: list[int] = field(default_factory=list)
    failed: list[int] = field(default_factory=list)
    postponed: list[int] = field(default_factory=list)
    busy: list[int] = field(default_factory=list)  # задача пересобирается: возьмём позже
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
    """Один проход ``publish --due``. ``ig_factory(account)`` создаёт клиент аккаунта только
    при работе: у каждого аккаунта свой токен (фича 005, R7).
    """

    store: Store
    settings: Settings
    ig_factory: Callable[[IgAccount | None], Any]
    probe: Callable[[Path], dict[str, Any]]
    notify: Callable[[str], None]
    log: JobLog
    sleep: Callable[[float], None] = time.sleep
    # Обрезка до лимита сторис: (источник, результат, секунд); без неё длинный Reel не режется.
    cut: Callable[[Path, Path, float], Any] | None = None
    # Клиент Telegram (#109); без него создаётся из токена бота при первой отправке.
    tg_factory: Callable[[], Any] | None = None
    # Сжатие Reel под лимит Telegram: (источник, результат, длина в секундах, байт); без него
    # слишком большой Reel уходит как обложка со ссылкой.
    tg_compress: Callable[[Path, Path, float, int], Any] | None = None
    # Клиент YouTube канала аккаунта (#143); без него создаётся из сохранённых ключей.
    yt_factory: Callable[[IgAccount], Any] | None = None
    # Клиент TikTok аккаунта (#164); без него создаётся из сохранённых ключей.
    tt_factory: Callable[[IgAccount], Any] | None = None
    # ffmpeg для подготовки пунктов каруселей и фото-сторис (B3); без него такие посты падают.
    ffmpeg: Any | None = None
    poll_interval_s: float = POLL_INTERVAL_S
    poll_timeout_s: float = POLL_TIMEOUT_S
    _clients: dict[int | None, Any] = field(default_factory=dict, init=False)
    _account: IgAccount | None = field(default=None, init=False)
    _only: int | None = field(default=None, init=False)
    _result: PassResult = field(default_factory=PassResult, init=False)
    _tg_client: Any = field(default=None, init=False)
    _yt_clients: dict[int, Any] = field(default_factory=dict, init=False)
    _tt_clients: dict[int, Any] = field(default_factory=dict, init=False)

    # --- служебное ----------------------------------------------------------------------

    def ig(self) -> Any:
        """Клиент аккаунта, чьи строки сейчас разбираются."""
        account = self._account
        key = account.id if account else None
        if key not in self._clients:
            self._clients[key] = self.ig_factory(account)
        return self._clients[key]

    def _mine(self, pub: Publication, owner: Callable[[int | None], int | None]) -> bool:
        return self._account is not None and owner(pub.account_id) == self._account.id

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
        from reelsclipper.stages.report import (
            tg_by_clip,
            tt_by_clip,
            update_publications,
            yt_by_clip,
        )

        try:
            job = self.store.get_job(pub.job_id)
            pubs = self.store.job_publications(job.id)
            update_publications(
                job,
                self.settings,
                pubs,
                tg_by_clip(self.store, pubs),
                yt_by_clip(self.store, pubs),
                tt_by_clip(self.store, pubs),
            )
        except Exception as exc:  # отчёт не должен ломать публикацию
            self.log.warning("publish.report_failed", pub=pub.id, error=mask(str(exc)))

    def _local(self, when: datetime) -> str:
        return f"{when.astimezone(self.settings.tz):%d.%m %H:%M}"

    # --- проход -------------------------------------------------------------------------

    def run(self, now: datetime | None = None, only: int | None = None) -> PassResult:
        now = now or utcnow()
        self._result = PassResult()
        self._only = only
        moved = replan_if_tz_changed(self.store, self.settings, now)
        if moved:
            self.log.info("publish.replan_tz", tz=self.settings.timezone, moved=moved)
        accounts = self.store.list_accounts()
        if not accounts:
            if self.store.due_publications(now):
                self.log.warning("publish.no_account", status=None)
            return self._result
        owner = account_of(self.store)
        if only is not None:
            # «Опубликовать сейчас»: трогаем только аккаунт этой строки, без чужих токенов.
            try:
                target = owner(self.store.get_publication(only).account_id)
            except StoreError:
                return self._result
            accounts = [a for a in accounts if a.id == target]
        # Аккаунты разбираются по очереди: сбой доступа одного не трогает другие (FR-023).
        for account in accounts:
            self._account = account
            if account.status != IgAccountStatus.ACTIVE:
                if any(self._mine(p, owner) for p in self.store.due_publications(now)):
                    self.log.warning(
                        "publish.no_account", account=account.username, status=account.status
                    )
                continue
            try:
                if not self._check_token(now):
                    continue
                self._probe_token(now)
                for pub in self._recoverable(now, only):
                    if self._mine(pub, owner):
                        self._recover(pub, now)
                if only is None:
                    self._catch_up(now, owner)
                for pub in self.store.due_publications(now):
                    if (only is None or pub.id == only) and self._mine(pub, owner):
                        self._publish(pub, now)
                if only is None:
                    self._stories(now)
                    self._posts(now)
                    self._dm(now)
            except _Stop:
                self._result.paused = True
        self._account = None
        # Telegram после всех аккаунтов: медленная загрузка файла не задерживает Instagram.
        self.run_telegram(now, only)
        self.run_youtube(now, only)
        self.run_tiktok(now, only)
        if self._result.published and not self.store.list_publications((S.QUEUED,)):
            self._owner("queue_empty", "Очередь публикаций пуста: больше Reels на очереди нет.")
        return self._result

    def _recoverable(self, now: datetime, only: int | None) -> list[Publication]:
        return [
            p
            for p in self.store.list_publications(INFLIGHT)
            if (only is None or p.id == only)
            and (p.next_attempt_at is None or p.next_attempt_at <= now)
        ]

    # --- догон (US3, FR-023, research.md R7) ---------------------------------------------

    def _catch_up(self, now: datetime, owner: Callable[[int | None], int | None]) -> None:
        """ПК был выключен: пропущенные слоты выходят по одному через ``catchup_gap_min``.

        Догон считается по аккаунту: у каждого свой лимит и свои слоты (фича 005).
        """
        queued = [p for p in self.store.list_publications((S.QUEUED,)) if self._mine(p, owner)]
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
        self.log.info(
            "publish.catch_up",
            account=self._account and self._account.username,
            missed=len(plan.catch_up),
            shifted=len(plan.shifted),
        )

    # --- токен (T038, FR-013) -----------------------------------------------------------

    def _check_token(self, now: datetime) -> bool:
        assert self._account is not None
        account = self.store.get_account(self._account.id)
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
                        account.id,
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
            name = f" @{account.username}" if len(self.store.list_accounts()) > 1 else ""
            text = (
                f"Доступ к Instagram{name} истекает через {days} дн. Запусти reelsclipper ig login."
            )
            self.notify(text)
            self._owner("token", text)
            self.store.update_account(account.id, last_warned_at=now)
        self._account = account
        return True

    def _probe_token(self, now: datetime) -> None:
        """Раз в сутки спрашивает API, жив ли токен (#134), не дожидаясь сорванной публикации."""
        assert self._account is not None and self._account.id is not None
        account = self.store.get_account(self._account.id)
        if account is None or account.id is None or not health.due_for_check(account, now):
            return
        try:
            self.ig().publishing_limit()
        except IgAuthError as exc:
            self.store.set_token_check(account.id, now, error_phrase(exc))
            self._lose_access(exc)
            raise _Stop from None
        except Exception as exc:  # сеть, лимит, сбой разбора: токен не обвиняем, проход не рвём
            self.log.warning("publish.token_probe_failed", error=mask(str(exc)))
            return
        self.store.set_token_check(account.id, now, None)

    def _dm(self, now: datetime) -> None:
        """Автоответ в Директе (#172). Сбой Директа не трогает публикацию."""
        account = self._account
        if account is None or account.id is None:
            return
        from reelsclipper import dm

        try:
            if not dm.enabled(self.store, account.id):
                return
            res = dm.run_account(
                self.store,
                self.ig(),
                account,
                now,
                notify=lambda text: self._owner("dm_human", text),
            )
            if res.replied or res.failed or res.problem:
                self.log.info(
                    "dm.pass",
                    account=account.username,
                    replied=res.replied,
                    failed=res.failed,
                    problem=res.problem,
                )
        except Exception as exc:
            self.log.warning("dm.error", account=account.username, error=mask(str(exc)))

    def _owner(self, event: str, text: str) -> None:
        """Копия события владельцу в Telegram (#133); сбой не влияет на публикацию."""
        owner_notify.dispatch(self.store, self.settings, event, text, log=self.log)

    def _lose_access(self, exc: BaseException) -> None:
        code = getattr(exc, "code", None)
        status = IgAccountStatus.EXPIRED if code in (None, 190) else IgAccountStatus.REVOKED
        account = self._account
        if account is not None and self.store.get_account(account.id) is not None:
            self.store.set_account_status(status, account.id)
        n = pause_queue(self.store, account)
        self.log.error(
            "publish.paused",
            account=account and account.username,
            error=error_phrase(exc),
            paused=n,
        )
        text = pause_text(account, len(self.store.list_accounts()) > 1)
        self.notify(text)
        self._owner("token", text)
        self._result.paused = True

    # --- публикация одного клипа --------------------------------------------------------

    def _publish(self, pub: Publication, now: datetime) -> None:
        try:
            if self._warmup_defer(pub, now):
                return
            job, asset = self._job_asset(pub)
            used, total = self.ig().publishing_limit()
            if used >= total:
                self._postpone(pub, now)
                return
            # Замок задачи: обрезка, баннеры и пересборка Reel не меняют файл, пока он
            # уходит в Instagram. Правка проверяет статус под этим же замком, поэтому после
            # перехода в UPLOADING она уже откажет; замок нужен только на сам переход.
            with job_lock(job.job_dir) as got:
                if not got:
                    self.log.info("publish.job_busy", pub=pub.id, job=pub.job_id)
                    self._result.busy.append(pub.id)
                    return  # строка остаётся в очереди, следующий проход возьмёт её
                job, asset = self._job_asset(pub)
                reel = job.job_dir / asset.file
                if not reel.exists():
                    raise FileNotFoundError(reel)
                problems = publish_problems(self.probe(reel), reel.stat().st_size, asset.caption)
                if problems:
                    raise _Unfit("; ".join(problems))
                pub = self._set(
                    pub, status=S.UPLOADING, started_at=now, container_id=None, error=None
                )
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
        self._plan_story(pub, when)
        try:
            self._plan_telegram(pub, when)
        except Exception as exc:  # Telegram не должен влиять на уже опубликованный Reel
            self.log.warning("telegram.plan_failed", pub=pub.id, error=mask(str(exc)))
        try:
            self._plan_youtube(pub, when)
        except Exception as exc:  # YouTube не должен влиять на уже опубликованный Reel
            self.log.warning("youtube.plan_failed", pub=pub.id, error=mask(str(exc)))
        try:
            self._plan_tiktok(pub, when)
        except Exception as exc:  # TikTok не должен влиять на уже опубликованный Reel
            self.log.warning("tiktok.plan_failed", pub=pub.id, error=mask(str(exc)))
        self.log.info("publish.done", pub=pub.id, media=media_id, permalink=link)
        self._report(pub)
        if pub.caught_up:
            left = sum(1 for p in self.store.list_publications((S.QUEUED,)) if p.caught_up)
            text = f"Пропущенная публикация вышла сейчас: «{asset.hook}». Ещё в догоне: {left}."
        else:
            text = f"Reel опубликован: «{asset.hook}». {link}".rstrip()
        self.notify(text)
        self._owner("published", text)

    # --- кросспостинг в Telegram (#109) ---------------------------------------------------

    def _plan_telegram(self, pub: Publication, when: datetime) -> None:
        """К новому Reel аккаунта с привязанным каналом ставится одна отправка в канал."""
        account = self._account and self.store.get_account(self._account.id)
        if account is None or not account.tg_chat_id or account.tg_linked_at is None:
            return
        if when < account.tg_linked_at:
            return  # вышло раньше привязки канала
        if self.store.add_tg_post(pub.id, account.tg_chat_id):
            self.log.info("telegram.planned", pub=pub.id, chat=account.tg_chat_id)

    def run_telegram(self, now: datetime, only: int | None = None) -> None:
        """Отправляет в каналы ожидающие Reels. Сбой Telegram не трогает Instagram.

        Строка в статусе «отправляется» осталась от прерванного прохода: файл мог уйти,
        поэтому автоматически не повторяется, владелец решает сам (``tg send``).
        """
        for post in self.store.list_tg_posts((TgStatus.PENDING, TgStatus.SENDING)):
            if only is not None and post.publication_id != only:
                continue
            try:
                if post.status == TgStatus.SENDING:
                    self._tg_failed(
                        post, "отправка прервалась: проверь канал и отправь заново (tg send)"
                    )
                else:
                    self._tg_send(post, now)
            except Exception as exc:  # Telegram никогда не ломает проход публикации
                self.log.warning("telegram.error", post=post.id, error=mask(str(exc)))

    def _tg(self) -> Any:
        if self._tg_client is None:
            if self.tg_factory is not None:
                self._tg_client = self.tg_factory()
            else:
                from reelsclipper import telegram

                self._tg_client = telegram.make_client(self.settings)
        return self._tg_client

    def _tg_send(self, post: TgPost, now: datetime) -> None:
        pub = self.store.get_publication(post.publication_id)
        try:
            job, asset = self._job_asset(pub)
            reel = job.job_dir / asset.file
            if not reel.exists():
                raise FileNotFoundError(reel)
            client = self._tg()
            post = self.store.update_tg_post(post.id, status=TgStatus.SENDING, error=None)
            caption = tg_caption(asset.caption, pub.permalink)
            cover = job.job_dir / asset.cover_preview
            video, why = self._tg_video(reel, job.job_dir, asset)
            if video is not None:
                message_id = client.send_video(post.chat_id, video, caption, cover)
            elif cover.exists():
                message_id = client.send_photo(post.chat_id, cover, caption)
            else:
                message_id = client.send_text(post.chat_id, caption)
        except Exception as exc:
            self._tg_failed(post, str(exc) or type(exc).__name__)
            return
        self.store.update_tg_post(
            post.id, status=TgStatus.SENT, message_id=message_id, sent_at=now, error=why
        )
        if why:
            self.notify(f"В Telegram ушёл пост без видео: {self._hook(pub)}. {why}")
        self.log.info("telegram.sent", pub=pub.id, chat=post.chat_id, message=message_id)
        self._report(pub)

    def _tg_video(
        self, reel: Path, job_dir: Path, asset: PublishAsset
    ) -> tuple[Path | None, str | None]:
        """Файл для Telegram: сам Reel, облегчённая копия или ``None`` (тогда обложка).

        Второй элемент: почему вместо видео уходит обложка (``None``, если видео есть).
        """
        limit = VIDEO_MAX_BYTES
        if reel.stat().st_size <= limit:
            return reel, None
        small = reel.with_name(f"tg_{reel.name}")
        if (
            small.exists()
            and small.stat().st_mtime >= reel.stat().st_mtime
            and small.stat().st_size <= limit
        ):
            return small, None
        if self.tg_compress is None:
            return None, f"файл {reel.stat().st_size / 1e6:.0f} МБ больше лимита Telegram 50 МБ"
        part = small.with_name(f"{small.stem}.{os.getpid()}.part.mp4")
        try:
            self.tg_compress(reel, part, asset.duration_s, VIDEO_TARGET_BYTES)
            if part.stat().st_size > limit:
                part.unlink(missing_ok=True)
                return None, "после сжатия видео всё ещё больше 50 МБ"
            os.replace(part, small)  # в кеше только целая копия
        except Exception as exc:
            part.unlink(missing_ok=True)
            return None, f"видео не сжать до 50 МБ ({' '.join(mask(str(exc)).split())})"
        finally:
            part.unlink(missing_ok=True)
        self.log.info("telegram.compressed", src=reel.name, mb=round(small.stat().st_size / 1e6, 1))
        return small, None

    def _tg_failed(self, post: TgPost, reason: str) -> None:
        reason = " ".join(mask(reason).split())
        self.store.update_tg_post(post.id, status=TgStatus.FAILED, error=reason)
        self.log.warning("telegram.failed", pub=post.publication_id, error=reason)
        with contextlib.suppress(Exception):
            self._report(self.store.get_publication(post.publication_id))
        hook = self._hook(self.store.get_publication(post.publication_id))
        self.notify(
            f"Reel не ушёл в Telegram: {hook}. {reason}. "
            f"Повтор: reelsclipper tg send {post.publication_id}"
        )

    # --- TikTok (#164) ------------------------------------------------------------------

    def _plan_tiktok(self, pub: Publication, when: datetime) -> None:
        """К новому Reel аккаунта с привязанным TikTok ставится одна отправка."""
        account = self._account and self.store.get_account(self._account.id)
        if account is None or not account.tt_open_id or account.tt_linked_at is None:
            return
        if when < account.tt_linked_at:
            return  # вышло раньше привязки
        if self.store.add_tt_post(pub.id, account.tt_open_id, account.tt_mode):
            self.log.info("tiktok.planned", pub=pub.id, mode=account.tt_mode)

    def run_tiktok(self, now: datetime, only: int | None = None) -> None:
        """Отправляет в TikTok ожидающие Reels. Сбой TikTok не трогает остальные площадки.

        Строка «отправляется» осталась от прерванного прохода: видео могло уйти, поэтому
        автоматически не повторяется, владелец решает сам (``tt send``).
        """
        for post in self.store.list_tt_posts((TtStatus.PENDING, TtStatus.SENDING)):
            if only is not None and post.publication_id != only:
                continue
            try:
                if post.status == TtStatus.SENDING:
                    self._tt_failed(
                        post, "отправка прервалась: проверь TikTok и отправь заново (tt send)"
                    )
                else:
                    self._tt_send(post, now)
            except Exception as exc:  # TikTok никогда не ломает проход публикации
                self.log.warning("tiktok.error", post=post.id, error=mask(str(exc)))

    def _tt(self, account: IgAccount) -> Any:
        assert account.id is not None
        if account.id not in self._tt_clients:
            if self.tt_factory is not None:
                self._tt_clients[account.id] = self.tt_factory(account)
            else:
                from reelsclipper import tiktok

                self._tt_clients[account.id] = tiktok.make_client(self.settings, account)
        return self._tt_clients[account.id]

    def _tt_skip(self, post: TtPost, reason: str) -> None:
        self.store.update_tt_post(post.id, status=TtStatus.SKIPPED, error=reason)
        self.log.info("tiktok.skipped", pub=post.publication_id, reason=reason)
        with contextlib.suppress(Exception):
            self._report(self.store.get_publication(post.publication_id))

    def _tt_send(self, post: TtPost, now: datetime) -> None:
        pub = self.store.get_publication(post.publication_id)
        account = self.store.get_account(account_of(self.store)(pub.account_id))
        try:
            if account is None or not account.tt_open_id:
                raise TikTokError("У аккаунта нет TikTok", "other")
            if account.tt_problem:
                # Проблема уже известна и владелец уведомлён: без повторных событий token.
                raise TikTokError(account.tt_problem, "paused")
            if post.open_id != account.tt_open_id or post.mode != account.tt_mode:
                raise TikTokError(
                    "аккаунт или режим TikTok сменился после постановки: отправь заново (tt send)",
                    "other",
                )
            job, asset = self._job_asset(pub)
            reel = job.job_dir / asset.file
            if not reel.exists():
                raise FileNotFoundError(reel)
            mode = account.tt_mode
            # Лимиты проверяются до загрузки (конституция, принцип V).
            used = self.store.count_tt_sent_since(
                account.tt_open_id, mode, now - timedelta(hours=24)
            )
            if used >= TT_DAILY[mode]:
                self.log.info("tiktok.quota_wait", pub=pub.id)
                day = f"{now:%Y-%m-%d}"
                if self.store.pref_get("tt_quota_notified") != day:
                    self.store.pref_set("tt_quota_notified", day)
                    self.notify(
                        f"Суточный лимит TikTok ({TT_DAILY[mode]}) исчерпан: "
                        "оставшиеся Reels уйдут, когда лимит освободится."
                    )
                return
            client = self._tt(account)
            creator = None
            if mode == "direct":
                creator = client.creator()
                if account.tt_privacy not in creator.privacy_options:
                    raise TikTokError(
                        f"Приватность {account.tt_privacy} недоступна этому автору "
                        f"(доступно: {', '.join(creator.privacy_options) or 'ничего'}): tt privacy",
                        "other",
                    )
                if creator.max_duration_s and asset.duration_s > creator.max_duration_s:
                    self._tt_skip(
                        post,
                        f"Reel {asset.duration_s:.0f} с длиннее лимита автора "
                        f"({creator.max_duration_s} с)",
                    )
                    return
            post = self.store.update_tt_post(
                post.id, status=TtStatus.SENDING, error=None, attempts=post.attempts + 1
            )
            publish_id, upload_url = client.init(
                reel,
                mode=mode,
                caption=asset.caption,
                privacy=account.tt_privacy,
                creator=creator,
            )
            post = self.store.update_tt_post(post.id, publish_id=publish_id)
            client.send(upload_url, reel)
            try:
                client.wait_done(publish_id)
            except TikTokError as exc:
                # Файл уже у TikTok: сбой только опроса статуса не должен давать дубль при повторе.
                if exc.kind not in ("net", "other"):
                    raise
                self.log.warning("tiktok.status_unknown", pub=pub.id, error=mask(str(exc)))
        except Exception as exc:
            self._tt_failed(
                post, str(exc) or type(exc).__name__, getattr(exc, "kind", None), account
            )
            return
        self.store.update_tt_post(post.id, status=TtStatus.SENT, sent_at=now)
        self.log.info("tiktok.sent", pub=pub.id, mode=mode, publish=post.publish_id)
        if mode == "draft":
            # API не принимает подпись в черновике: владелец получает её для вставки в TikTok.
            self._owner(
                "published",
                f"Reel ждёт в TikTok (@{account.username}): открой уведомление в приложении "
                f"и опубликуй. Подпись:\n{asset.caption}",
            )
        self._report(pub)

    def _tt_failed(
        self, post: TtPost, reason: str, kind: str | None = None, account: IgAccount | None = None
    ) -> None:
        reason = " ".join(mask(reason).split())
        self.store.update_tt_post(post.id, status=TtStatus.FAILED, error=reason)
        self.log.warning("tiktok.failed", pub=post.publication_id, error=reason)
        if kind == "auth" and account is not None and account.id is not None:
            self.store.set_tt_problem(account.id, reason)
            self._owner("token", f"TikTok @{account.username}: {reason}")
        with contextlib.suppress(Exception):
            self._report(self.store.get_publication(post.publication_id))
        hook = self._hook(self.store.get_publication(post.publication_id))
        text = (
            f"Reel не ушёл в TikTok: {hook}. {reason}. "
            f"Повтор: reelsclipper tt send {post.publication_id}"
        )
        self.notify(text)
        self._owner("publish_failed", text)

    # --- Shorts на YouTube (#143) -------------------------------------------------------

    def _plan_youtube(self, pub: Publication, when: datetime) -> None:
        """К новому Reel аккаунта с привязанным каналом ставится одна отправка на канал."""
        account = self._account and self.store.get_account(self._account.id)
        if account is None or not account.yt_channel_id or account.yt_linked_at is None:
            return
        if when < account.yt_linked_at:
            return  # вышло раньше привязки канала
        if self.store.add_yt_post(pub.id, account.yt_channel_id):
            self.log.info("youtube.planned", pub=pub.id, channel=account.yt_channel_id)

    def run_youtube(self, now: datetime, only: int | None = None) -> None:
        """Отправляет на каналы ожидающие Reels. Сбой YouTube не трогает Instagram и Telegram.

        Строка «отправляется» осталась от прерванного прохода: видео могло уйти, поэтому
        автоматически не повторяется, владелец решает сам (``yt send``).
        """
        for post in self.store.list_yt_posts((YtStatus.PENDING, YtStatus.SENDING)):
            if only is not None and post.publication_id != only:
                continue
            try:
                if post.status == YtStatus.SENDING:
                    self._yt_failed(
                        post, "отправка прервалась: проверь канал и отправь заново (yt send)"
                    )
                else:
                    self._yt_send(post, now)
            except Exception as exc:  # YouTube никогда не ломает проход публикации
                self.log.warning("youtube.error", post=post.id, error=mask(str(exc)))

    def _yt(self, account: IgAccount) -> Any:
        assert account.id is not None
        if account.id not in self._yt_clients:
            if self.yt_factory is not None:
                self._yt_clients[account.id] = self.yt_factory(account)
            else:
                from reelsclipper import youtube

                self._yt_clients[account.id] = youtube.make_client(self.settings, account)
        return self._yt_clients[account.id]

    def _yt_skip(self, post: YtPost, reason: str) -> None:
        self.store.update_yt_post(post.id, status=YtStatus.SKIPPED, error=reason)
        self.log.info("youtube.skipped", pub=post.publication_id, reason=reason)
        with contextlib.suppress(Exception):
            self._report(self.store.get_publication(post.publication_id))

    def _yt_send(self, post: YtPost, now: datetime) -> None:
        pub = self.store.get_publication(post.publication_id)
        account = self.store.get_account(account_of(self.store)(pub.account_id))
        try:
            if account is None or not account.yt_channel_id:
                raise YouTubeError("У аккаунта нет канала YouTube", "other")
            if account.yt_problem:
                # Проблема уже известна и владелец уведомлён: без повторных событий token.
                raise YouTubeError(account.yt_problem, "paused")
            if post.channel_id != account.yt_channel_id:
                raise YouTubeError(
                    "канал аккаунта сменился после постановки: отправь заново (yt send)", "other"
                )
            job, asset = self._job_asset(pub)
            reel = job.job_dir / asset.file
            if not reel.exists():
                raise FileNotFoundError(reel)
            # Ограничения проверяются до загрузки (конституция, принцип V).
            if asset.duration_s > SHORT_MAX_S:
                self._yt_skip(post, f"Reel {asset.duration_s:.0f} с длиннее 3 минут, это не Short")
                return
            if self.store.count_yt_sent_since(now - timedelta(hours=24)) >= DAILY_UPLOADS:
                # До загрузки: строка остаётся в очереди и уйдёт, когда окно освободится.
                self.log.info("youtube.quota_wait", pub=pub.id)
                day = f"{now:%Y-%m-%d}"
                if self.store.pref_get("yt_quota_notified") != day:
                    self.store.pref_set("yt_quota_notified", day)
                    self.notify(
                        f"Суточный лимит {DAILY_UPLOADS} загрузок на YouTube исчерпан: "
                        "оставшиеся Shorts уйдут, когда лимит освободится."
                    )
                return
            client = self._yt(account)
            post = self.store.update_yt_post(
                post.id, status=YtStatus.SENDING, error=None, attempts=post.attempts + 1
            )
            session = client.start_upload(
                reel,
                title=clamp_title(asset.hook),
                description=clamp_description(asset.caption),
                privacy=account.yt_privacy,
                category=account.yt_category,
            )
            video_id = client.send(session, reel)
        except Exception as exc:
            self._yt_failed(
                post, str(exc) or type(exc).__name__, getattr(exc, "kind", None), account
            )
            return
        self.store.update_yt_post(post.id, status=YtStatus.SENT, video_id=video_id, sent_at=now)
        self.log.info("youtube.sent", pub=pub.id, channel=post.channel_id, video=video_id)
        self._report(pub)

    def _yt_failed(
        self, post: YtPost, reason: str, kind: str | None = None, account: IgAccount | None = None
    ) -> None:
        reason = " ".join(mask(reason).split())
        self.store.update_yt_post(post.id, status=YtStatus.FAILED, error=reason)
        self.log.warning("youtube.failed", pub=post.publication_id, error=reason)
        if kind == "auth" and account is not None and account.id is not None:
            self.store.set_yt_problem(account.id, reason)
            self._owner("token", f"YouTube @{account.username}: {reason}")
        with contextlib.suppress(Exception):
            self._report(self.store.get_publication(post.publication_id))
        hook = self._hook(self.store.get_publication(post.publication_id))
        text = (
            f"Reel не ушёл на YouTube: {hook}. {reason}. "
            f"Повтор: reelsclipper yt send {post.publication_id}"
        )
        self.notify(text)
        self._owner("publish_failed", text)

    # --- автосторис (#116) ---------------------------------------------------------------

    def _plan_story(self, pub: Publication, when: datetime) -> None:
        """К новому Reel аккаунта с включённым автосторис ставится одна сторис."""
        account = self._account and self.store.get_account(self._account.id)
        if account is None or not account.stories_enabled:
            return
        due = when + timedelta(minutes=self.settings.story_delay_min)
        if self.store.add_story(pub.id, account.id, due):
            self.log.info("story.planned", pub=pub.id, account=account.username, due=due)

    def _stories(self, now: datetime) -> None:
        """Сторис текущего аккаунта: незавершённые разбираются, наступившие выходят."""
        account = self._account and self.store.get_account(self._account.id)
        if account is None:
            return
        open_ = (SS.QUEUED, SS.UPLOADING, SS.PUBLISHING)
        for st in self.store.list_stories(open_):
            if st.account_id != account.id:
                continue
            if not account.stories_enabled:
                self.store.update_story(st.id, status=SS.SKIPPED, error="автосторис отключены")
                continue
            if st.next_attempt_at is not None and st.next_attempt_at > now:
                continue
            if st.status == SS.QUEUED and st.due_at > now:
                continue
            self._story(st, now)

    def _story(self, st: Story, now: datetime) -> None:
        try:
            if now - st.due_at > STORY_GIVE_UP:
                self.store.update_story(st.id, status=SS.SKIPPED, error="пропущена: слишком поздно")
                return
            if st.container_id and st.status == SS.PUBLISHING:
                st = self._story_resume(st)
            elif st.status != SS.QUEUED:
                # Сбой посреди загрузки: файл мог уйти не весь, начинаем с нового контейнера.
                st = self.store.update_story(st.id, status=SS.QUEUED, container_id=None)
            if st.status == SS.QUEUED:
                st = self._story_upload(st)
            if st.status == SS.PUBLISHING:
                self._story_publish(st, now)
        except _Stop:
            raise
        except Exception as exc:
            self._story_failed(st, exc, now)

    def _story_resume(self, st: Story) -> Story:
        """Прерванную публикацию сторис не дублируем: сначала смотрим статус контейнера."""
        assert st.container_id is not None
        code = self.ig().container_status(st.container_id)[0].upper()
        if code == "PUBLISHED":
            self.log.info("story.done", story=st.id, media=None)
            return self.store.update_story(
                st.id, status=SS.PUBLISHED, published_at=utcnow(), error=None
            )
        if code == "FINISHED":
            return st
        if code in ("ERROR", "EXPIRED"):
            return self.store.update_story(st.id, status=SS.QUEUED, container_id=None)
        # Контейнер ещё обрабатывается: ждём, новый не создаём (иначе возможен дубль).
        raise IgTransientError("Instagram ещё обрабатывает сторис")

    def _story_file(self, pub: Publication) -> tuple[Path, bool]:
        """Файл сторис: тот же ролик, что ушёл в Reel; длиннее лимита обрезается с начала."""
        job, asset = self._job_asset(pub)
        reel = job.job_dir / asset.file
        if not reel.exists():
            raise FileNotFoundError(reel)
        duration = float(self.probe(reel).get("format", {}).get("duration") or 0)
        if duration < STORY_MIN_S:
            raise _Unfit(f"ролик {duration:.1f} с, сторис от 3 с")
        limit = float(self.settings.story_max_s)
        if duration > limit:
            if self.cut is None:
                raise _Unfit(f"ролик {duration:.0f} с, сторис до {limit:.0f} с")
            dest = job.job_dir / f"story_{pub.clip_index}.mp4"
            try:
                self.cut(reel, dest, limit - STORY_TAIL_S)
            except BaseException:
                dest.unlink(missing_ok=True)
                raise
            return dest, True
        return reel, False

    def _story_upload(self, st: Story) -> Story:
        used, total = self.ig().publishing_limit()
        if used >= total:
            # Суточный лимит занят: сторис ждёт, это не сбой и не попытка.
            self.store.update_story(
                st.id, next_attempt_at=utcnow() + timedelta(hours=1), error="суточный лимит"
            )
            self.log.info("story.quota", story=st.id)
            return st
        pub = self.store.get_publication(st.publication_id)
        path, temp = self._story_file(pub)
        try:
            if path.stat().st_size > STORY_MAX_BYTES:
                raise _Unfit(f"файл {path.stat().st_size / 1e6:.0f} МБ, сторис до 100 МБ")
            container_id = self.ig().create_story_container()
            st = self.store.update_story(st.id, status=SS.UPLOADING, container_id=container_id)
            client = self.ig()
            client.on_upload_progress = None
            client.upload(container_id, path)
        finally:
            if temp:
                path.unlink(missing_ok=True)
        waited = 0.0
        while True:
            code, detail = self.ig().container_status(container_id)
            code = code.upper()
            if code == "FINISHED":
                break
            if code in ("ERROR", "EXPIRED"):
                raise IgTransientError(f"Instagram не обработал сторис: {detail or code}")
            if waited >= self.poll_timeout_s:
                raise IgTransientError("Instagram слишком долго обрабатывает сторис")
            self.sleep(self.poll_interval_s)
            waited += self.poll_interval_s
        return self.store.update_story(st.id, status=SS.PUBLISHING)

    def _story_publish(self, st: Story, now: datetime) -> None:
        assert st.container_id is not None
        media_id = self.ig().publish(st.container_id)
        self.store.update_story(
            st.id, status=SS.PUBLISHED, media_id=media_id, published_at=utcnow(), error=None
        )
        self.log.info("story.done", story=st.id, media=media_id)
        name = f" @{self._account.username}" if self._account else ""
        self.notify(f"Сторис{name} опубликована.")

    def _story_failed(self, st: Story, exc: BaseException, now: datetime) -> None:
        if isinstance(exc, IgAuthError):
            if st.status != SS.PUBLISHING:
                self.store.update_story(st.id, status=SS.QUEUED, container_id=None)
            self._lose_access(exc)
            raise _Stop from None
        attempts = st.attempts + 1
        fatal = classify_error(exc) == ErrorKind.FATAL
        phrase = error_phrase(exc)
        if fatal or attempts >= STORY_ATTEMPTS:
            self.store.update_story(
                st.id, status=SS.FAILED, attempts=attempts, container_id=None, error=phrase
            )
            self.log.error("story.failed", story=st.id, error=phrase)
            self.notify(f"Сторис не вышла: {phrase}")
            return
        # Ответ publish мог потеряться при уже вышедшей сторис: контейнер сохраняем, и
        # повтор сверит его статус (_story_resume), а не выложит вторую сторис.
        keep = st.status == SS.PUBLISHING and st.container_id is not None
        self.store.update_story(
            st.id,
            status=SS.PUBLISHING if keep else SS.QUEUED,
            attempts=attempts,
            container_id=st.container_id if keep else None,
            next_attempt_at=now + STORY_RETRY * attempts,
            error=phrase,
        )
        self.log.warning("story.retry", story=st.id, attempts=attempts, error=phrase)

    # --- карусели и фото-сторис (B3, #154) -----------------------------------------------

    def _posts(self, now: datetime) -> None:
        """Посты текущего аккаунта: незавершённые разбираются, наступившие выходят."""
        account = self._account and self.store.get_account(self._account.id)
        if account is None:
            return
        for post in self.store.list_posts((PS.QUEUED, PS.UPLOADING, PS.PUBLISHING), account.id):
            if post.status == PS.QUEUED and post.slot_at > now:
                continue
            self._post(post, now)

    def _post(self, post: Post, now: datetime) -> None:
        try:
            if post.container_id and post.status == PS.PUBLISHING:
                post = self._post_resume(post)
            elif post.status != PS.QUEUED:
                # Сбой посреди загрузки: часть файлов могла уйти, начинаем с новых контейнеров.
                self.store.clear_post_containers(post.id)
                post = self.store.update_post(post.id, status=PS.QUEUED, container_id=None)
            if post.status == PS.QUEUED:
                post = self._post_upload(post)
            if post.status == PS.PUBLISHING:
                self._post_publish(post)
        except _Stop:
            raise
        except Exception as exc:
            self._post_failed(post, exc)

    def _post_resume(self, post: Post) -> Post:
        """Прерванную публикацию не дублируем: сначала смотрим статус контейнера."""
        assert post.container_id is not None
        code = self.ig().container_status(post.container_id)[0].upper()
        if code == "PUBLISHED":
            self.log.info("post.done", post=post.id, media=None)
            return self.store.update_post(
                post.id, status=PS.PUBLISHED, published_at=utcnow(), error=None
            )
        if code == "FINISHED":
            return post
        if code in ("ERROR", "EXPIRED"):
            self.store.clear_post_containers(post.id)
            return self.store.update_post(post.id, status=PS.QUEUED, container_id=None)
        raise IgTransientError("Instagram ещё обрабатывает пост")

    def _wait_container(self, container_id: str, what: str) -> None:
        waited = 0.0
        while True:
            code, detail = self.ig().container_status(container_id)
            code = code.upper()
            if code == "FINISHED":
                return
            if code in ("ERROR", "EXPIRED"):
                raise IgTransientError(f"Instagram не обработал {what}: {detail or code}")
            if waited >= self.poll_timeout_s:
                raise IgTransientError(f"Instagram слишком долго обрабатывает {what}")
            self.sleep(self.poll_interval_s)
            waited += self.poll_interval_s

    def _post_upload(self, post: Post) -> Post:
        used, total = self.ig().publishing_limit()
        if used >= total:
            self.log.info("post.quota", post=post.id)
            return post  # суточный лимит занят: ждём следующего прохода, это не сбой
        if self.ffmpeg is None:
            raise _Unfit("нет ffmpeg для подготовки файлов")
        paths = posts.prepare(self.settings, post, self.ffmpeg)
        for path in paths:
            if path.stat().st_size > POST_MAX_BYTES:
                raise _Unfit(f"{path.name}: {path.stat().st_size / 1e6:.0f} МБ, лимит 100 МБ")
        client = self.ig()
        client.on_upload_progress = None
        if post.kind == PostKind.PHOTO_STORY:
            container_id = client.create_story_container()
            self.store.update_post(post.id, status=PS.UPLOADING, container_id=container_id)
            client.upload(container_id, paths[0])
            self._wait_container(container_id, "сторис")
        else:
            children: list[str] = []
            self.store.update_post(post.id, status=PS.UPLOADING)
            for item, path in zip(post.items, paths, strict=True):
                child = client.create_carousel_item_container()
                self.store.set_post_item_container(item.id, child)
                client.upload(child, path)
                self._wait_container(child, f"пункт {item.position + 1}")
                children.append(child)
            container_id = client.create_carousel_container(children, post.caption)
            self._wait_container(container_id, "карусель")
        return self.store.update_post(post.id, status=PS.PUBLISHING, container_id=container_id)

    def _post_publish(self, post: Post) -> None:
        assert post.container_id is not None
        media_id = self.ig().publish(post.container_id)
        permalink: str | None = None
        if post.kind == PostKind.CAROUSEL:
            with contextlib.suppress(Exception):
                permalink = self.ig().permalink(media_id)
        self.store.update_post(
            post.id,
            status=PS.PUBLISHED,
            media_id=media_id,
            permalink=permalink,
            published_at=utcnow(),
            error=None,
        )
        self.log.info("post.done", post=post.id, media=media_id)
        label = "Карусель" if post.kind == PostKind.CAROUSEL else "Фото-сторис"
        name = f" @{self._account.username}" if self._account else ""
        self.notify(f"{label}{name} опубликована.")
        self._owner(
            "published", f"{label}{name} опубликована." + (f"\n{permalink}" if permalink else "")
        )

    def _post_failed(self, post: Post, exc: BaseException) -> None:
        if isinstance(exc, IgAuthError):
            if post.status != PS.PUBLISHING:
                self.store.clear_post_containers(post.id)
                self.store.update_post(post.id, status=PS.QUEUED, container_id=None)
            self._lose_access(exc)
            raise _Stop from None
        attempts = post.attempts + 1
        phrase = error_phrase(exc)
        keep = post.status == PS.PUBLISHING and post.container_id is not None
        fatal = isinstance(exc, _Unfit | posts.PostError) or classify_error(exc) == ErrorKind.FATAL
        if keep and not fatal and attempts < POST_ATTEMPTS:
            # Ответ publish мог потеряться при уже вышедшем посте: контейнер сохраняем, и
            # следующий проход сверит его статус, а не выложит второй пост.
            self.store.update_post(post.id, attempts=attempts, error=phrase)
            self.log.warning("post.retry", post=post.id, attempts=attempts, error=phrase)
            return
        if keep and post.container_id:
            # Прежде чем признать сбой, сверяем контейнер: publish мог пройти, а ответ пропасть.
            with contextlib.suppress(Exception):
                if self.ig().container_status(post.container_id)[0].upper() == "PUBLISHED":
                    self.store.update_post(
                        post.id, status=PS.PUBLISHED, published_at=utcnow(), error=None
                    )
                    self.log.info("post.done", post=post.id, media=None)
                    return
        self.store.clear_post_containers(post.id)
        self.store.update_post(
            post.id, status=PS.FAILED, attempts=attempts, container_id=None, error=phrase
        )
        self.log.error("post.failed", post=post.id, error=phrase)
        label = "Карусель" if post.kind == PostKind.CAROUSEL else "Фото-сторис"
        self.notify(f"{label} не вышла: {phrase}")
        self._owner("publish_failed", f"{label} не вышла: {phrase}")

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
        text = f"Reel «{self._hook(pub)}» не опубликован: {reason.rstrip('.')}."
        self.notify(text)
        self._owner("publish_failed", text)

    def _warmup_defer(self, pub: Publication, now: datetime) -> bool:
        """Прогрев (#184): норма Reels на сегодня выбрана, строка уходит на ближайший день с местом.

        «Опубликовать сейчас» (``only``) норму не проверяет: это явное решение владельца.
        """
        account = self._account
        if account is None or account.id is None or self._only == pub.id:
            return False
        plan = warmup.load(self.store, account.id)
        if plan is None:
            return False
        owner = account_of(self.store)
        mine = [p for p in self.store.list_publications() if owner(p.account_id) == account.id]
        slot = warmup.reschedule(
            plan,
            mine,
            pub.id,
            now=now,
            rules=self.settings.slot_rules,
            tz=self.settings.tz,
            extra=warmup.extras(self.store, account.id),
        )
        if slot is None:
            return False
        self._set(pub, status=S.QUEUED, slot_at=slot, container_id=None, next_attempt_at=None)
        self._result.postponed.append(pub.id)
        self.log.info("publish.warmup_defer", pub=pub.id, account=account.username, slot_at=slot)
        self.notify(
            f"Прогрев @{account.username}: норма на сегодня выбрана, "
            f"Reel перенесён на {self._local(slot)}."
        )
        return True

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
