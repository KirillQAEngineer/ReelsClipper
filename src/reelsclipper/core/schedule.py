"""Расписание публикаций: слоты, постановка в очередь, перенос и догон (research.md R7).

Чистые функции над временем: «сейчас» и часовой пояс передаются явно, поэтому всё
проверяется тестами без часов, включая переход на летнее время.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from reelsclipper.models import MAX_SCHEDULE_SLOTS, ScheduleSlot, SlotKind

MAX_DAYS_AHEAD = 3660  # защита от бесконечного цикла

# Фича 005 (R8): слот это время и правило дней. Простой список времён (фича 002) это
# слоты «каждый день»; функции ниже принимают и то, и другое.
Rules = Sequence[time] | Sequence[ScheduleSlot]


class ScheduleError(ValueError):
    """Неверный перенос или время; текст понятен владельцу."""


def _local_day(dt: datetime, tz: ZoneInfo) -> date:
    return dt.astimezone(tz).date()


def applies(slot: ScheduleSlot, day: date) -> bool:
    """Работает ли слот в этот местный день. Числа, которых нет в месяце, пропускаются."""
    if slot.kind == SlotKind.WEEKDAYS:
        return day.isoweekday() in slot.days
    if slot.kind == SlotKind.MONTHDAYS:
        return day.day in slot.days
    return True


def day_times(day: date, times: Rules) -> list[time]:
    """Времена слотов местного дня; совпадающие сливаются (FR-033)."""
    out: set[time] = set()
    for rule in times:
        if isinstance(rule, ScheduleSlot):
            if applies(rule, day):
                out.add(time.fromisoformat(rule.time))
        else:
            out.add(rule)
    return sorted(out)


def slots_on(day: date, times: Rules, tz: ZoneInfo) -> list[datetime]:
    """Слоты дня в UTC. Несуществующее при переходе на летнее время время сдвигается вперёд."""
    return sorted(
        {datetime.combine(day, t, tzinfo=tz).astimezone(UTC) for t in day_times(day, times)}
    )


def iter_slots(after: datetime, times: Rules, tz: ZoneInfo) -> Iterator[datetime]:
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
    times: Rules,
    tz: ZoneInfo,
    taken: Sequence[datetime] = (),
    day_load: Counter[date] | None = None,
) -> list[datetime]:
    """``count`` свободных слотов после ``after``; в день не больше, чем слотов в этот день.

    ``taken`` это уже занятые слоты, ``day_load`` число уже назначенных публикаций по
    местным дням (например, догоняемых).
    """
    load: Counter[date] = Counter(day_load or {})
    busy = set(taken)
    out: list[datetime] = []
    if count <= 0:
        return out
    for slot in iter_slots(after, times, tz):
        day = _local_day(slot, tz)
        if slot in busy or load[day] >= len(day_times(day, times)):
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
    times: Rules,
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
    times: Rules,
    tz: ZoneInfo,
    taken: Sequence[datetime] = (),
) -> CatchUpPlan:
    """Первая пропущенная сейчас, следующие через ``gap``; будущие сдвигаются так, чтобы в
    местный день не было больше ``len(times)`` публикаций вместе с догоняемыми.

    ``overdue`` и ``upcoming`` это пары (id публикации, слот). ``taken`` это времена,
    которые сдвигать нельзя (строки с точным временем): сдвинутые на них не встают.
    """
    ordered = sorted(overdue, key=lambda p: (p[1], p[0]))
    if overdue and gap <= timedelta(0):
        raise ValueError("gap догона должен быть больше нуля")
    fixed = set(taken)
    catch_up: list[tuple[int, datetime]] = []
    at = now
    for pid, _ in ordered:
        while at in fixed:  # на точное время другой строки не встаём
            at += gap
        catch_up.append((pid, at))
        at += gap
    if not catch_up:
        return CatchUpPlan([], [])
    load: Counter[date] = Counter(_local_day(t, tz) for _, t in catch_up)
    last = catch_up[-1][1]
    shifted: list[tuple[int, datetime]] = []
    for pid, slot in sorted(upcoming, key=lambda p: (p[1], p[0])):
        day = _local_day(slot, tz)
        if slot > last and load[day] < max(1, len(day_times(day, times))):
            load[day] += 1
            last = slot
            continue
        (new,) = next_slots(1, after=last, times=times, tz=tz, taken=taken, day_load=load)
        load[_local_day(new, tz)] += 1
        last = new
        shifted.append((pid, new))
    return CatchUpPlan(catch_up, shifted)


# --- Фича 005: разбор и запись слотов (contracts/cli.md › Расписание) -----------------

WEEKDAYS = ("пн", "вт", "ср", "чт", "пт", "сб", "вс")
DAILY_WORDS = ("каждый день", "ежедневно", "daily")
_SLOT_RE = re.compile(r"^(?P<rule>.*?)\s*(?P<h>\d{1,2}):(?P<m>\d{2})$")


def parse_slot(text: str) -> ScheduleSlot:
    """«пн,ср 18:00», «1,15 12:00», «каждый день 09:30» или просто «18:00»."""
    raw = " ".join(text.strip().lower().split())
    m = _SLOT_RE.match(raw)
    if not m or int(m.group("h")) > 23 or int(m.group("m")) > 59:
        raise ScheduleError(f"Не понял слот «{text}». Примеры: «пн,ср 18:00», «1,15 12:00»")
    hhmm = f"{int(m.group('h')):02d}:{m.group('m')}"
    rule = m.group("rule").strip(" ,")
    if not rule or rule in DAILY_WORDS:
        return ScheduleSlot(time=hhmm)
    parts = [p for p in re.split(r"[\s,]+", rule) if p]
    try:
        if all(p in WEEKDAYS for p in parts):
            return ScheduleSlot(
                time=hhmm, kind=SlotKind.WEEKDAYS, days=[WEEKDAYS.index(p) + 1 for p in parts]
            )
        if all(p.isdigit() for p in parts):
            return ScheduleSlot(time=hhmm, kind=SlotKind.MONTHDAYS, days=[int(p) for p in parts])
    except ValueError:
        raise ScheduleError(f"Слот «{text}»: числа месяца от 1 до 31") from None
    raise ScheduleError(f"Слот «{text}»: дни это пн–вс или числа 1–31, не вперемешку")


def format_slot(slot: ScheduleSlot) -> str:
    if slot.kind == SlotKind.WEEKDAYS:
        return ",".join(WEEKDAYS[d - 1] for d in slot.days) + f" {slot.time}"
    if slot.kind == SlotKind.MONTHDAYS:
        return ",".join(str(d) for d in slot.days) + f" {slot.time}"
    return f"каждый день {slot.time}"


def check_slots(slots: Sequence[ScheduleSlot]) -> list[str]:
    """Ошибка для пустого или слишком длинного списка; предупреждения для 29–31 и повторов."""
    if not 1 <= len(slots) <= MAX_SCHEDULE_SLOTS:
        raise ScheduleError(f"Нужно от 1 до {MAX_SCHEDULE_SLOTS} слотов")
    warnings = []
    for i, slot in enumerate(slots, start=1):
        if slot.kind == SlotKind.MONTHDAYS and any(d >= 29 for d in slot.days):
            late = ", ".join(str(d) for d in slot.days if d >= 29)
            warnings.append(f"Слот {i}: {late} числа бывают не в каждом месяце, там он пропустится")
    if len({s.model_dump_json() for s in slots}) != len(slots):
        warnings.append("Есть одинаковые слоты: они считаются одним")
    return warnings
