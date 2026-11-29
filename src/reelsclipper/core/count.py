"""Сколько клипов резать (FR-006, data-model.md › MomentCandidate, правило N)."""

from __future__ import annotations

import math

from reelsclipper.models import MAX_CLIPS, MIN_CLIPS


def clip_count(duration_s: float) -> int:
    """``N = min(10, max(5, ceil(duration_s / 360)))``: один клип на 6 минут исходника."""
    if duration_s <= 0:
        raise ValueError("длительность исходника должна быть положительной")
    return min(MAX_CLIPS, max(MIN_CLIPS, math.ceil(duration_s / 360)))


def candidate_count(n_clips: int) -> int:
    """``K = ceil(1.5 * N)`` кандидатов в обоих режимах (FR-012)."""
    return math.ceil(1.5 * n_clips)
