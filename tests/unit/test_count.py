from __future__ import annotations

import pytest

from reelsclipper.core.count import candidate_count, clip_count


@pytest.mark.parametrize(
    ("duration", "expected"),
    [
        (300, 5),
        (20 * 60, 5),
        (40 * 60, 7),
        (60 * 60, 10),
        (2 * 3600, 10),
        (10_800, 10),
        (36 * 60, 6),
        (36 * 60 + 1, 7),
    ],
)
def test_clip_count(duration: float, expected: int) -> None:
    assert clip_count(duration) == expected


def test_clip_count_rejects_non_positive() -> None:
    with pytest.raises(ValueError):
        clip_count(0)


@pytest.mark.parametrize(("n", "k"), [(5, 8), (6, 9), (7, 11), (10, 15)])
def test_candidate_count(n: int, k: int) -> None:
    assert candidate_count(n) == k
