"""Траектория кропа 9:16 (FR-014, research.md R7). Только логика, кадры читает этап render.

Вход: наблюдения с частотой ~5 fps (лица с активностью рта, центр движения), интервалы
речи. Выход: координата левого края окна 9:16 полной высоты для каждого наблюдения и
режим рефрейма. Окно стоит на месте весь клип (камера не двигается): позиция берётся один
раз по медиане целей, чтобы кадр не «ездил» за говорящим.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from statistics import median

from reelsclipper.models import Reframe

HOLD_S = 1.5  # минимальное удержание говорящего
IOU_MATCH = 0.3
SPEECH_WEIGHT_OFF = 0.3  # множитель активности рта вне речи
ACTIVITY_WINDOW_S = 1.0


@dataclass(frozen=True)
class Face:
    x: float
    y: float
    w: float
    h: float
    score: float = 1.0
    mouth_activity: float = 0.0

    @property
    def cx(self) -> float:
        return self.x + self.w / 2

    @property
    def area(self) -> float:
        return self.w * self.h


@dataclass(frozen=True)
class Observation:
    t: float  # секунды от начала клипа
    faces: tuple[Face, ...] = ()
    motion_cx: float | None = None  # центр масс разницы кадров, если есть движение


@dataclass
class Trajectory:
    mode: Reframe
    frame_w: int
    frame_h: int
    crop_w: int
    times: list[float] = field(default_factory=list)
    xs: list[float] = field(default_factory=list)  # левый край окна
    sources: list[str] = field(default_factory=list)  # speaker | motion | center на точку

    def x_at(self, t: float) -> float:
        """Линейная интерполяция левого края для момента ``t``."""
        if not self.xs:
            return (self.frame_w - self.crop_w) / 2
        if t <= self.times[0]:
            return self.xs[0]
        if t >= self.times[-1]:
            return self.xs[-1]
        lo, hi = 0, len(self.times) - 1
        while hi - lo > 1:
            mid = (lo + hi) // 2
            if self.times[mid] <= t:
                lo = mid
            else:
                hi = mid
        t0, t1 = self.times[lo], self.times[hi]
        a = (t - t0) / (t1 - t0) if t1 > t0 else 0.0
        return self.xs[lo] + a * (self.xs[hi] - self.xs[lo])


def iou(a: Face, b: Face) -> float:
    x1, y1 = max(a.x, b.x), max(a.y, b.y)
    x2, y2 = min(a.x + a.w, b.x + b.w), min(a.y + a.h, b.y + b.h)
    inter = max(0.0, x2 - x1) * max(0.0, y2 - y1)
    union = a.area + b.area - inter
    return inter / union if union > 0 else 0.0


def track_faces(observations: list[Observation]) -> list[dict[int, Face]]:
    """Сопоставление лиц между наблюдениями по IoU: на выходе ``{track_id: Face}`` на кадр."""
    tracks: list[dict[int, Face]] = []
    last: dict[int, Face] = {}
    next_id = 0
    for obs in observations:
        current: dict[int, Face] = {}
        free = dict(last)
        for face in sorted(obs.faces, key=lambda f: -f.area):
            best_id, best_iou = None, IOU_MATCH
            for tid, prev in free.items():
                score = iou(face, prev)
                if score >= best_iou:
                    best_id, best_iou = tid, score
            if best_id is None:
                best_id = next_id
                next_id += 1
            else:
                del free[best_id]
            current[best_id] = face
        tracks.append(current)
        # Трек живёт одно пропущенное наблюдение, чтобы пережить промах детектора.
        last = current | {k: v for k, v in free.items() if k not in current}
    return tracks


def _speaking(t: float, speech: list[tuple[float, float]]) -> bool:
    return any(s <= t <= e for s, e in speech)


def choose_speakers(
    observations: list[Observation],
    tracked: list[dict[int, Face]],
    speech: list[tuple[float, float]],
    hold_s: float = HOLD_S,
) -> list[int | None]:
    """Активный трек на каждое наблюдение: по активности рта с учётом речи, удержание hold_s.

    При равенстве активности выбирается крупнейшее лицо.
    """
    chosen: list[int | None] = []
    current: int | None = None
    since = -1e9
    for i, obs in enumerate(observations):
        faces = tracked[i]
        if not faces:
            chosen.append(None)
            continue
        weights: dict[int, float] = {}
        for j, other in enumerate(observations):
            if abs(other.t - obs.t) > ACTIVITY_WINDOW_S / 2:
                continue
            factor = 1.0 if _speaking(other.t, speech) else SPEECH_WEIGHT_OFF
            for tid, face in tracked[j].items():
                if tid in faces:
                    weights[tid] = weights.get(tid, 0.0) + face.mouth_activity * factor
        best = max(faces, key=lambda tid: (round(weights.get(tid, 0.0), 6), faces[tid].area))
        if (
            current is None
            or current not in faces
            or (
                best != current
                and obs.t - since >= hold_s
                and weights.get(best, 0.0) > weights.get(current, 0.0)
            )
        ):
            current, since = best, obs.t
        chosen.append(current)
    return chosen


def is_letterbox(frame_w: int, frame_h: int) -> bool:
    """Вертикальный или квадратный исходник: кропа нет, вписывание без растягивания."""
    return frame_w / frame_h <= 1.02


def build_trajectory(
    observations: list[Observation],
    frame_w: int,
    frame_h: int,
    speech: list[tuple[float, float]] | None = None,
) -> Trajectory:
    """Полный расчёт: треки, говорящий, цели, сглаживание и режим рефрейма."""
    crop_w = min(frame_w, round(frame_h * 9 / 16))
    if is_letterbox(frame_w, frame_h):
        return Trajectory(Reframe.LETTERBOX, frame_w, frame_h, frame_w)
    times = [o.t for o in observations]
    tracked = track_faces(observations)
    speakers = choose_speakers(observations, tracked, speech or [])
    targets: list[float] = []
    sources: list[str] = []
    for i, obs in enumerate(observations):
        sp = speakers[i]
        if sp is not None:
            targets.append(tracked[i][sp].cx)
            sources.append("speaker")
        elif obs.motion_cx is not None:
            targets.append(obs.motion_cx)
            sources.append("motion")
        else:
            targets.append(frame_w / 2)
            sources.append("center")
    counts = Counter(sources)
    if counts["speaker"] and counts["speaker"] >= counts["motion"]:
        mode = Reframe.SPEAKER
    elif counts["motion"]:
        mode = Reframe.MOTION
    else:
        mode = Reframe.CENTER
    # Берём цели только основного источника, один раз на клип: окно неподвижно.
    main = {Reframe.SPEAKER: "speaker", Reframe.MOTION: "motion", Reframe.CENTER: "center"}[mode]
    center = (
        median(t for t, src in zip(targets, sources, strict=True) if src == main)
        if targets
        else frame_w / 2
    )
    x = min(max(center - crop_w / 2, 0.0), frame_w - crop_w)
    return Trajectory(mode, frame_w, frame_h, crop_w, times, [x] * len(times), sources)
