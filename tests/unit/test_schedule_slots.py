"""T015: слоты «время + каждый день / дни недели / числа месяца» (фича 005, research.md R8)."""

from __future__ import annotations

from datetime import UTC, date, datetime, time
from zoneinfo import ZoneInfo

import pytest

from reelsclipper.core.schedule import (
    ScheduleError,
    applies,
    check_slots,
    day_times,
    format_slot,
    next_slots,
    parse_slot,
    slots_on,
)
from reelsclipper.models import MAX_SCHEDULE_SLOTS, ScheduleSlot, SlotKind

MSK = ZoneInfo("Europe/Moscow")
BER = ZoneInfo("Europe/Berlin")
BKK = ZoneInfo("Asia/Bangkok")


def local(slots: list[datetime], tz: ZoneInfo) -> list[str]:
    return [f"{s.astimezone(tz):%a %d.%m %H:%M}" for s in slots]


def test_daily_slot_every_day() -> None:
    slot = ScheduleSlot(time="18:00")
    after = datetime(2026, 12, 1, 0, 0, tzinfo=MSK).astimezone(UTC)
    got = next_slots(3, after=after, times=[slot], tz=MSK)
    assert local(got, MSK) == ["Tue 01.12 18:00", "Wed 02.12 18:00", "Thu 03.12 18:00"]


def test_weekdays_mon_wed() -> None:
    slot = parse_slot("пн,ср 18:00")
    after = datetime(2026, 12, 1, 0, 0, tzinfo=MSK).astimezone(UTC)  # вторник
    got = next_slots(3, after=after, times=[slot], tz=MSK)
    assert local(got, MSK) == ["Wed 02.12 18:00", "Mon 07.12 18:00", "Wed 09.12 18:00"]


def test_monthdays_1_and_15() -> None:
    slot = parse_slot("1,15 12:00")
    after = datetime(2026, 12, 2, 0, 0, tzinfo=MSK).astimezone(UTC)
    got = next_slots(3, after=after, times=[slot], tz=MSK)
    assert local(got, MSK) == ["Tue 15.12 12:00", "Fri 01.01 12:00", "Fri 15.01 12:00"]


def test_31st_skips_short_months() -> None:
    slot = parse_slot("31 10:00")
    after = datetime(2027, 1, 1, tzinfo=MSK).astimezone(UTC)
    got = next_slots(3, after=after, times=[slot], tz=MSK)
    assert [f"{s.astimezone(MSK):%d.%m}" for s in got] == ["31.01", "31.03", "31.05"]
    assert not applies(slot, date(2027, 2, 28))


def test_same_time_from_two_slots_merges() -> None:
    slots = [parse_slot("каждый день 18:00"), parse_slot("пн 18:00"), parse_slot("пн 09:30")]
    monday = date(2026, 12, 7)
    assert day_times(monday, slots) == [time(9, 30), time(18, 0)]
    assert len(slots_on(monday, slots, MSK)) == 2
    assert day_times(date(2026, 12, 8), slots) == [time(18, 0)]


def test_dst_gap_moves_forward() -> None:
    slot = parse_slot("вс 02:30")  # 28.03.2027 в Берлине 02:00–03:00 не существует
    (got,) = slots_on(date(2027, 3, 28), [slot], BER)
    assert got == datetime(2027, 3, 28, 1, 30, tzinfo=UTC)  # 03:30 по летнему времени


def test_timezone_change_changes_utc() -> None:
    slot = parse_slot("18:00")
    day = date(2026, 12, 1)
    assert slots_on(day, [slot], MSK) != slots_on(day, [slot], BKK)
    assert slots_on(day, [slot], BKK) == [datetime(2026, 12, 1, 11, 0, tzinfo=UTC)]


def test_day_capacity_follows_rules() -> None:
    slots = [parse_slot("каждый день 10:00"), parse_slot("пн 20:00")]
    after = datetime(2026, 12, 7, 0, 0, tzinfo=MSK).astimezone(UTC)  # понедельник
    got = next_slots(3, after=after, times=slots, tz=MSK)
    assert local(got, MSK) == ["Mon 07.12 10:00", "Mon 07.12 20:00", "Tue 08.12 10:00"]


@pytest.mark.parametrize(
    ("text", "kind", "days", "hhmm"),
    [
        ("пн,ср 18:00", SlotKind.WEEKDAYS, [1, 3], "18:00"),
        ("ПТ  ,  пн 7:05", SlotKind.WEEKDAYS, [1, 5], "07:05"),
        ("1,15 12:00", SlotKind.MONTHDAYS, [1, 15], "12:00"),
        ("каждый день 09:30", SlotKind.DAILY, [], "09:30"),
        ("18:00", SlotKind.DAILY, [], "18:00"),
    ],
)
def test_parse_slot(text: str, kind: SlotKind, days: list[int], hhmm: str) -> None:
    slot = parse_slot(text)
    assert (slot.kind, slot.days, slot.time) == (kind, days, hhmm)
    assert parse_slot(format_slot(slot)) == slot


@pytest.mark.parametrize("text", ["", "пн", "пн 25:00", "пн,1 18:00", "32 10:00", "завтра 10:00"])
def test_parse_slot_errors(text: str) -> None:
    with pytest.raises(ScheduleError):
        parse_slot(text)


def test_check_slots_limits_and_warnings() -> None:
    with pytest.raises(ScheduleError):
        check_slots([])
    with pytest.raises(ScheduleError):
        check_slots([ScheduleSlot(time="10:00")] * (MAX_SCHEDULE_SLOTS + 1))
    warnings = check_slots([parse_slot("30,31 10:00"), parse_slot("10:00"), parse_slot("10:00")])
    assert any("30, 31" in w for w in warnings)
    assert any("одинаковые" in w for w in warnings)
    assert check_slots([parse_slot("пн 10:00")]) == []
