"""Логика команд, общая для CLI и окна приложения (фича 003, research.md R6).

Функции возвращают данные и бросают :class:`ServiceError` с фразой для человека и кодом
выхода CLI. Печать и разбор аргументов остаются в ``cli.py``, HTTP в ``gui/server.py``.
Внешние зависимости (клиент Instagram, адаптеры, часы) передаются параметрами, чтобы
тесты подменяли их так же, как раньше в CLI.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from pydantic import ValidationError

from reelsclipper import osscheduler
from reelsclipper.adapters.instagram import IgAccountNotFound
from reelsclipper.config import Settings
from reelsclipper.core.publish_state import error_phrase
from reelsclipper.core.schedule import ScheduleError, parse_when
from reelsclipper.errors import IgAuthError, IgError
from reelsclipper.models import (
    DEFAULT_ACCOUNT,
    JOB_ID_RE,
    CaptionEntry,
    Captions,
    IgAccount,
    IgAccountStatus,
    IgAccountType,
    Job,
    Publication,
    PublicationStatus,
    ScheduleSlot,
)
from reelsclipper.publisher import ACTIVE as ACTIVE_STATUSES
from reelsclipper.publisher import QueueError, next_free_slot, pause_queue, queue_job, resume_queue
from reelsclipper.secrets import delete_token, get_account_token, remember, set_token
from reelsclipper.stages import Adapters, atomic_write_json
from reelsclipper.store import INFLIGHT, JobNotFound, Store, StoreError

EXIT_STAGE = 1
EXIT_ARGS = 2
EXIT_PUBLISH = 5

TYPE_LABELS = {"BUSINESS": "Business", "MEDIA_CREATOR": "Creator"}
TOKEN_DAYS = 60  # токен из панели Meta живёт 60 дней (002 research.md R11)
# Бессрочный ключ (системный пользователь бизнес-портфеля): срок «через 10 лет».
NEVER_DAYS = 3650
QUEUE_LABELS = {
    "queued": "в очереди",
    "uploading": "загрузка",
    "processing": "обработка",
    "publishing": "публикация",
    "published": "опубликован",
    "failed": "ошибка",
    "paused": "пауза",
    "removed": "снят",
}
TG_LABELS = {
    "pending": "ждёт отправки",
    "sending": "отправляется",
    "sent": "отправлен",
    "failed": "ошибка",
}
YT_LABELS = {
    "pending": "ждёт отправки",
    "sending": "отправляется",
    "sent": "на YouTube",
    "failed": "ошибка",
    "skipped": "пропущен",
}
TT_LABELS = {
    "pending": "ждёт отправки",
    "sending": "отправляется",
    "sent": "в TikTok",
    "failed": "ошибка",
    "skipped": "пропущен",
}
KIND_LABELS = {
    "launchd": "macOS LaunchAgent",
    "systemd": "systemd user timer",
    "schtasks": "Планировщик заданий Windows",
}

ClientFactory = Callable[..., Any]


class ServiceError(Exception):
    """Ошибка для человека: одна фраза, код выхода CLI и, если есть, поле ввода."""

    def __init__(self, message: str, code: int = EXIT_ARGS, field: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.field = field


# --- задачи ---------------------------------------------------------------------------


def resolve_job(store: Store, ref: str) -> Job:
    """``JOB``: id задачи, путь к её папке или ``last``."""
    if ref == "last":
        job = store.last_job()
        if job is None:
            raise ServiceError("Задач ещё нет")
        return job
    if JOB_ID_RE.match(ref):
        try:
            return store.get_job(ref)
        except JobNotFound:
            raise ServiceError(f"Задача не найдена: {ref}") from None
    found = store.find_by_dir(Path(ref).expanduser().resolve())
    if found is None:
        found = store.find_by_dir(Path(ref).expanduser())
    if found is None:
        raise ServiceError(f"Задача не найдена: {ref}")
    return found


def _job_runs(settings: Settings, job: Job) -> list[Any]:
    """Живые воркеры задачи; ``run`` ещё без id задачи узнаётся по ссылке."""
    from reelsclipper import worker

    out = []
    for run in worker.list_runs(settings.data_dir):
        if run.status not in worker.ACTIVE:
            continue
        own = run.job_id == job.id
        fresh = run.op == "run" and run.job_id is None and run.args.get("url") == job.url
        if own or fresh:
            out.append(run)
    return out


def delete_job(
    store: Store,
    settings: Settings,
    job: Job,
    stop: Callable[[Path, Any], bool] | None = None,
) -> dict[str, Any]:
    """Удаляет задачу целиком: останавливает её работу, снимает с плана, стирает папку.

    Reels, уже выложенные в Instagram, остаются там. Нельзя удалить, пока Reel этой задачи
    загружается в Instagram: сначала его нужно отменить в «Плане».
    """
    from reelsclipper import worker
    from reelsclipper.locks import is_locked, job_lock_path

    pubs = store.job_publications(job.id)
    busy = [p for p in pubs if p.status in INFLIGHT]
    if busy:
        raise ServiceError(
            f"Reel {busy[0].clip_index} сейчас загружается в Instagram: отмени его в «Плане»",
            EXIT_PUBLISH,
        )
    stop = stop or worker.stop
    for run in _job_runs(settings, job):
        if not stop(settings.data_dir, run):
            raise ServiceError("Не удалось остановить работу задачи, попробуй ещё раз", 1)
    if is_locked(job_lock_path(job.job_dir)):
        raise ServiceError(
            "Задача идёт в другом процессе (например, в терминале): останови его", EXIT_PUBLISH
        )
    published = sum(1 for p in pubs if p.status == PublicationStatus.PUBLISHED)
    store.delete_job(job.id)
    if job.job_dir.name == job.id:  # чужие папки не трогаем
        shutil.rmtree(job.job_dir, ignore_errors=True)
    for run in worker.list_runs(settings.data_dir):
        if run.job_id == job.id:
            worker.forget(settings.data_dir, run.id)
    return {"deleted": job.id, "published_kept": published}


# --- Instagram ------------------------------------------------------------------------


def ig_login(
    settings: Settings,
    token: str,
    client_factory: ClientFactory,
    now: datetime,
    ig_user_id: str | None = None,
) -> tuple[IgAccount, int]:
    """Проверяет токен через ``GET /me``, кладёт его в хранилище секретов.

    ``ig_user_id`` нужен только ключу через Facebook Login, если по нему не найти аккаунт.
    Возвращает аккаунт и число публикаций, снятых с паузы.
    """
    token = (token or "").strip()
    if not token:
        raise ServiceError("Токен пустой", EXIT_ARGS, "token")
    ig_user_id = (ig_user_id or "").strip() or None
    if ig_user_id is not None and not ig_user_id.isdigit():
        raise ServiceError("ID аккаунта Instagram состоит из цифр", EXIT_ARGS, "ig_user_id")
    remember(token)
    client = client_factory(settings, token, ig_user_id)
    try:
        me = client.me()
    except IgAuthError as exc:
        raise ServiceError(
            f"Токен не подошёл: {error_phrase(exc)}", EXIT_PUBLISH, "token"
        ) from None
    except IgAccountNotFound as exc:
        raise ServiceError(str(exc), EXIT_ARGS, "ig_user_id") from None
    except IgError as exc:
        raise ServiceError(f"Instagram не ответил: {error_phrase(exc)}", EXIT_STAGE) from None
    expires_in = _token_expires_in(client)
    username = str(me.get("username") or "")
    kind = str(me.get("account_type") or "")
    if kind not in TYPE_LABELS:
        raise ServiceError(
            f"Аккаунт @{username} личный. Переключи его на Business или Creator "
            "в настройках Instagram.",
            EXIT_ARGS,
            "token",
        )
    ig_user_id = str(me.get("user_id") or me.get("id") or "")
    stored = set_token(token, ig_user_id or None)
    env_token = settings.ig_access_token.get_secret_value() if settings.ig_access_token else ""
    if not stored and env_token != token:
        raise ServiceError(
            "Системного хранилища секретов нет. Положи токен в .env "
            "(REELSCLIPPER_IG_ACCESS_TOKEN) и повтори ig login без --token.",
            EXIT_ARGS,
        )
    account = IgAccount(
        ig_user_id=ig_user_id,
        username=username,
        account_type=IgAccountType(kind),
        token_issued_at=now,
        token_expires_at=now
        + (
            timedelta(days=NEVER_DAYS)
            if expires_in == 0
            else timedelta(seconds=expires_in)
            if expires_in
            else timedelta(days=TOKEN_DAYS)
        ),
    )
    from reelsclipper.templates import ensure_templates

    with Store(settings.db_path) as store:
        account = store.upsert_account(account)
        # Фича 004, R6: шаблоны, созданные до подключения, переходят к первому аккаунту.
        store.move_account_templates(DEFAULT_ACCOUNT, account.account_key)
        # Фича 005: второй и следующие аккаунты получают свой «Стандартный».
        ensure_templates(store, settings, account.account_key)
        resumed = resume_queue(store, account)
    return account, resumed


def _token_expires_in(client: Any) -> int | None:
    """Срок ключа от клиента, если тот его знает (ключи через Facebook Login)."""
    probe = getattr(client, "token_expires_in", None)
    if probe is None:
        return None
    try:
        value = probe()
    except IgError:
        return None
    return value if isinstance(value, int) and value >= 0 else None


def never_expires(account: IgAccount) -> bool:
    return account.token_expires_at - account.token_issued_at >= timedelta(days=NEVER_DAYS - 1)


def ig_logout(settings: Settings) -> int:
    """Выход из основного аккаунта: токен удаляется, его Reels на паузе. Число приостановленных.

    Аккаунт остаётся в списке («войдите заново»); убрать его совсем: ``accounts.remove``.
    """
    with Store(settings.db_path) as store:
        account = store.get_account()
        delete_token(account.ig_user_id if account else None)
        if account is not None:
            delete_token()
            store.set_account_status(IgAccountStatus.REVOKED, account.id)
        return pause_queue(store, account)


def account_token(settings: Settings, account: IgAccount | None) -> str | None:
    """Токен аккаунта (фича 005): свой ключ в хранилище; основной наследует ключ 002."""
    if account is None:
        return None
    return get_account_token(settings, account.ig_user_id, account.is_default)


def get_account(settings: Settings, account_id: int | None = None) -> IgAccount | None:
    """Аккаунт по id; без id основной."""
    if not settings.db_path.exists():
        return None
    with Store(settings.db_path) as store:
        return store.get_account(account_id)


def ig_check(
    settings: Settings,
    client_factory: ClientFactory,
    now: datetime,
    account_id: int | None = None,
) -> tuple[IgAccount, int, int]:
    """Аккаунт (без id основной) активен и может публиковать: аккаунт, использовано и всего
    за сутки.
    """
    account = get_account(settings, account_id)
    if account is None:
        raise ServiceError("Instagram не подключён: reelsclipper ig login", EXIT_PUBLISH)
    token = account_token(settings, account)
    if account.status != IgAccountStatus.ACTIVE or not token:
        raise ServiceError("Доступа нет: reelsclipper ig login", EXIT_PUBLISH)
    if account.token_expires_at <= now:
        raise ServiceError("Доступ истёк: reelsclipper ig login", EXIT_PUBLISH)
    try:
        used, total = client_factory(settings, token, account.ig_user_id).publishing_limit()
    except IgAuthError as exc:
        raise ServiceError(f"Нет права на публикацию: {error_phrase(exc)}", EXIT_PUBLISH) from None
    except IgError as exc:
        raise ServiceError(f"Instagram не ответил: {error_phrase(exc)}", EXIT_STAGE) from None
    return account, int(used), int(total)


# --- расписание (фича 005, US4) ---------------------------------------------------------


def tz_view(settings: Settings, now: datetime) -> dict[str, str]:
    """Часовой пояс ПК для показа: имя и смещение («UTC+03:00»)."""
    off = now.astimezone(settings.tz).strftime("%z")
    return {"name": settings.timezone, "offset": f"UTC{off[:3]}:{off[3:]}" if off else "UTC"}


def schedule_view(settings: Settings, now: datetime, days: int = 14) -> dict[str, Any]:
    """Слоты, пояс ПК, ближайшие ``days`` дат публикации и предупреждения."""
    from itertools import islice

    from reelsclipper.core.schedule import check_slots, format_slot, iter_slots

    slots = settings.slot_rules
    tz = settings.tz
    return {
        "slots": [s.model_dump(mode="json") for s in slots],
        "text": [format_slot(s) for s in slots],
        "tz": tz_view(settings, now),
        "upcoming": [
            f"{t.astimezone(tz):%d.%m %H:%M}" for t in islice(iter_slots(now, slots, tz), days)
        ],
        "warnings": check_slots(slots),
    }


def parse_slots(items: list[Any]) -> list[ScheduleSlot]:
    """Слоты из строк («пн,ср 18:00») или словарей окна; ошибка называет номер слота."""
    from reelsclipper.core.schedule import check_slots, parse_slot

    out: list[ScheduleSlot] = []
    for i, item in enumerate(items, start=1):
        try:
            out.append(
                parse_slot(item) if isinstance(item, str) else ScheduleSlot.model_validate(item)
            )
        except ScheduleError as exc:
            raise ServiceError(f"Слот {i}: {exc}", EXIT_ARGS, f"slots.{i}") from None
        except ValidationError as exc:
            msg = str(exc.errors()[0].get("msg", exc)).removeprefix("Value error, ")
            raise ServiceError(f"Слот {i}: {msg}", EXIT_ARGS, f"slots.{i}") from None
    try:
        check_slots(out)
    except ScheduleError as exc:
        raise ServiceError(str(exc), EXIT_ARGS, "slots") from None
    return out


def schedule_set(
    store: Store | None,
    settings: Settings,
    slots: list[ScheduleSlot],
    now: datetime,
    env: Path,
    drop_timezone: bool = False,
) -> tuple[Settings, int]:
    """Записывает слоты в ``.env`` и перестраивает план по слотам (точное время на месте).

    Возвращает новые настройки и число сдвинутых публикаций.
    """
    import json

    from reelsclipper import envfile
    from reelsclipper.publisher import replan

    raw = json.dumps([s.model_dump(mode="json") for s in slots], ensure_ascii=False)
    before = env.read_bytes() if env.exists() else None
    try:
        envfile.write_patch(
            env,
            {"schedule": raw},
            envfile.current(settings),
            drop=(envfile.TIMEZONE_ENV,) if drop_timezone else (),
        )
    except envfile.SettingsError as exc:
        raise ServiceError(exc.message, EXIT_ARGS, "slots") from None
    new = settings.model_copy(update={"schedule": raw})
    try:
        moved = replan(store, new, now) if store is not None else 0
    except Exception:
        # Слоты в .env и очередь не должны разойтись: возвращаем прежний .env (атомарно,
        # там токены) и раскладываем уже сдвинутые строки обратно по старым слотам.
        if before is None:
            env.unlink(missing_ok=True)
        else:
            tmp = env.with_suffix(".env.tmp")
            tmp.write_bytes(before)
            os.replace(tmp, env)
        if store is not None:
            with contextlib.suppress(Exception):
                replan(store, settings, now)
        raise
    return new, moved


# --- очередь --------------------------------------------------------------------------


def plan_rows(store: Store, pubs: list[Publication]) -> list[dict[str, Any]]:
    """Публикации с хуком и началом описания их Reel-версии."""
    from reelsclipper.stages.prepare import load_asset

    jobs: dict[str, Job | None] = {}
    accounts = {a.id: a for a in store.list_accounts()}
    default = next((a for a in accounts.values() if a.is_default), None)
    rows = []
    for p in pubs:
        if p.job_id not in jobs:
            try:
                jobs[p.job_id] = store.get_job(p.job_id)
            except JobNotFound:
                jobs[p.job_id] = None
        job = jobs[p.job_id]
        asset = load_asset(job, p.clip_index) if job is not None else None
        rows.append(
            {
                "pub": p,
                "hook": asset.hook if asset else "",
                "caption": asset.caption if asset else "",
                "asset": asset,
                "job": job,
                # Фича 005: куда уйдёт Reel; ``NULL`` = основной аккаунт.
                "account": accounts.get(p.account_id) if p.account_id else default,
            }
        )
    return rows


def list_plan(store: Store, show_all: bool = False) -> list[Publication]:
    return store.list_publications(
        None if show_all else (*ACTIVE_STATUSES, PublicationStatus.FAILED)
    )


def queue_add(
    store: Store,
    settings: Settings,
    job: Job,
    now: datetime,
    clips: list[int] | None = None,
    account_id: int | None = None,
) -> list[Publication]:
    try:
        return queue_job(store, settings, job, now, clips, account_id)
    except QueueError as exc:
        raise ServiceError(str(exc)) from None


def publish_upload(
    store: Store, settings: Settings, job: Job, now: datetime
) -> tuple[list[Publication], bool]:
    """Свой ролик после обработки (US5, FR-045): в план по выбору при загрузке.

    Возвращает строки плана и признак «опубликовать сейчас» (саму публикацию запускает
    вызывающий, как ``queue now``). Повторный вызов строки не дублирует.
    """
    from reelsclipper import uploads

    options = uploads.load_options(job)
    if options is None or options.publish == "none":
        return [], False
    account_id = options.account_id
    if account_id is not None and store.get_account(account_id) is None:
        account_id = None  # аккаунт удалили, пока шла обработка: основной
    added = queue_add(store, settings, job, now, None, account_id)
    if not added:
        # Повтор (resume после сбоя): строка уже в плане, досдаём то, что не успели.
        added = [p for p in store.job_publications(job.id) if p.status in ACTIVE_STATUSES]
        waiting = [p for p in added if p.status == PublicationStatus.QUEUED]
        if not waiting:
            return added, False
    else:
        waiting = added
    if options.publish == "at" and options.at is not None and not waiting[0].fixed:
        added = [_set_fixed(store, waiting[0], options.at)]
    return added, options.publish == "now" and bool(waiting)


def check_upload_time(settings: Settings, when: str, now: datetime) -> datetime:
    """Точное время своего ролика проверяется до обработки, а не после неё."""
    try:
        return parse_when(when.replace("T", " "), now, settings.tz)
    except ScheduleError as exc:
        raise ServiceError(str(exc), EXIT_ARGS, "at") from None


def queue_account(
    store: Store, settings: Settings, pub_id: int, account_id: int, now: datetime
) -> Publication:
    """Сменить аккаунт строки плана до начала публикации (фича 005, US3).

    Слот остаётся, если он свободен у нового аккаунта; иначе строка встаёт в его ближайший
    свободный слот после прежнего времени, а точное время снимается.
    """
    from reelsclipper.core.schedule import next_slots
    from reelsclipper.publisher import account_of, taken_slots

    pub = get_pub(store, pub_id)
    ensure_editable(pub)
    target = store.get_account(account_id)
    if target is None:
        raise ServiceError(f"Нет аккаунта {account_id}", EXIT_ARGS, "account_id")
    fields: dict[str, Any] = {"account_id": target.id}
    # Reel на паузе (у прежнего аккаунта истёк ключ) у рабочего аккаунта снова ждёт слот.
    if pub.status == PublicationStatus.PAUSED and target.status == IgAccountStatus.ACTIVE:
        fields |= {"status": PublicationStatus.QUEUED, "next_attempt_at": None}
    taken = taken_slots(store, exclude=pub.id, account_id=target.id)
    if account_of(store)(pub.account_id) != target.id and pub.slot_at in taken:
        (slot,) = next_slots(
            1,
            after=max(now, pub.slot_at),
            times=settings.slot_rules,
            tz=settings.tz,
            taken=taken,
        )
        fields |= {"slot_at": slot, "fixed": False, "next_attempt_at": None}
    changed = store.update_publication_if(pub.id, EDITABLE, **fields)
    if changed is None:
        raise ServiceError(f"Публикация {pub.id} уже загружается, аккаунт не сменить.")
    return changed


def set_clip_account(store: Store, job: Job, index: int, account_id: int | None) -> dict[str, Any]:
    """Аккаунт Reel до постановки в очередь (``CaptionEntry.account_id``, фича 005, US3).

    Если шаблон задачи принадлежит другому аккаунту, ответ несёт ``template_hint``: окно
    предлагает собрать описание по основному шаблону выбранного аккаунта, но само не
    пересобирает.
    """
    from reelsclipper.stages.prepare import captions_path, load_captions

    if not captions_path(job).exists():
        raise ServiceError(f"Сначала подготовь задачу: reelsclipper stage prepare {job.id}")
    account = store.get_account(account_id)
    if account is None:
        raise ServiceError(f"Нет аккаунта {account_id}", EXIT_ARGS, "account_id")
    captions = load_captions(job)
    entry = captions.get(index)
    if entry is None:
        raise ServiceError(f"Клипа {index} нет в задаче {job.id}")
    stored = None if account.is_default and account_id is None else account.id
    clips = [
        c.model_copy(update={"account_id": stored}) if c.index == index else c
        for c in captions.clips
    ]
    atomic_write_json(captions_path(job), Captions(clips=clips))
    out: dict[str, Any] = {"account_id": account.id}
    if account.account_key != job.account_key:
        tpl = store.default_template(account.account_key)
        out["template_hint"] = {
            "account_id": account.id,
            "username": account.username,
            "template_id": tpl.id if tpl else None,
            "template": tpl.name if tpl else None,
        }
    return out


def get_pub(store: Store, pub_id: int) -> Publication:
    try:
        return store.get_publication(pub_id)
    except StoreError:
        raise ServiceError(f"Публикация не найдена: {pub_id}") from None


# Строки, которые можно менять: ещё не начали публиковаться.
EDITABLE = (PublicationStatus.QUEUED, PublicationStatus.PAUSED, PublicationStatus.FAILED)


def ensure_editable(pub: Publication) -> None:
    if pub.status == PublicationStatus.PUBLISHED:
        raise ServiceError(f"Публикация {pub.id} уже вышла, её нельзя менять.")
    if pub.status in INFLIGHT:
        raise ServiceError(f"Публикация {pub.id} загружается прямо сейчас, подожди.")


def queue_move(
    store: Store, settings: Settings, pub_id: int, when: str, now: datetime
) -> Publication:
    pub = get_pub(store, pub_id)
    ensure_editable(pub)
    try:
        slot = parse_when(when, now, settings.tz)
    except ScheduleError as exc:
        raise ServiceError(str(exc), EXIT_ARGS, "when") from None
    return _set_fixed(store, pub, slot)


def _same_account(store: Store, a: int | None, b: int | None) -> bool:
    if a == b:
        return True
    default = store.get_account()
    default_id = default.id if default else None
    return (a or default_id) == (b or default_id)


def _set_fixed(store: Store, pub: Publication, slot: datetime) -> Publication:
    """Точное время (фича 005, R9): строка больше не двигается вместе со слотами."""
    for other in store.list_publications(ACTIVE_STATUSES):
        if (
            other.id != pub.id
            and other.slot_at == slot
            and _same_account(store, other.account_id, pub.account_id)
        ):
            raise ServiceError(
                f"На это время уже стоит публикация {other.id} этого аккаунта", EXIT_ARGS, "at"
            )
    return store.update_publication(pub.id, slot_at=slot, fixed=True, next_attempt_at=None)


def queue_at(
    store: Store, settings: Settings, pub_id: int, when: str | None, now: datetime
) -> Publication:
    """Точное время публикации или (``when=None``) возврат в слоты в конец плана."""
    pub = get_pub(store, pub_id)
    ensure_editable(pub)
    if when is None:
        if not pub.fixed:
            return pub
        slot = next_free_slot(store, settings, now, exclude=pub.id)
        return store.update_publication(pub.id, slot_at=slot, fixed=False, next_attempt_at=None)
    try:
        slot = parse_when(when.replace("T", " "), now, settings.tz)
    except ScheduleError as exc:
        raise ServiceError(str(exc), EXIT_ARGS, "at") from None
    return _set_fixed(store, pub, slot)


def queue_remove(store: Store, pub_id: int) -> Publication:
    pub = get_pub(store, pub_id)
    ensure_editable(pub)
    if pub.status != PublicationStatus.REMOVED:
        pub = store.update_publication(pub.id, status=PublicationStatus.REMOVED)
    return pub


def queue_restore(store: Store, settings: Settings, pub_id: int, now: datetime) -> Publication:
    pub = get_pub(store, pub_id)
    if pub.status != PublicationStatus.REMOVED:
        raise ServiceError(f"Публикация {pub.id} не снята с очереди.")
    slot = next_free_slot(store, settings, now, exclude=pub.id)
    return store.update_publication(
        pub.id, status=PublicationStatus.QUEUED, slot_at=slot, fixed=False, next_attempt_at=None
    )


def queue_cancel(store: Store, settings: Settings, pub_id: int, now: datetime) -> Publication:
    """Отмена загрузки: Reel возвращается в план на ближайший свободный слот.

    Шаг «публикация» не отменяется: Reel мог уже выйти. Процесс загрузки останавливает
    вызывающий (окно), до этого вызова.
    """
    pub = get_pub(store, pub_id)
    if pub.status == PublicationStatus.PUBLISHING:
        raise ServiceError("Reel уже публикуется, отменить нельзя: дождись результата.")
    if pub.status not in (PublicationStatus.UPLOADING, PublicationStatus.PROCESSING):
        raise ServiceError(f"Публикация {pub.id} сейчас не загружается, отменять нечего.")
    slot = next_free_slot(store, settings, now, exclude=pub.id)
    return requeue(store, pub, slot)


def requeue(store: Store, pub: Publication, slot: datetime) -> Publication:
    return store.update_publication(
        pub.id,
        status=PublicationStatus.QUEUED,
        slot_at=slot,
        fixed=False,
        attempts=0,
        error=None,
        container_id=None,
        next_attempt_at=None,
    )


def queue_retry(store: Store, pub_id: int, now: datetime) -> Publication:
    pub = get_pub(store, pub_id)
    if pub.status != PublicationStatus.FAILED:
        raise ServiceError(f"Публикация {pub.id} не упала, повторять нечего.")
    return requeue(store, pub, max(pub.slot_at, now))


def prepare_publish_now(store: Store, pub_id: int, now: datetime) -> Publication:
    """Проверки перед «опубликовать сейчас»: публикация меняется, аккаунт активен."""
    pub = get_pub(store, pub_id)
    account = store.get_account()
    if pub.status in INFLIGHT and pub.next_attempt_at is not None:
        # Временный сбой ждёт повтора: повторяем сразу, не теряя созданный контейнер.
        if account is None or account.status != IgAccountStatus.ACTIVE:
            raise ServiceError("Instagram не подключён: reelsclipper ig login", EXIT_PUBLISH)
        return store.update_publication(pub.id, next_attempt_at=now)
    ensure_editable(pub)
    if account is None or account.status != IgAccountStatus.ACTIVE:
        raise ServiceError("Instagram не подключён: reelsclipper ig login", EXIT_PUBLISH)
    return requeue(store, pub, now)


# --- описание Reel --------------------------------------------------------------------


def update_caption(
    store: Store,
    job: Job,
    index: int,
    *,
    hook: str | None = None,
    text: str | None = None,
    tags: list[str] | None = None,
    publish: bool | None = None,
) -> CaptionEntry:
    """Проверяет и сохраняет правку текста клипа. Пересборку делает этап ``prepare``.

    ``publish`` только отметка «Публиковать» (фича 004): правкой текста не считается и
    пересборки не требует.
    """
    from reelsclipper.core.caption import normalize_hashtags
    from reelsclipper.stages.prepare import captions_path, load_captions

    if not captions_path(job).exists():
        raise ServiceError(f"Сначала подготовь задачу: reelsclipper stage prepare {job.id}")
    captions = load_captions(job)
    entry = captions.get(index)
    if entry is None:
        raise ServiceError(f"Клипа {index} нет в задаче {job.id}")
    published = [
        p
        for p in store.job_publications(job.id)
        if p.clip_index == index and p.status == PublicationStatus.PUBLISHED
    ]
    if published:
        raise ServiceError(f"Клип {index} уже опубликован, правка не применится.")
    update: dict[str, object] = {}
    if hook is not None or text is not None or tags is not None:
        update["edited"] = True
    if publish is not None:
        update["publish"] = publish
    if hook is not None:
        update["hook"] = hook
    if text is not None:
        update["text"] = text
    if tags is not None:
        update["hashtags"] = normalize_hashtags(tags)
        update["own_tags"] = True
    try:
        new_entry = CaptionEntry.model_validate(entry.model_dump() | update)
    except ValidationError as exc:
        err = exc.errors()[0]
        msg = str(err.get("msg", exc)).removeprefix("Value error, ")
        loc = err.get("loc") or ()
        field = {"hashtags": "tags"}.get(str(loc[0]), str(loc[0])) if loc else None
        raise ServiceError(f"Не подходит: {msg}", EXIT_ARGS, field) from None
    clips = [new_entry if c.index == index else c for c in captions.clips]
    atomic_write_json(captions_path(job), Captions(clips=clips))
    return new_entry


def cover_options(job: Job, index: int) -> dict[str, Any]:
    """Варианты обложки Reel и текущий выбор (фича 004, US7, contracts/gui-api.md)."""
    from reelsclipper.stages.prepare import load_captions, load_cover_index

    entry = load_captions(job).get(index)
    if entry is None:
        raise ServiceError(f"Клипа {index} нет в задаче {job.id}")
    data = load_cover_index(job).get(str(index)) or {}
    options = list(data.get("options") or [])
    return {
        "selected_at_s": entry.cover_at_s,
        "duration_s": data.get("duration_s"),
        "options": options,
    }


def set_cover(
    store: Store, job: Job, index: int, *, option: int | None = None, at_s: float | None = None
) -> CaptionEntry:
    """Выбор обложки: вариант ``option`` (0 = момент шаблона) или свой момент ``at_s``.

    Сохраняет ``CaptionEntry.cover_at_s``; пересборку Reel делает этап ``prepare``.
    """
    from reelsclipper.stages.prepare import captions_path, load_captions

    if (option is None) == (at_s is None):
        raise ServiceError("Укажи вариант обложки или свой момент", EXIT_ARGS, "option")
    info = cover_options(job, index)
    if option is not None:
        found = next((o for o in info["options"] if o.get("k") == option), None)
        if found is None:
            raise ServiceError(f"Нет варианта обложки {option}", EXIT_ARGS, "option")
        value = None if found.get("source") == "template" else float(found["at_s"])
    else:
        assert at_s is not None
        limit = info["duration_s"]
        if at_s < 0 or (limit is not None and at_s >= float(limit)):
            raise ServiceError("Момент обложки вне клипа", EXIT_ARGS, "at_s")
        value = round(at_s, 3)
    published = [
        p
        for p in store.job_publications(job.id)
        if p.clip_index == index and p.status in (PublicationStatus.PUBLISHED, *INFLIGHT)
    ]
    if published:
        raise ServiceError(f"Клип {index} уже опубликован, обложку не поменять.")
    captions = load_captions(job)
    entry = captions.get(index)
    assert entry is not None
    new_entry = entry.model_copy(update={"cover_at_s": value})
    clips = [new_entry if c.index == index else c for c in captions.clips]
    atomic_write_json(captions_path(job), Captions(clips=clips))
    return new_entry


# --- планировщик ОС -------------------------------------------------------------------


def scheduler_plan(settings: Settings, workdir: Path | None = None) -> osscheduler.Plan:
    return osscheduler.render(
        osscheduler.platform_kind(),
        cmd=osscheduler.command(),
        workdir=(workdir or Path.cwd()).resolve(),
        data_dir=settings.data_dir,
    )


@dataclass
class SchedulerState:
    installed: bool
    kind: str
    last_pass: datetime | None
    next_publication: Publication | None


def scheduler_state(settings: Settings) -> SchedulerState:
    plan = scheduler_plan(settings)
    nearest = None
    if settings.db_path.exists():
        with Store(settings.db_path) as store:
            queued = store.list_publications((PublicationStatus.QUEUED,))
            nearest = queued[0] if queued else None
    return SchedulerState(
        installed=osscheduler.installed(plan),
        kind=plan.kind,
        last_pass=osscheduler.last_pass(settings.data_dir),
        next_publication=nearest,
    )


def scheduler_install(settings: Settings) -> osscheduler.Plan:
    plan = scheduler_plan(settings)
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    try:
        osscheduler.install(plan)
    except osscheduler.SchedulerError as exc:
        raise ServiceError(str(exc), EXIT_STAGE) from None
    return plan


def scheduler_uninstall(settings: Settings) -> None:
    osscheduler.uninstall(scheduler_plan(settings))


# --- проверка окружения ---------------------------------------------------------------


@dataclass
class Check:
    """Пункт проверки: ``ok``, ``warn`` (необязательное) или ``fail`` (обязательное)."""

    name: str
    status: Literal["ok", "warn", "fail"]
    text: str

    @property
    def mark(self) -> str:
        return {"ok": "ok", "warn": "--", "fail": "!!"}[self.status]


def doctor_checks(settings: Settings, adapters: Adapters) -> list[Check]:
    """ffmpeg и libass, Ollama, кэш моделей, шрифт, exiftool, место на диске."""
    out: list[Check] = []
    version = adapters.ffmpeg.version() if adapters.ffmpeg is not None else None
    if version:
        out.append(Check("ffmpeg", "ok", f"ffmpeg/ffprobe: {version}"))
    else:
        out.append(
            Check("ffmpeg", "fail", "ffmpeg/ffprobe не найдены: установи ffmpeg (обязательно)")
        )

    if not settings.llm_model:
        out.append(
            Check(
                "llm",
                "warn",
                "LLM отключена (REELSCLIPPER_LLM_MODEL пусто): оценка только эвристикой",
            )
        )
    elif adapters.llm is not None and adapters.llm.available():
        out.append(
            Check("llm", "ok", f"Ollama {settings.ollama_host}: модель {settings.llm_model} есть")
        )
    else:
        out.append(
            Check(
                "llm",
                "warn",
                f"Ollama или модель недоступны: запусти Ollama и выполни "
                f"`ollama pull {settings.llm_model}` (без неё оценка только эвристикой)",
            )
        )

    whisper_dir = settings.models_dir / "whisper"
    has_whisper = whisper_dir.exists() and any(whisper_dir.iterdir())
    out.append(
        Check(
            "whisper",
            "ok" if has_whisper else "warn",
            f"Whisper {settings.whisper_model}: "
            + ("в кэше" if has_whisper else "скачается при первом запуске"),
        )
    )
    faces_cached = adapters.faces is not None and adapters.faces.cached()
    out.append(
        Check(
            "faces",
            "ok" if faces_cached else "warn",
            "YuNet (лица): " + ("в кэше" if faces_cached else "скачается при первом запуске"),
        )
    )
    if version:
        if adapters.ffmpeg.has_filter("ass"):
            out.append(Check("libass", "ok", "ffmpeg: фильтр ass (libass) для субтитров есть"))
        else:
            out.append(
                Check(
                    "libass",
                    "fail",
                    "ffmpeg собран без libass: субтитры не вшить, поставь полный ffmpeg",
                )
            )
    from reelsclipper.assets import FONT_FILE, FONT_SHA256

    font_ok = (
        FONT_FILE.exists() and hashlib.sha256(FONT_FILE.read_bytes()).hexdigest() == FONT_SHA256
    )
    out.append(
        Check(
            "font",
            "ok" if font_ok else "fail",
            f"Шрифт субтитров: {FONT_FILE.name}"
            + ("" if font_ok else " повреждён или отсутствует"),
        )
    )
    has_exif = adapters.exiftool is not None and adapters.exiftool.available()
    out.append(
        Check(
            "exiftool",
            "ok" if has_exif else "warn",
            "exiftool: " + ("есть" if has_exif else "не установлен (необязательно)"),
        )
    )
    from reelsclipper.secrets import get_tmdb_key

    has_tmdb = bool(get_tmdb_key(settings))
    out.append(
        Check(
            "tmdb",
            "ok" if has_tmdb else "warn",
            "TMDB (постеры фильмов): "
            + ("ключ задан" if has_tmdb else "ключа нет, только свой файл (необязательно)"),
        )
    )
    target = settings.jobs_dir
    while not target.exists() and target.parent != target:
        target = target.parent
    free_gb = shutil.disk_usage(target).free / 1e9
    out.append(
        Check(
            "disk",
            "ok" if free_gb >= 5 else "warn",
            f"Свободно в {settings.jobs_dir}: {free_gb:.1f} ГБ",
        )
    )
    return out
