from __future__ import annotations

import itertools

import pytest

from reelsclipper.core.selection import (
    NotEnoughMoments,
    Scored,
    select_non_overlapping,
    select_preferring,
    to_candidates,
)
from reelsclipper.core.windows import Window
from reelsclipper.models import Confidence, Word


def _s(start: float, length: float, score: int, *, speech: bool = False) -> Scored:
    words: tuple[Word, ...] = ()
    if speech:
        words = tuple(
            Word(start=start + i, end=start + i + 0.8, word="слово", prob=1)
            for i in range(int(length))
        )
    w = Window(start, start + length, "текст", words, 0.8 if speech else 0.0, speech)
    return Scored(w, score, score, None, "Причина", Confidence.MEDIUM)


def _no_overlap(items: list[Scored], gap: float = 1.0) -> bool:
    ordered = sorted(items, key=lambda s: s.start)
    return all(b.start - a.end >= gap - 1e-9 for a, b in itertools.pairwise(ordered))


def test_greedy_by_score_with_gap() -> None:
    pool = [_s(0, 40, 90), _s(30, 40, 95), _s(70.5, 40, 80), _s(71, 40, 70), _s(200, 40, 10)]
    chosen = select_non_overlapping(pool, k=3, min_s=30)
    assert [c.score for c in chosen] == [95, 70, 10]  # 70.5 даёт зазор 0,5 с < 1 с
    assert _no_overlap(chosen)


def test_tie_prefers_earlier() -> None:
    pool = [_s(100, 40, 50), _s(0, 40, 50), _s(200, 40, 50)]
    chosen = select_non_overlapping(pool, k=2, min_s=30)
    assert [c.start for c in chosen] == [0, 100]


def test_shortening_when_not_enough() -> None:
    # Три окна по 60 с, в 160 с без укорачивания помещаются только два.
    pool = [_s(0, 60, 90, speech=True), _s(50, 60, 80, speech=True), _s(100, 60, 70)]
    plain = select_non_overlapping(pool, k=2, min_s=30)
    assert len(plain) == 2
    chosen = select_non_overlapping(pool, k=3, min_s=30)
    assert len(chosen) == 3
    assert _no_overlap(chosen)
    assert all(30 <= c.window.duration <= 60 for c in chosen)


def test_to_candidates_ranks_and_selection() -> None:
    pool = [_s(i * 50, 40, s) for i, s in enumerate([30, 90, 60, 90, 75, 20, 50, 85])]
    chosen = select_non_overlapping(pool, k=8, min_s=30)
    cands = to_candidates(chosen, n_clips=5)
    assert [c.rank for c in cands] == list(range(1, 9))
    assert [c.id for c in cands] == [f"c{i}" for i in range(1, 9)]
    assert [c.score for c in cands] == sorted([c.score for c in cands], reverse=True)
    assert cands[0].start_s < cands[1].start_s  # равные 90: раньше в ролике выше
    assert sum(c.selected for c in cands) == 5
    assert all(c.selected for c in cands[:5])


def test_to_candidates_not_enough() -> None:
    with pytest.raises(NotEnoughMoments):
        to_candidates([_s(0, 40, 50)], n_clips=5)


def test_packing_when_greedy_leaves_holes() -> None:
    # 300 с, нужно 8 окон по 30 с: жадный выбор по оценке оставляет дыры.
    pool = [_s(t, 30, 50 + (t * 7) % 40) for t in range(0, 271, 5)]
    pool += [_s(100, 30, 99), _s(160, 30, 98)]
    chosen = select_non_overlapping(pool, k=8, min_s=30)
    assert len(chosen) == 8
    assert _no_overlap(chosen)


def test_packing_returns_max_possible() -> None:
    pool = [_s(t, 30, 50) for t in range(0, 100, 10)]
    chosen = select_non_overlapping(pool, k=5, min_s=30)
    assert len(chosen) == 3 and _no_overlap(chosen)


def _rated(start: float, length: float, llm: int, heur: int) -> Scored:
    s = _s(start, length, round(0.6 * llm + 0.4 * heur), speech=True)
    return Scored(s.window, s.score, heur, llm, s.reason, s.confidence)


def test_preferring_keeps_llm_rated_over_unrated_neighbour() -> None:
    """Окно без LLM с чистой эвристикой 82 не вытесняет пересекающееся оценённое (0,6·70+0,4·82)."""
    rated = [_rated(0, 40, 70, 82), _rated(100, 40, 90, 60)]
    unrated = [_s(5, 40, 82, speech=True), _s(200, 40, 50, speech=True)]
    chosen = select_preferring(rated, unrated, k=3, min_s=30)
    assert [c.start for c in sorted(chosen, key=lambda c: c.start)] == [0, 100, 200]
    assert sum(c.llm_score is not None for c in chosen) == 2
    plain = select_non_overlapping(rated + unrated, k=3, min_s=30)
    assert any(c.start == 5 for c in plain)  # без предпочтения так и было


def test_preferring_without_rated_and_fallback() -> None:
    unrated = [_s(i * 50.0, 40, 50 + i, speech=True) for i in range(3)]
    assert len(select_preferring([], unrated, k=3, min_s=30)) == 3
    # оценённые занимают всё так, что остальным нет места: выбор по всем окнам
    rated = [_rated(0, 140, 90, 90)]
    chosen = select_preferring(rated, unrated, k=3, min_s=30)
    assert len(chosen) == 3 and _no_overlap(chosen)
