"""Прогрев аккаунта через официальный API (#184): плавный рост числа Reels в сутки.

Владелец задаёт план: за ``days`` дней норма растёт линейно от ``start`` до ``target``
публикаций в сутки. Пока план идёт (и после него, пока его не остановили), Reels сверх нормы
местного дня переносятся на ближайший день с местом. Лимит Meta (50 публикаций за 24 ч)
проверяет публикатор отдельно; потолок ``target`` здесь вдвое ниже. Прогрев касается только
собственных Reels очереди и ничего не делает от имени аккаунта сверх обычных публикаций.

План хранится в ``owner_prefs`` (ключ ``warmup:<id аккаунта>``, JSON), схема базы не меняется.
Чистые функции принимают время и часовой пояс явно, поэтому проверяются тестами без часов.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from reelsclipper.core.schedule import Rules, iter_slots
from reelsclipper.models import Publication, PublicationStatus
from reelsclipper.store import Store

MAX_TARGET = 25  # вдвое ниже лимита Meta в 50 публикаций за 24 ч
MAX_DAYS = 90
PREVIEW_DAYS = 7

S = PublicationStatus
_INFLIGHT = (S.UPLOADING, S.PROCESSING, S.PUBLISHING)
_PLANNED = (S.QUEUED, S.PAUSED, *_INFLIGHT)


class WarmupError(ValueError):
    """Неверные параметры плана; текст понятен владельцу."""


@dataclass(frozen=True)
class Plan:
    started_on: date
    days: int
    start: int
    target: int


def validate(start: int, target: int, days: int) -> None:
    if not 1 <= start <= MAX_TARGET:
        raise WarmupError(f"Начальная норма от 1 до {MAX_TARGET} Reels в сутки")
    if not start <= target <= MAX_TARGET:
        raise WarmupError(
            f"Целевая норма от {start} до {MAX_TARGET} Reels в сутки (лимит Meta: 50 за 24 часа)"
        )
    if not 1 <= days <= MAX_DAYS:
        raise WarmupError(f"Длительность от 1 до {MAX_DAYS} дней")


def cap_for(plan: Plan, day: date) -> int:
    """Норма Reels в этот местный день: линейный рост, после плана остаётся ``target``."""
    index = (day - plan.started_on).days
    if index < 0:
        return plan.start
    if plan.days <= 1 or index >= plan.days - 1:
        return plan.target
    return plan.start + round((plan.target - plan.start) * index / (plan.days - 1))


def _key(account_id: int) -> str:
    return f"warmup:{account_id}"


def load(store: Store, account_id: int) -> Plan | None:
    raw = store.pref_get(_key(account_id))
    if not raw:
        return None
    try:
        d = json.loads(raw)
        return Plan(
            date.fromisoformat(d["started_on"]), int(d["days"]), int(d["start"]), int(d["target"])
        )
    except (ValueError, KeyError, TypeError):
        return None


def start_plan(
    store: Store, account_id: int, *, start: int, target: int, days: int, today: date
) -> Plan:
    validate(start, target, days)
    plan = Plan(today, days, start, target)
    store.pref_set(
        _key(account_id),
        json.dumps(
            {"started_on": today.isoformat(), "days": days, "start": start, "target": target}
        ),
    )
    return plan


def stop_plan(store: Store, account_id: int) -> bool:
    had = load(store, account_id) is not None
    store.pref_set(_key(account_id), None)
    return had


def _local_day(dt: datetime, tz: ZoneInfo) -> date:
    return dt.astimezone(tz).date()


def day_load(pubs: Sequence[Publication], tz: ZoneInfo, skip: int | None = None) -> Counter[date]:
    """Reels аккаунта по местным дням: вышедшие в свой день, остальные в день слота."""
    load: Counter[date] = Counter()
    for p in pubs:
        if p.id == skip:
            continue
        if p.status == S.PUBLISHED and p.published_at:
            load[_local_day(p.published_at, tz)] += 1
        elif p.status in _PLANNED:
            load[_local_day(p.slot_at, tz)] += 1
    return load


def reschedule(
    plan: Plan,
    pubs: Sequence[Publication],
    pub_id: int,
    *,
    now: datetime,
    rules: Rules,
    tz: ZoneInfo,
) -> datetime | None:
    """``None``: Reel можно публиковать сейчас. Иначе новый слот: норма сегодня выбрана.

    Сегодня считаются вышедшие и идущие в работу Reels (без самого ``pub_id``). Слот ищется
    после ``now`` в первый день, где вместе с уже стоящими в плане Reels не больше нормы.
    """
    today = _local_day(now, tz)
    done = Counter[date]()
    for p in pubs:
        if p.id == pub_id:
            continue
        if p.status == S.PUBLISHED and p.published_at:
            done[_local_day(p.published_at, tz)] += 1
        elif p.status in _INFLIGHT:
            done[today] += 1
    if done[today] < cap_for(plan, today):
        return None
    load = day_load(pubs, tz, skip=pub_id)
    busy = {p.slot_at for p in pubs if p.id != pub_id and p.status in _PLANNED}
    for slot in iter_slots(now, rules, tz):
        day = _local_day(slot, tz)
        if day == today or slot in busy:
            continue
        if load[day] < cap_for(plan, day):
            return slot
    return None  # слотов нет вовсе: расписание пусто, публикатор пойдёт обычным путём


def status(
    store: Store, account_id: int, pubs: Sequence[Publication], now: datetime, tz: ZoneInfo
) -> dict[str, Any] | None:
    """Вид прогрева для окна и CLI; ``None``, если плана нет."""
    plan = load(store, account_id)
    if plan is None:
        return None
    today = _local_day(now, tz)
    index = (today - plan.started_on).days
    load_by_day = day_load(pubs, tz)
    return {
        "start": plan.start,
        "target": plan.target,
        "days": plan.days,
        "started_on": plan.started_on.isoformat(),
        "day": min(max(index, 0) + 1, plan.days),
        "finished": index >= plan.days,
        "cap_today": cap_for(plan, today),
        "used_today": load_by_day[today],
        "next_days": [
            {
                "date": (today + timedelta(days=i)).isoformat(),
                "cap": cap_for(plan, today + timedelta(days=i)),
                "planned": load_by_day[today + timedelta(days=i)],
            }
            for i in range(PREVIEW_DAYS)
        ],
    }
