"""Этап render: рефрейм 9:16 и кодирование клипов 1080×1920 (FR-013…FR-015, research.md R7)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from reelsclipper.core.reframe import Face, Observation, Trajectory, build_trajectory
from reelsclipper.models import (
    CLIP_HEIGHT,
    CLIP_WIDTH,
    ClipEdit,
    Job,
    MomentCandidate,
    Reframe,
    Stage,
)
from reelsclipper.stages import (
    StageContext,
    StageFailed,
    atomic_write_text,
    commit_tmp,
    tmp_target,
)
from reelsclipper.stages.download import load_source
from reelsclipper.stages.select import load_candidates, load_transcript

STAGE = Stage.RENDER
SAMPLE_FPS = 5.0
ANALYSIS_WIDTH = 640
MOTION_THRESHOLD = 2.0


def output_fps(src_fps: float) -> float:
    """fps исходника в пределах 24–60, иначе 30 (research.md R7)."""
    return round(src_fps, 3) if 24 <= src_fps <= 60 else 30.0


def auto_in_time_order(job: Job, ctx: StageContext) -> list[MomentCandidate]:
    """Выбранные моменты как их нарезала система; номер клипа = место по времени."""
    return sorted(load_candidates(job, ctx).selected, key=lambda c: c.start_s)


def edit_path(job: Job, index: int) -> Path:
    return job.job_dir / "publish" / "edits" / f"clip_{index:02d}.json"


def load_edit(job: Job, index: int) -> ClipEdit | None:
    """Правка владельца (фича 005, data-model.md › ClipEdit); нет файла = как выбрала система."""
    path = edit_path(job, index)
    if not path.exists():
        return None
    return ClipEdit.model_validate_json(path.read_text(encoding="utf-8"))


def selected_in_time_order(job: Job, ctx: StageContext) -> list[MomentCandidate]:
    """Отрезки клипов с учётом обрезки владельцем (US2): номера клипов не меняются."""
    out: list[MomentCandidate] = []
    for index, cand in enumerate(auto_in_time_order(job, ctx), start=1):
        edit = load_edit(job, index)
        if edit is not None:
            # Без валидации: у правки свои лимиты (3 с – 15 мин), а не 30–60 с кандидата.
            cand = cand.model_copy(update={"start_s": edit.start_s, "end_s": edit.end_s})
        out.append(cand)
    return out


def render_paths(job: Job, index: int) -> tuple[Path, Path]:
    base = job.job_dir / "work" / "render"
    return base / f"clip_{index:02d}.mp4", base / f"clip_{index:02d}.json"


class FrameReader:
    """Последовательное чтение кадров OpenCV: кадр, действующий в момент ``t``."""

    def __init__(self, path: Path, src_fps: float) -> None:
        self.cap = cv2.VideoCapture(str(path))
        if not self.cap.isOpened():
            raise StageFailed(f"Не удалось открыть исходник {path.name}")
        self.step = 1.0 / src_fps if src_fps > 0 else 1 / 30
        self.cur: Any = None
        self.cur_ts = -1.0
        self.nxt: Any = None
        self.nxt_ts = -1.0

    def close(self) -> None:
        self.cap.release()

    def _read(self) -> tuple[Any, float]:
        ok, frame = self.cap.read()
        if not ok:
            return None, float("inf")
        ts = self.cap.get(cv2.CAP_PROP_POS_MSEC) / 1000.0
        return frame, ts

    def seek(self, t: float) -> None:
        self.cap.set(cv2.CAP_PROP_POS_MSEC, max(0.0, t) * 1000.0)
        self.cur, self.cur_ts = self._read()
        if self.cur is None:
            raise StageFailed("Не удалось прочитать кадры исходника")
        self.nxt, self.nxt_ts = self._read()

    def frame_at(self, t: float) -> Any:
        while self.nxt is not None and self.nxt_ts <= t + 1e-6:
            self.cur, self.cur_ts = self.nxt, self.nxt_ts
            self.nxt, self.nxt_ts = self._read()
        return self.cur


def _mouth_activity(face: Face, gray: Any, prev: Any, scale: float) -> float:
    x0 = int((face.x + face.w * 0.25) / scale)
    x1 = int((face.x + face.w * 0.75) / scale)
    y0 = int((face.y + face.h * 0.65) / scale)
    y1 = int((face.y + face.h * 0.95) / scale)
    h, w = gray.shape[:2]
    x0, x1, y0, y1 = max(0, x0), min(w, x1), max(0, y0), min(h, y1)
    if x1 <= x0 or y1 <= y0:
        return 0.0
    a = gray[y0:y1, x0:x1].astype(np.int16)
    b = prev[y0:y1, x0:x1].astype(np.int16)
    return float(np.abs(a - b).mean())


def observe(
    reader: FrameReader, start: float, duration: float, ctx: StageContext
) -> list[Observation]:
    """Наблюдения 5 fps на копии шириной 640 px: лица с активностью рта и центр движения."""
    reader.seek(start)
    faces_adapter = ctx.adapters.faces
    observations: list[Observation] = []
    prev_gray: Any = None
    n = max(1, int(duration * SAMPLE_FPS))
    for i in range(n):
        t = i / SAMPLE_FPS
        frame = reader.frame_at(start + t)
        h, w = frame.shape[:2]
        scale = w / ANALYSIS_WIDTH if w > ANALYSIS_WIDTH else 1.0
        small = cv2.resize(frame, (round(w / scale), round(h / scale))) if scale != 1 else frame
        gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
        faces: list[Face] = []
        if faces_adapter is not None:
            try:
                faces = [
                    Face(f.x * scale, f.y * scale, f.w * scale, f.h * scale, f.score)
                    for f in faces_adapter.detect(small)
                ]
            except Exception as exc:  # модель недоступна: дальше без лиц
                ctx.log.warning("render.faces_unavailable", STAGE, error=str(exc))
                faces_adapter = ctx.adapters.faces = None
        motion_cx = None
        if prev_gray is not None:
            faces = [
                Face(f.x, f.y, f.w, f.h, f.score, _mouth_activity(f, gray, prev_gray, scale))
                for f in faces
            ]
            diff = cv2.absdiff(gray, prev_gray)
            if float(diff.mean()) > MOTION_THRESHOLD:
                cols = diff.sum(axis=0).astype(np.float64)
                motion_cx = float((cols * np.arange(cols.size)).sum() / cols.sum()) * scale
        observations.append(Observation(t=t, faces=tuple(faces), motion_cx=motion_cx))
        prev_gray = gray
    return observations


def compose_letterbox(frame: Any) -> Any:
    """Кадр вписан по ширине на размытый фон из того же кадра, без растягивания."""
    h, w = frame.shape[:2]
    cover = max(CLIP_WIDTH / w, CLIP_HEIGHT / h)
    bw, bh = round(w * cover), round(h * cover)
    bg = cv2.resize(frame, (bw, bh))
    x0, y0 = (bw - CLIP_WIDTH) // 2, (bh - CLIP_HEIGHT) // 2
    bg = bg[y0 : y0 + CLIP_HEIGHT, x0 : x0 + CLIP_WIDTH]
    bg = cv2.GaussianBlur(cv2.resize(bg, (CLIP_WIDTH // 8, CLIP_HEIGHT // 8)), (0, 0), 6)
    bg = cv2.resize(bg, (CLIP_WIDTH, CLIP_HEIGHT))
    fit = min(CLIP_WIDTH / w, CLIP_HEIGHT / h)
    fw, fh = round(w * fit), round(h * fit)
    fg = cv2.resize(frame, (fw, fh), interpolation=cv2.INTER_AREA)
    ox, oy = (CLIP_WIDTH - fw) // 2, (CLIP_HEIGHT - fh) // 2
    bg[oy : oy + fh, ox : ox + fw] = fg
    return bg


def compose_crop(frame: Any, traj: Trajectory, t: float) -> Any:
    x = round(traj.x_at(t))
    x = max(0, min(x, frame.shape[1] - traj.crop_w))
    crop = frame[:, x : x + traj.crop_w]
    return cv2.resize(crop, (CLIP_WIDTH, CLIP_HEIGHT), interpolation=cv2.INTER_LINEAR)


def render_clip(
    job: Job,
    ctx: StageContext,
    cand: MomentCandidate,
    index: int,
    speech: list[tuple[float, float]],
) -> tuple[Path, Path]:
    source = load_source(job, ctx.settings)
    video = job.job_dir / source.path
    mp4, meta = render_paths(job, index)
    duration = cand.end_s - cand.start_s
    fps = output_fps(source.fps)
    reader = FrameReader(video, source.fps)
    try:
        if source.orientation == "landscape":
            observations = observe(reader, cand.start_s, duration, ctx)
            traj = build_trajectory(observations, source.width, source.height, speech)
        else:
            traj = build_trajectory([], source.width, source.height)
        tmp = tmp_target(mp4)
        info = ctx.adapters.ffmpeg.stream_info(video)
        proc = ctx.adapters.ffmpeg.start_encoder(
            tmp,
            width=CLIP_WIDTH,
            height=CLIP_HEIGHT,
            fps=fps,
            audio_src=video,
            start_s=cand.start_s,
            duration_s=duration,
            has_audio=info.has_audio,
        )
        reader.seek(cand.start_s)
        n_frames = round(duration * fps)
        try:
            for i in range(n_frames):
                t = i / fps
                frame = reader.frame_at(cand.start_s + t)
                out = (
                    compose_letterbox(frame)
                    if traj.mode == Reframe.LETTERBOX
                    else compose_crop(frame, traj, t)
                )
                assert proc.stdin is not None
                proc.stdin.write(np.ascontiguousarray(out).tobytes())
        except BrokenPipeError:
            pass
        ctx.adapters.ffmpeg.finish_encoder(proc)
    finally:
        reader.close()
    v_dur, a_dur = ctx.adapters.ffmpeg.stream_durations(tmp)
    if a_dur is not None and abs(v_dur - a_dur) > 1.0 / fps + 0.03:
        raise StageFailed(
            f"Звук и видео клипа {index} разошлись на {abs(v_dur - a_dur):.2f} с (FR-015)"
        )
    commit_tmp(tmp, mp4)
    data = {
        "index": index,
        "candidate_id": cand.id,
        "start_s": cand.start_s,
        "end_s": cand.end_s,
        "fps": fps,
        "frames": n_frames,
        "reframe": traj.mode.value,
        "crop_w": traj.crop_w,
        "trajectory": {"times": traj.times, "xs": [round(x, 1) for x in traj.xs]},
    }
    atomic_write_text(meta, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    return mp4, meta


def _already_rendered(mp4: Path, meta: Path, cand: MomentCandidate) -> bool:
    """Готовый клип после прерывания не пересоздаётся (файлы пишутся атомарно, US3)."""
    if not (mp4.exists() and meta.exists()):
        return False
    try:
        data = json.loads(meta.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return bool(
        data.get("candidate_id") == cand.id
        and abs(float(data.get("start_s", -1)) - cand.start_s) < 1e-3
        and abs(float(data.get("end_s", -1)) - cand.end_s) < 1e-3
    )


def run(job: Job, ctx: StageContext) -> list[Path]:
    selected = selected_in_time_order(job, ctx)
    transcript = load_transcript(job)
    words = [w for s in transcript.segments for w in s.words]
    out_dir = job.job_dir / "work" / "render"
    out_dir.mkdir(parents=True, exist_ok=True)
    keep = {render_paths(job, i)[k].name for i in range(1, len(selected) + 1) for k in (0, 1)}
    for stale in out_dir.glob("clip_*"):
        if stale.name not in keep:
            stale.unlink()
    outputs: list[Path] = []
    for index, cand in enumerate(selected, start=1):
        ctx.log.info("render.progress", STAGE, done=index - 1, total=len(selected))
        outputs += _render_index(job, ctx, cand, index, words)
    return outputs


def _render_index(
    job: Job, ctx: StageContext, cand: MomentCandidate, index: int, words: list[Any]
) -> list[Path]:
    speech = [
        (w.start - cand.start_s, w.end - cand.start_s)
        for w in words
        if w.end > cand.start_s and w.start < cand.end_s
    ]
    mp4, meta = render_paths(job, index)
    if _already_rendered(mp4, meta, cand):
        ctx.log.info("render.clip.skip", STAGE, index=index, candidate=cand.id)
        return [mp4, meta]
    ctx.log.info("render.clip.start", STAGE, index=index, candidate=cand.id)
    mp4, meta = render_clip(job, ctx, cand, index, speech)
    reframe = json.loads(meta.read_text(encoding="utf-8"))["reframe"]
    ctx.log.info("render.clip.done", STAGE, index=index, reframe=reframe)
    return [mp4, meta]


def render_one(job: Job, ctx: StageContext, index: int) -> list[Path]:
    """Перекодирует один клип по текущему отрезку (обрезка, US2, R2 шаг 2)."""
    selected = selected_in_time_order(job, ctx)
    if not 1 <= index <= len(selected):
        raise StageFailed(f"Клипа {index} в задаче нет")
    transcript = load_transcript(job)
    words = [w for s in transcript.segments for w in s.words]
    (job.job_dir / "work" / "render").mkdir(parents=True, exist_ok=True)
    return _render_index(job, ctx, selected[index - 1], index, words)


def load_render_meta(job: Job, index: int) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(render_paths(job, index)[1].read_text(encoding="utf-8"))
    return data


__all__ = ["load_edit", "load_render_meta", "render_one", "run"]
