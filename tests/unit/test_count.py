from __future__ import annotations

import pytest

from reelsclipper.core.count import candidate_count, clip_count


@pytest.mark.parametrize(
    ("duration", "expected"),
    [
        (300, 5),
        (10 * 60, 5),
        (10 * 60 + 1, 10),
        (20 * 60, 10),
        (40 * 60, 10),
        (60 * 60, 10),
        (10_800, 10),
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
