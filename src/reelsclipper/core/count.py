"""Сколько клипов резать (FR-006, data-model.md › MomentCandidate, правило N)."""

from __future__ import annotations

import math

from reelsclipper.models import MAX_CLIPS, MIN_CLIPS

LONG_SOURCE_S = 600.0  # исходник длиннее 10 минут даёт максимум клипов


def clip_count(duration_s: float) -> int:
    """Длиннее 10 минут: 10 клипов; иначе ``max(5, ceil(D / 360))`` (для ≤10 мин это 5)."""
    if duration_s <= 0:
        raise ValueError("длительность исходника должна быть положительной")
    if duration_s > LONG_SOURCE_S:
        return MAX_CLIPS
    return min(MAX_CLIPS, max(MIN_CLIPS, math.ceil(duration_s / 360)))


def candidate_count(n_clips: int) -> int:
    """``K = ceil(1.5 * N)`` кандидатов в обоих режимах (FR-012)."""
    return math.ceil(1.5 * n_clips)
