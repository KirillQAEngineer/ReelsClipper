"""Подбор вариантов обложки (фича 004, R11)."""

from __future__ import annotations

from itertools import pairwise

import numpy as np

from reelsclipper.core.covers import (
    FrameStats,
    face_score,
    frame_stats,
    luma_hist,
    pick_covers,
    sample_times,
    sharpness,
    similarity,
)


def _flat(value: int) -> np.ndarray:
    return np.full((48, 27), value, dtype=np.uint8)


def _noise(seed: int, lo: int = 0, hi: int = 256) -> np.ndarray:
    return np.random.default_rng(seed).integers(lo, hi, (48, 27)).astype(np.uint8)


def test_sample_times_skip_edges() -> None:
    ts = sample_times(3.0)
    assert ts[0] == 0.3 and ts[-1] <= 2.7 and all(abs(b - a - 0.5) < 1e-6 for a, b in pairwise(ts))
    assert sample_times(0.4) == [0.2]
    assert sample_times(0) == []


def test_sharpness_prefers_detail() -> None:
    assert sharpness(_noise(1)) > sharpness(_flat(128)) == 0.0
    assert sharpness(np.zeros((2, 2))) == 0.0


def test_face_score_and_hist() -> None:
    assert face_score([]) == 0.0
    assert face_score([(0.10, 0.9), (0.01, 1.0)]) == 0.9
    assert face_score([(0.025, 1.0)]) == 0.5
    h = luma_hist(_flat(10))
    assert abs(sum(h) - 1) < 1e-9 and similarity(h, h) == 1.0
    assert similarity(luma_hist(_flat(10)), luma_hist(_flat(250))) == 0.0


def test_picks_are_spread_and_distinct() -> None:
    frames = [frame_stats(t, _noise(int(t * 10))) for t in sample_times(40.0)]
    picks = pick_covers(frames, 40.0)
    assert len(picks) == 3
    ts = [p.t for p in picks]
    assert ts == sorted(ts)
    assert all(b - a >= 0.15 * 40 for a, b in pairwise(ts))
    assert all(0 <= p.score <= 100 for p in picks)


def test_face_and_sharpness_win() -> None:
    hist = luma_hist(_flat(100))
    frames = [
        FrameStats(t=1.0, sharpness=10, face=0.0, hist=hist),
        FrameStats(t=10.0, sharpness=100, face=1.0, hist=hist),
        FrameStats(t=20.0, sharpness=50, face=0.0, hist=hist),
    ]
    assert pick_covers(frames, 30.0, k=1)[0].t == 10.0


def test_similar_scene_is_penalised() -> None:
    a, b = luma_hist(_flat(30)), luma_hist(_flat(220))
    frames = [
        FrameStats(t=0.0, sharpness=100, face=0, hist=a),
        FrameStats(t=10.0, sharpness=95, face=0, hist=a),  # та же сцена
        FrameStats(t=20.0, sharpness=70, face=0, hist=b),
    ]
    assert [p.t for p in pick_covers(frames, 30.0, k=2)] == [0.0, 20.0]


def test_fewer_frames_fewer_options_and_exclude() -> None:
    hist = luma_hist(_flat(1))
    frames = [FrameStats(t=1.0, sharpness=1, face=0, hist=hist)]
    assert len(pick_covers(frames, 10.0)) == 1
    assert pick_covers(frames, 10.0, exclude=[1.2]) == []
    assert pick_covers([], 10.0) == []
    close = [FrameStats(t=t, sharpness=1, face=0, hist=hist) for t in (1.0, 1.5, 2.0)]
    assert len(pick_covers(close, 30.0)) == 1  # разнос 4,5 с не набрать
