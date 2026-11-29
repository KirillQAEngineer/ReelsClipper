from __future__ import annotations

import itertools

from reelsclipper.core.reframe import (
    DEAD_ZONE,
    Face,
    Observation,
    build_trajectory,
    choose_speakers,
    iou,
    is_letterbox,
    smooth_path,
    track_faces,
)
from reelsclipper.models import Reframe

W, H = 1920, 1080


def _obs(n: int, faces_fn, fps: float = 5.0, motion=None) -> list[Observation]:  # type: ignore[no-untyped-def]
    return [
        Observation(t=i / fps, faces=tuple(faces_fn(i)), motion_cx=motion(i) if motion else None)
        for i in range(n)
    ]


def test_iou_and_tracking() -> None:
    a = Face(100, 100, 100, 100)
    assert iou(a, a) == 1.0
    assert iou(a, Face(500, 500, 10, 10)) == 0.0
    obs = _obs(5, lambda i: [Face(100 + i * 5, 100, 100, 100), Face(1500, 100, 120, 120)])
    tracks = track_faces(obs)
    ids = {tuple(sorted(t)) for t in tracks}
    assert ids == {(0, 1)}


def test_speaker_by_mouth_activity() -> None:
    def faces(i: int) -> list[Face]:
        return [
            Face(200, 300, 200, 200, mouth_activity=0.1),
            Face(1400, 300, 150, 150, mouth_activity=5.0),
        ]

    obs = _obs(20, faces)
    traj = build_trajectory(obs, W, H, speech=[(0, 10)])
    assert traj.mode == Reframe.SPEAKER
    crop_center = traj.xs[-1] + traj.crop_w / 2
    assert abs(crop_center - 1475) < 100


def test_largest_face_on_tie() -> None:
    obs = _obs(10, lambda i: [Face(200, 300, 100, 100), Face(1400, 300, 300, 300)])
    tracked = track_faces(obs)
    speakers = choose_speakers(obs, tracked, [])
    big = next(tid for tid, f in tracked[0].items() if f.w == 300)
    assert set(speakers) == {big}


def test_speaker_hold_1_5_s() -> None:
    # Говорит A, через 0,4 с B, через 0,8 с снова A: переключения нет до 1,5 с.
    def faces(i: int) -> list[Face]:
        a_act = 5.0 if (i < 2 or i >= 4) and i < 10 else 0.0
        b_act = 5.0 if (2 <= i < 4) or i >= 10 else 0.0
        return [
            Face(200, 300, 200, 200, mouth_activity=a_act),
            Face(1400, 300, 200, 200, mouth_activity=b_act),
        ]

    obs = _obs(25, faces)
    tracked = track_faces(obs)
    speakers = choose_speakers(obs, tracked, [(0, 100)])
    a_id = speakers[0]
    assert all(s == a_id for s in speakers[:10])
    assert speakers[-1] != a_id  # B говорит долго, переключение произошло


def test_dead_zone_keeps_position() -> None:
    times = [i / 5 for i in range(10)]
    targets = [960.0] + [960.0 + DEAD_ZONE * W * 0.9] * 9
    xs = smooth_path(times, targets, [False] * 10, W)
    assert all(x == 960.0 for x in xs)


def test_speed_limit() -> None:
    times = [i / 5 for i in range(10)]
    targets = [200.0] + [1700.0] * 9
    xs = smooth_path(times, targets, [False] * 10, W)
    steps = [abs(b - a) for a, b in itertools.pairwise(xs)]
    assert max(steps) <= 0.25 * W * 0.2 + 1e-6
    fast = smooth_path(times, targets, [False] + [True] * 9, W)
    assert fast[-1] > xs[-1]


def test_motion_then_center_fallback() -> None:
    motion = build_trajectory(_obs(10, lambda i: [], motion=lambda i: 1500.0), W, H)
    assert motion.mode == Reframe.MOTION
    center = build_trajectory(_obs(10, lambda i: []), W, H)
    assert center.mode == Reframe.CENTER
    assert center.xs[0] == (W - center.crop_w) / 2
    assert center.crop_w == round(H * 9 / 16)


def test_crop_stays_inside_frame() -> None:
    traj = build_trajectory(_obs(10, lambda i: [Face(1880, 300, 40, 40, mouth_activity=1)]), W, H)
    assert all(0 <= x <= W - traj.crop_w for x in traj.xs)


def test_portrait_and_square_letterbox() -> None:
    for w, h in [(1080, 1920), (1080, 1080), (1080, 1350)]:
        assert is_letterbox(w, h)
        traj = build_trajectory(_obs(3, lambda i: [Face(10, 10, 50, 50)]), w, h)
        assert traj.mode == Reframe.LETTERBOX
        assert traj.crop_w == w  # без кропа и растягивания
    assert not is_letterbox(W, H)


def test_x_at_interpolates() -> None:
    traj = build_trajectory(_obs(10, lambda i: [], motion=lambda i: 300.0 + i * 100), W, H)
    assert traj.x_at(-1) == traj.xs[0]
    assert traj.x_at(100) == traj.xs[-1]
    mid = traj.x_at((traj.times[3] + traj.times[4]) / 2)
    assert min(traj.xs[3], traj.xs[4]) <= mid <= max(traj.xs[3], traj.xs[4])
    empty = build_trajectory([], W, H)
    assert empty.x_at(1.0) == (W - empty.crop_w) / 2
