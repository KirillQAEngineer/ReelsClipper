"""Расписание публикаций: слоты, постановка в очередь, перенос и догон (research.md R7).

Чистые функции над временем: «сейчас» и часовой пояс передаются явно, поэтому всё
проверяется тестами без часов, включая переход на летнее время.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

MAX_DAYS_AHEAD = 3660  # защита от бесконечного цикла


class ScheduleError(ValueError):
    """Неверный перенос или время; текст понятен владельцу."""


def _local_day(dt: datetime, tz: ZoneInfo) -> date:
    return dt.astimezone(tz).date()


def slots_on(day: date, times: Sequence[time], tz: ZoneInfo) -> list[datetime]:
    """Слоты дня в UTC. Несуществующее при переходе на летнее время время сдвигается вперёд."""
    return sorted({datetime.combine(day, t, tzinfo=tz).astimezone(UTC) for t in times})


def iter_slots(after: datetime, times: Sequence[time], tz: ZoneInfo) -> Iterator[datetime]:
    """Все слоты строго после ``after`` по порядку."""
    day = _local_day(after, tz)
    for _ in range(MAX_DAYS_AHEAD):
        for slot in slots_on(day, times, tz):
            if slot > after:
                yield slot
        day += timedelta(days=1)


def next_slots(
    count: int,
    *,
    after: datetime,
    times: Sequence[time],
    tz: ZoneInfo,
    taken: Sequence[datetime] = (),
    day_load: Counter[date] | None = None,
) -> list[datetime]:
    """``count`` свободных слотов после ``after``; в день не больше ``len(times)`` публикаций.

    ``taken`` это уже занятые слоты, ``day_load`` число уже назначенных публикаций по
    местным дням (например, догоняемых).
    """
    per_day = len(times)
    load: Counter[date] = Counter(day_load or {})
    busy = set(taken)
    out: list[datetime] = []
    if count <= 0:
        return out
    for slot in iter_slots(after, times, tz):
        day = _local_day(slot, tz)
        if slot in busy or load[day] >= per_day:
            continue
        out.append(slot)
        load[day] += 1
        if len(out) == count:
            break
    return out


def assign_slots(
    clip_order: Sequence[int],
    *,
    now: datetime,
    times: Sequence[time],
    tz: ZoneInfo,
    taken: Sequence[datetime],
) -> list[tuple[int, datetime]]:
    """Клипы задачи (уже по убыванию оценки) в слоты после последнего занятого (FR-017)."""
    after = max([now, *taken])
    slots = next_slots(len(clip_order), after=after, times=times, tz=tz, taken=taken)
    return list(zip(clip_order, slots, strict=True))


def check_move(when: datetime, now: datetime) -> datetime:
    if when.tzinfo is None:
        raise ScheduleError("Время переноса должно быть с часовым поясом")
    if when <= now:
        raise ScheduleError("Нельзя перенести публикацию в прошлое")
    return when.astimezone(UTC)


def parse_when(text: str, now: datetime, tz: ZoneInfo) -> datetime:
    """``ДД.ММ ЧЧ:ММ``, ``ГГГГ-ММ-ДД ЧЧ:ММ``, ``+2d``/``+3h``/``+30m`` в местном времени."""
    raw = text.strip()
    if raw.startswith("+") and raw[-1:] in ("d", "h", "m") and raw[1:-1].isdigit():
        n = int(raw[1:-1])
        delta = {"d": timedelta(days=n), "h": timedelta(hours=n), "m": timedelta(minutes=n)}
        return check_move(now + delta[raw[-1]], now)
    local_now = now.astimezone(tz)
    for fmt in ("%Y-%m-%d %H:%M", "%d.%m.%Y %H:%M", "%d.%m %H:%M"):
        try:
            parsed = datetime.strptime(raw, fmt)
        except ValueError:
            continue
        if fmt == "%d.%m %H:%M":
            parsed = parsed.replace(year=local_now.year)
            if parsed.replace(tzinfo=tz) <= local_now - timedelta(days=1):
                parsed = parsed.replace(year=local_now.year + 1)
        return check_move(parsed.replace(tzinfo=tz), now)
    raise ScheduleError(
        f"Не понял время «{text}». Примеры: 01.12 18:00, 2026-12-01 18:00, +2d, +3h"
    )


@dataclass(frozen=True)
class CatchUpPlan:
    """Новые слоты: догоняемые публикации и сдвинутые будущие (research.md R7, FR-023)."""

    catch_up: list[tuple[int, datetime]]
    shifted: list[tuple[int, datetime]]


def plan_catch_up(
    *,
    now: datetime,
    overdue: Sequence[tuple[int, datetime]],
    upcoming: Sequence[tuple[int, datetime]],
    gap: timedelta,
    times: Sequence[time],
    tz: ZoneInfo,
) -> CatchUpPlan:
    """Первая пропущенная сейчас, следующие через ``gap``; будущие сдвигаются так, чтобы в
    местный день не было больше ``len(times)`` публикаций вместе с догоняемыми.

    ``overdue`` и ``upcoming`` это пары (id публикации, слот).
    """
    ordered = sorted(overdue, key=lambda p: (p[1], p[0]))
    catch_up = [(pid, now + gap * i) for i, (pid, _) in enumerate(ordered)]
    if not catch_up:
        return CatchUpPlan([], [])
    per_day = len(times)
    load: Counter[date] = Counter(_local_day(t, tz) for _, t in catch_up)
    last = catch_up[-1][1]
    shifted: list[tuple[int, datetime]] = []
    for pid, slot in sorted(upcoming, key=lambda p: (p[1], p[0])):
        day = _local_day(slot, tz)
        if slot > last and load[day] < per_day:
            load[day] += 1
            last = slot
            continue
        (new,) = next_slots(1, after=last, times=times, tz=tz, day_load=load)
        load[_local_day(new, tz)] += 1
        last = new
        shifted.append((pid, new))
    return CatchUpPlan(catch_up, shifted)
