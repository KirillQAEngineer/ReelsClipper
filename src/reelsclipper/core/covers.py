"""Подбор вариантов обложки Reel (фича 004, research.md R11). Без ввода-вывода.

Кадры клипа берутся раз в 0,5 с в уменьшенном виде. Оценка кадра: резкость (дисперсия
лапласиана) и крупность лица. Жадно выбираются лучшие кадры с разносом по времени не
меньше доли длины клипа и со штрафом за похожесть на уже выбранные (разница гистограмм
яркости): варианты должны отличаться, а не быть тремя соседними кадрами одной сцены.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np
from numpy.typing import NDArray

SAMPLE_STEP_S = 0.5
SAMPLE_SIZE = (270, 480)  # ширина, высота уменьшенного кадра
AUTO_OPTIONS = 3
MIN_GAP_FRACTION = 0.15
EDGE_S = 0.3  # первые и последние кадры часто смазаны склейкой
HIST_BINS = 16
SHARP_WEIGHT = 0.6
FACE_WEIGHT = 0.4
SIMILARITY_PENALTY = 0.5
FACE_FULL_AREA = 0.05  # лицо на 5% кадра и крупнее считается «крупным»


@dataclass(frozen=True)
class FrameStats:
    t: float
    sharpness: float
    face: float  # 0..1: крупность лучшего лица с учётом уверенности
    hist: tuple[float, ...]


@dataclass(frozen=True)
class CoverPick:
    t: float
    score: float  # 0..100


def sample_times(duration_s: float, step: float = SAMPLE_STEP_S) -> list[float]:
    """Моменты выборки кадров без краёв клипа."""
    if duration_s <= 2 * EDGE_S:
        return [round(duration_s / 2, 3)] if duration_s > 0 else []
    out: list[float] = []
    t = EDGE_S
    while t <= duration_s - EDGE_S + 1e-9:
        out.append(round(t, 3))
        t += step
    return out


def sharpness(gray: NDArray[Any]) -> float:
    """Дисперсия дискретного лапласиана: чем больше, тем резче кадр."""
    g = np.asarray(gray, dtype=np.float64)
    if g.ndim != 2 or min(g.shape) < 3:
        return 0.0
    lap = -4 * g[1:-1, 1:-1] + g[:-2, 1:-1] + g[2:, 1:-1] + g[1:-1, :-2] + g[1:-1, 2:]
    return float(lap.var())


def luma_hist(gray: NDArray[Any]) -> tuple[float, ...]:
    g = np.asarray(gray, dtype=np.float64)
    counts, _ = np.histogram(g, bins=HIST_BINS, range=(0, 256))
    total = counts.sum()
    if total == 0:
        return tuple(0.0 for _ in range(HIST_BINS))
    return tuple(float(c) / float(total) for c in counts)


def face_score(faces: Sequence[tuple[float, float]]) -> float:
    """``faces``: пары (доля площади кадра, уверенность). Берётся лучшее лицо."""
    best = 0.0
    for area, conf in faces:
        best = max(best, min(1.0, area / FACE_FULL_AREA) * max(0.0, min(1.0, conf)))
    return best


def frame_stats(
    t: float,
    gray: NDArray[Any],
    faces: Sequence[tuple[float, float]] = (),
) -> FrameStats:
    return FrameStats(t=t, sharpness=sharpness(gray), face=face_score(faces), hist=luma_hist(gray))


def similarity(a: tuple[float, ...], b: tuple[float, ...]) -> float:
    """Пересечение нормированных гистограмм: 1 одинаковые, 0 совсем разные."""
    return float(sum(min(x, y) for x, y in zip(a, b, strict=True)))


def pick_covers(
    frames: Sequence[FrameStats],
    duration_s: float,
    k: int = AUTO_OPTIONS,
    min_gap_fraction: float = MIN_GAP_FRACTION,
    exclude: Sequence[float] = (),
) -> list[CoverPick]:
    """До ``k`` лучших непохожих кадров с разносом ``min_gap_fraction`` длины клипа.

    ``exclude``: моменты, которые уже есть среди вариантов (например, момент шаблона).
    Кадров меньше или все слишком близко друг к другу: вариантов меньше ``k``.
    """
    if not frames or k <= 0:
        return []
    top_sharp = max(f.sharpness for f in frames) or 1.0
    base = {f.t: SHARP_WEIGHT * (f.sharpness / top_sharp) + FACE_WEIGHT * f.face for f in frames}
    gap = max(0.0, duration_s * min_gap_fraction)
    taken: list[FrameStats] = []
    blocked = list(exclude)
    picks: list[CoverPick] = []
    for _ in range(k):
        best: tuple[float, FrameStats] | None = None
        for f in frames:
            if any(abs(f.t - t) < gap for t in blocked):
                continue
            penalty = max((similarity(f.hist, o.hist) for o in taken), default=0.0)
            score = base[f.t] - SIMILARITY_PENALTY * penalty
            if best is None or score > best[0] + 1e-12:
                best = (score, f)
        if best is None:
            break
        chosen = best[1]
        taken.append(chosen)
        blocked.append(chosen.t)
        picks.append(CoverPick(t=chosen.t, score=round(max(0.0, base[chosen.t]) * 100, 1)))
    return sorted(picks, key=lambda p: p.t)
