"""T034: границы Reel при обрезке владельцем (фича 005, US2, research.md R2–R4)."""

from __future__ import annotations

import pytest

from reelsclipper.core.trim import (
    TrimError,
    check_bounds,
    phrase_edges,
    resolve,
    shift_cover,
    snap_to_phrase,
)
from reelsclipper.models import Word


def w(start: float, end: float, text: str = "слово") -> Word:
    return Word(start=start, end=end, word=text, prob=0.9)


# Две фразы: 10.0–11.4 (три слова почти без пауз) и 12.0–13.0.
WORDS = [w(10.0, 10.5), w(10.55, 11.0), w(11.05, 11.4), w(12.0, 13.0)]


def test_phrase_edges_only_at_pauses() -> None:
    starts, ends = phrase_edges(WORDS)
    assert starts == [9.85, 11.85]
    # Конец фразы +0,25 с, но не заходя в соседнее слово.
    assert ends == [11.65, 13.25]
    tight = [w(1.0, 2.0), w(2.3, 3.0)]  # пауза 0,3 с: PAD_AFTER не залезает в слово
    assert phrase_edges(tight) == ([0.85, 2.15], [2.25, 3.25])


def test_snap_inside_word_goes_to_nearest_phrase_edge() -> None:
    assert snap_to_phrase(WORDS, 10.7, "start") == 9.85
    assert snap_to_phrase(WORDS, 11.3, "start") == 11.85
    assert snap_to_phrase(WORDS, 10.2, "end") == 11.65
    assert snap_to_phrase(WORDS, 12.5, "end") == 13.25


def test_snap_short_gap_inside_phrase_counts_as_word() -> None:
    # 10.52 это щель 0,05 с между словами одной фразы: граница уходит к фразе.
    assert snap_to_phrase(WORDS, 10.52, "end") == 11.65


def test_snap_keeps_time_in_pause_or_without_words() -> None:
    assert snap_to_phrase(WORDS, 11.7, "start") == 11.7  # пауза 0,6 с между фразами
    assert snap_to_phrase(WORDS, 5.0, "end") == 5.0  # до первого слова
    assert snap_to_phrase(WORDS, 20.0, "start") == 20.0  # после последнего
    assert snap_to_phrase([], 10.7, "start") == 10.7


def test_snap_is_idempotent() -> None:
    for t in (9.85, 11.85, 11.65, 13.25):
        kind = "start" if t in (9.85, 11.85) else "end"
        assert snap_to_phrase(WORDS, t, kind) == t  # type: ignore[arg-type]


def test_bounds_stop_at_source_edges() -> None:
    b = check_bounds(-4.0, 40.0, 600.0)
    assert (b.start_s, b.end_s) == (0.0, 40.0)
    assert any("начало ролика" in m for m in b.warnings)
    b = check_bounds(570.0, 610.0, 600.0)
    assert b.end_s == 600.0 and any("конец ролика" in m for m in b.warnings)


def test_length_outside_reels_limits_is_error() -> None:
    with pytest.raises(TrimError, match="от 3 с до 15 мин"):
        check_bounds(10.0, 12.5, 600.0)
    with pytest.raises(TrimError, match="от 3 с до 15 мин"):
        check_bounds(0.0, 901.0, 2000.0)
    with pytest.raises(TrimError, match="позже начала"):
        check_bounds(20.0, 10.0, 600.0)
    assert check_bounds(0.0, 900.0, 2000.0).duration_s == 900.0
    assert check_bounds(10.0, 13.0, 600.0).duration_s == 3.0


def test_length_outside_auto_range_is_warning() -> None:
    assert check_bounds(0.0, 45.0, 600.0).warnings == []
    short = check_bounds(0.0, 20.0, 600.0)
    assert any("вне обычных 30–60 с" in m for m in short.warnings)
    long = check_bounds(0.0, 90.0, 600.0, auto_min_s=30, auto_max_s=60)
    assert any("90.0 с" in m for m in long.warnings)


def test_resolve_snaps_then_checks() -> None:
    b = resolve(WORDS, 10.7, 12.5, 600.0, auto_min_s=1, auto_max_s=10)
    assert (b.start_s, b.end_s) == (9.85, 13.25)
    exact = resolve(WORDS, 10.7, 13.9, 600.0, snap=False, auto_min_s=1, auto_max_s=10)
    assert (exact.start_s, exact.end_s) == (10.7, 13.9)


def test_shift_cover_keeps_same_source_frame() -> None:
    # Обложка на 5 с клипа, начало сдвинули на +3 с: тот же кадр теперь на 2 с.
    assert shift_cover(5.0, 100.0, 103.0, 40.0) == 2.0
    assert shift_cover(5.0, 100.0, 97.0, 40.0) == 8.0
    # Кадр вырезан: момент упирается в пределы нового Reel.
    assert shift_cover(1.0, 100.0, 103.0, 40.0) == 0.0
    assert shift_cover(39.0, 100.0, 90.0, 20.0) == 19.9
    assert shift_cover(None, 100.0, 103.0, 40.0) is None
