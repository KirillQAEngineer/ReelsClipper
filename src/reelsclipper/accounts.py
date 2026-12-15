"""Несколько аккаунтов Instagram (фича 005, US3; research.md R7).

Аккаунты лежат в таблице ``ig_accounts``, токены в хранилище секретов под ключом
``instagram:<ig_user_id>``. Здесь сценарии поверх ``Store``: добавить (тот же вход, что в
002), сделать основным, удалить с решением о Reels в плане и вид для окна и CLI без
токена. План публикаций общий, у каждой строки свой аккаунт (``NULL`` = основной).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from reelsclipper.config import Settings
from reelsclipper.health import account_health
from reelsclipper.models import (
    IgAccount,
    IgAccountStatus,
    Publication,
    PublicationStatus,
    StoryStatus,
)
from reelsclipper.publisher import account_of, pause_queue, taken_slots
from reelsclipper.secrets import delete_token
from reelsclipper.services import (
    EXIT_ARGS,
    TYPE_LABELS,
    ClientFactory,
    ServiceError,
    ig_login,
    never_expires,
)
from reelsclipper.store import INFLIGHT, Store

S = PublicationStatus
EXIT_IN_USE = 4
# Reels «в плане»: ещё не начали публиковаться. Ошибочные тоже: их повтор ушёл бы с ключом
# другого аккаунта, поэтому при удалении для них нужно то же решение.
WAITING = (S.QUEUED, S.PAUSED, S.FAILED)


class AccountInUse(ServiceError):
    """У аккаунта есть Reels в плане, а решения (перевести или снять) нет (FR-024)."""

    def __init__(self, account: IgAccount, queued: int) -> None:
        super().__init__(
            f"У @{account.username} в плане {queued} Reels. Переведи их на другой аккаунт "
            "(--move-to @имя) или сними с плана (--unqueue).",
            EXIT_IN_USE,
            "move_to",
        )
        self.queued = queued


def add(
    settings: Settings,
    token: str,
    client_factory: ClientFactory,
    now: datetime,
    ig_user_id: str | None = None,
) -> tuple[IgAccount, int]:
    """Добавить аккаунт или обновить вход существующего (без дубля, по ``ig_user_id`` из
    ``/me``). Первый аккаунт становится основным. Возвращает аккаунт и число Reels этого
    аккаунта, снятых с паузы.
    """
    return ig_login(settings, token, client_factory, now, ig_user_id)


def resolve(store: Store, ref: str | int) -> IgAccount:
    """Аккаунт по ``@имя``, имени, номеру в списке (id) или ``ig_user_id``."""
    text = str(ref).strip()
    account = None
    if text.isdigit() and len(text) < 9:
        account = store.get_account(int(text))
    if account is None and text:
        account = store.find_account(text.removeprefix("@"))
    if account is None:
        raise ServiceError(f"Нет аккаунта {text}: reelsclipper ig accounts", EXIT_ARGS, "account")
    return account


def queued_rows(store: Store, account: IgAccount) -> list[Publication]:
    """Строки плана аккаунта, которые ещё не начали публиковаться."""
    owner = account_of(store)
    return [p for p in store.list_publications(WAITING) if owner(p.account_id) == account.id]


def set_default(store: Store, account_id: int) -> IgAccount:
    """Сделать аккаунт основным. Строки без явного аккаунта (``NULL``) остаются за прежним
    основным: ему проставляется явный id, чтобы смена основного их не перевела.
    """
    target = store.get_account(account_id)
    if target is None:
        raise ServiceError(f"Нет аккаунта {account_id}", EXIT_ARGS, "account")
    current = store.get_account()
    if current is not None and current.id != target.id:
        for p in store.list_publications((*WAITING, *INFLIGHT)):
            if p.account_id is None:
                store.update_publication(p.id, account_id=current.id)
    return store.set_default_account(account_id)


def remove(
    settings: Settings,
    store: Store,
    account_id: int,
    now: datetime,
    move_to: int | None = None,
    unqueue: bool = False,
) -> dict[str, int]:
    """Удалить аккаунт из приложения вместе с его токеном.

    Reels в плане без решения дают :class:`AccountInUse`; ``move_to`` переводит их на другой
    аккаунт, ``unqueue`` снимает с плана. Последний аккаунт удалить можно: его Reels
    встают на паузу до нового входа. Reel, который загружается прямо сейчас, ждёт.
    """
    from reelsclipper.core.schedule import next_slots

    account = store.get_account(account_id)
    if account is None:
        raise ServiceError(f"Нет аккаунта {account_id}", EXIT_ARGS, "account")
    owner = account_of(store)
    if any(owner(p.account_id) == account.id for p in store.list_publications(INFLIGHT)):
        raise ServiceError(f"Reel @{account.username} загружается прямо сейчас, подожди.")
    if move_to is not None and unqueue:
        raise ServiceError("Выбери одно: перевести или снять с плана", EXIT_ARGS, "move_to")
    target = None
    if move_to is not None:
        target = store.get_account(move_to)
        if target is None or target.id == account.id:
            raise ServiceError("Перевести можно только на другой аккаунт", EXIT_ARGS, "move_to")
    rows = queued_rows(store, account)
    others = [a for a in store.list_accounts() if a.id != account.id]
    if rows and target is None and not unqueue and others:
        raise AccountInUse(account, len(rows))
    moved = unqueued = paused = 0
    if target is not None:
        for p in rows:
            moved += _move_row(store, settings, p, target, now, next_slots)
    elif unqueue:
        for p in rows:
            if store.update_publication_if(p.id, WAITING, status=S.REMOVED) is not None:
                unqueued += 1
    else:
        paused = pause_queue(store, account)
    delete_token(account.ig_user_id)
    if account.is_default:
        delete_token()
    store.delete_account(account.id)
    return {"moved": moved, "unqueued": unqueued, "paused": paused}


def _move_row(
    store: Store,
    settings: Settings,
    pub: Publication,
    target: IgAccount,
    now: datetime,
    next_slots: Any,
) -> int:
    """Строка переходит к ``target``; если её слот у него занят, встаёт в его ближайший
    свободный после прежнего времени (точное время тогда снимается).
    """
    taken = taken_slots(store, exclude=pub.id, account_id=target.id)
    fields: dict[str, Any] = {"account_id": target.id}
    if pub.status == S.PAUSED and target.status == IgAccountStatus.ACTIVE:
        fields |= {"status": S.QUEUED, "next_attempt_at": None}
    if pub.slot_at in taken:
        (slot,) = next_slots(
            1, after=max(now, pub.slot_at), times=settings.slot_rules, tz=settings.tz, taken=taken
        )
        fields |= {"slot_at": slot, "fixed": False, "next_attempt_at": None}
    return int(store.update_publication_if(pub.id, WAITING, **fields) is not None)


def view(store: Store, settings: Settings, account: IgAccount, now: datetime) -> dict[str, Any]:
    """Вид аккаунта для окна и ``ig accounts --json``. Токена здесь нет и быть не может."""
    expired = account.token_expires_at <= now
    status = account.status.value
    if status == IgAccountStatus.ACTIVE.value and expired:
        status = IgAccountStatus.EXPIRED.value
    return {
        "id": account.id,
        "username": account.username,
        "type": TYPE_LABELS.get(account.account_type.value, account.account_type.value),
        "status": status,
        "access_until": "бессрочно"
        if never_expires(account)
        else f"{account.token_expires_at.astimezone(settings.tz):%d.%m.%Y}",
        "expires_at": account.token_expires_at,
        "expired": expired,
        "is_default": account.is_default,
        "stories_enabled": account.stories_enabled,
        "telegram": {"chat_id": account.tg_chat_id, "title": account.tg_chat_title}
        if account.tg_chat_id
        else None,
        "queued": len(queued_rows(store, account)),
        "health": account_health(store, account, now),
    }


def set_stories(store: Store, account_id: int, enabled: bool) -> IgAccount:
    """Включить или выключить автосторис аккаунта (#116). Выключение снимает ждущие сторис."""
    if store.get_account(account_id) is None:
        raise ServiceError(f"Нет аккаунта {account_id}", EXIT_ARGS, "account")
    account = store.set_stories_enabled(account_id, enabled)
    if not enabled:
        for st in store.list_stories((StoryStatus.QUEUED,)):
            if st.account_id == account_id:
                store.update_story(st.id, status=StoryStatus.SKIPPED, error="автосторис отключены")
    return account


def list_view(store: Store, settings: Settings, now: datetime) -> dict[str, Any]:
    accounts = store.list_accounts()
    default = next((a.id for a in accounts if a.is_default), None)
    return {
        "accounts": [view(store, settings, a, now) for a in accounts],
        "default_id": default,
    }
