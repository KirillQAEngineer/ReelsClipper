from __future__ import annotations

import pytest

from reelsclipper.core.selection import (
    SelectionError,
    apply_selection,
    check_count,
    parse_selection,
)
from reelsclipper.models import MomentCandidate


def _cands(k: int = 11) -> list[MomentCandidate]:
    return [
        MomentCandidate(
            rank=r,
            id=f"c{r}",
            start_s=(r - 1) * 70.0,
            end_s=(r - 1) * 70.0 + 40,
            score=100 - r,
            heuristic_score=50,
            reason="Причина",
            confidence="high",
            selected=r <= 7,
        )
        for r in range(1, k + 1)
    ]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("1,3,5-8", [1, 3, 5, 6, 7, 8]),
        (" 2 , 4 ", [2, 4]),
        ("1 2 3", [1, 2, 3]),
        ("5-5,5,1", [1, 5]),
        ("", []),
    ],
)
def test_parse_selection(text: str, expected: list[int]) -> None:
    assert parse_selection(text, k=11) == expected


@pytest.mark.parametrize("text", ["1,a", "3-", "-2", "1.5", "8-5", "0", "12", "1-20"])
def test_parse_selection_errors(text: str) -> None:
    with pytest.raises(SelectionError):
        parse_selection(text, k=11)


def test_out_of_range_message() -> None:
    with pytest.raises(SelectionError, match="Нет кандидата с номером 12, есть 1–11"):
        parse_selection("1,12", k=11)


@pytest.mark.parametrize("count", [3, 4, 11])
def test_count_limits(count: int) -> None:
    with pytest.raises(SelectionError, match=f"Нужно выбрать от 5 до 10 клипов, выбрано: {count}"):
        check_count(count)


def test_apply_selection_marks_exactly_chosen() -> None:
    result = apply_selection(_cands(), [1, 3, 5, 6, 7, 8], n_clips=7)
    assert [c.rank for c in result if c.selected] == [1, 3, 5, 6, 7, 8]
    assert len(result) == 11


def test_apply_empty_means_best_n() -> None:
    result = apply_selection(_cands(), None, n_clips=7)
    assert [c.rank for c in result if c.selected] == list(range(1, 8))
    assert [c.rank for c in apply_selection(_cands(), [], 6) if c.selected] == list(range(1, 7))


def test_apply_rejects_few_and_unknown() -> None:
    with pytest.raises(SelectionError, match="выбрано: 3"):
        apply_selection(_cands(), [1, 2, 3], n_clips=7)
    with pytest.raises(SelectionError, match="номером 20"):
        apply_selection(_cands(), [1, 2, 3, 4, 20], n_clips=7)
