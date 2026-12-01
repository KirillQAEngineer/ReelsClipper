"""T025, T041: слоты, постановка в очередь, перенос и догон (research.md R7 фичи 002)."""

from __future__ import annotations

from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from reelsclipper.core.schedule import (
    ScheduleError,
    assign_slots,
    check_move,
    next_slots,
    parse_when,
    plan_catch_up,
    slots_on,
)

MSK = ZoneInfo("Europe/Moscow")
BER = ZoneInfo("Europe/Berlin")
SIX = [time(18, 0)]
H = timedelta(hours=1)


def msk(day: int, hour: int, minute: int = 0, month: int = 12) -> datetime:
    return datetime(2026, month, day, hour, minute, tzinfo=MSK).astimezone(UTC)


def test_slots_on_day_in_utc() -> None:
    day = datetime(2026, 12, 1).date()
    assert slots_on(day, [time(18, 0), time(9, 0)], MSK) == [msk(1, 9), msk(1, 18)]


def test_next_slots_after_now() -> None:
    assert next_slots(3, after=msk(1, 12), times=SIX, tz=MSK) == [
        msk(1, 18),
        msk(2, 18),
        msk(3, 18),
    ]
    assert next_slots(1, after=msk(1, 18), times=SIX, tz=MSK) == [msk(2, 18)]
    assert next_slots(0, after=msk(1, 12), times=SIX, tz=MSK) == []


def test_two_times_per_day_and_taken() -> None:
    times = [time(9, 0), time(18, 0)]
    got = next_slots(3, after=msk(1, 8), times=times, tz=MSK, taken=[msk(1, 9)])
    assert got == [msk(1, 18), msk(2, 9), msk(2, 18)]


def test_dst_transition_keeps_local_time() -> None:
    # Берлин: 29.03.2026 переход на летнее время. 18:00 местного остаётся 18:00.
    after = datetime(2026, 3, 28, 12, tzinfo=BER).astimezone(UTC)
    a, b = next_slots(2, after=after, times=SIX, tz=BER)
    assert a.astimezone(BER).hour == 18 and b.astimezone(BER).hour == 18
    assert b - a == timedelta(hours=23)


def test_assign_slots_after_last_taken() -> None:
    taken = [msk(1, 18), msk(2, 18)]
    plan = assign_slots([5, 2, 7], now=msk(1, 12), times=SIX, tz=MSK, taken=taken)
    assert plan == [(5, msk(3, 18)), (2, msk(4, 18)), (7, msk(5, 18))]
    fresh = assign_slots([1], now=msk(1, 19), times=SIX, tz=MSK, taken=[])
    assert fresh == [(1, msk(2, 18))]


def test_check_move_and_parse_when() -> None:
    now = msk(1, 12)
    with pytest.raises(ScheduleError):
        check_move(msk(1, 11), now)
    assert parse_when("02.12 18:00", now, MSK) == msk(2, 18)
    assert parse_when("2026-12-03 09:30", now, MSK) == msk(3, 9, 30)
    assert parse_when("+2d", now, MSK) == now + timedelta(days=2)
    assert parse_when("+3h", now, MSK) == now + 3 * H
    assert parse_when("01.01 10:00", now, MSK) == datetime(2027, 1, 1, 10, tzinfo=MSK).astimezone(
        UTC
    )
    with pytest.raises(ScheduleError, match="прошлое"):
        parse_when("01.12 10:00", now, MSK)
    with pytest.raises(ScheduleError, match="Не понял"):
        parse_when("завтра", now, MSK)


def test_catch_up_one_missed() -> None:
    plan = plan_catch_up(
        now=msk(2, 10),
        overdue=[(1, msk(1, 18))],
        upcoming=[(2, msk(2, 18)), (3, msk(3, 18))],
        gap=H,
        times=SIX,
        tz=MSK,
    )
    assert plan.catch_up == [(1, msk(2, 10))]
    # 2 декабря уже есть догоняемая публикация: слот 2.12 18:00 уходит на 3.12, 3.12 на 4.12.
    assert plan.shifted == [(2, msk(3, 18)), (3, msk(4, 18))]


def test_catch_up_three_missed_spaced_by_gap() -> None:
    plan = plan_catch_up(
        now=msk(4, 9),
        overdue=[(3, msk(3, 18)), (1, msk(1, 18)), (2, msk(2, 18))],
        upcoming=[(4, msk(4, 18))],
        gap=H,
        times=SIX,
        tz=MSK,
    )
    assert plan.catch_up == [(1, msk(4, 9)), (2, msk(4, 10)), (3, msk(4, 11))]
    assert plan.shifted == [(4, msk(5, 18))]


def test_catch_up_keeps_future_that_fits() -> None:
    plan = plan_catch_up(
        now=msk(2, 23),
        overdue=[(1, msk(2, 18))],
        upcoming=[(2, msk(3, 18))],
        gap=H,
        times=SIX,
        tz=MSK,
    )
    assert plan.catch_up == [(1, msk(2, 23))]
    assert plan.shifted == []


def test_catch_up_nothing_overdue() -> None:
    plan = plan_catch_up(
        now=msk(1, 1), overdue=[], upcoming=[(1, msk(1, 18))], gap=H, times=SIX, tz=MSK
    )
    assert plan.catch_up == [] and plan.shifted == []


def test_catch_up_shift_skips_fixed_time() -> None:
    """Сдвинутая строка не встаёт на время строки с точным временем (фича 005, R9)."""
    plan = plan_catch_up(
        now=msk(4, 9),
        overdue=[(1, msk(3, 18))],
        upcoming=[(2, msk(4, 18))],
        gap=H,
        times=SIX,
        tz=MSK,
        taken=[msk(5, 18)],
    )
    assert plan.catch_up == [(1, msk(4, 9))]
    assert plan.shifted == [(2, msk(6, 18))]


def test_catch_up_skips_fixed_time() -> None:
    # Точное время другой строки ровно в момент догона: догоняемые встают после него.
    plan = plan_catch_up(
        now=msk(4, 9),
        overdue=[(1, msk(2, 18)), (2, msk(3, 18))],
        upcoming=[],
        gap=H,
        times=SIX,
        tz=MSK,
        taken=[msk(4, 9), msk(4, 11)],
    )
    assert plan.catch_up == [(1, msk(4, 10)), (2, msk(4, 12))]
