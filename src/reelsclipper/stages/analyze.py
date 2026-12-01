"""Этап analyze: WAV, транскрипт, громкость, смены сцен, движение (research.md R2, R3)."""

from __future__ import annotations

import time
import wave
from pathlib import Path

import numpy as np

from reelsclipper.models import Job, JobKind, Signals, Stage, Transcript
from reelsclipper.stages import StageContext, atomic_write_json, tmp_target
from reelsclipper.stages.download import load_source

STAGE = Stage.ANALYZE
WINDOW_S = 0.5


def loudness_z(wav_path: Path, window_s: float = WINDOW_S) -> list[float]:
    """RMS на окно ``window_s`` по 16-битному WAV, нормированный в z-оценки по ролику."""
    rms: list[float] = []
    with wave.open(str(wav_path), "rb") as wf:
        rate = wf.getframerate()
        channels = wf.getnchannels()
        block = max(1, int(rate * window_s))
        while True:
            raw = wf.readframes(block)
            if not raw:
                break
            data = np.frombuffer(raw, dtype=np.int16).astype(np.float64)
            if channels > 1:
                data = data.reshape(-1, channels).mean(axis=1)
            rms.append(float(np.sqrt(np.mean(data**2))) if data.size else 0.0)
    if not rms:
        return []
    arr = np.log10(np.asarray(rms) + 1.0)
    std = float(arr.std())
    if std < 1e-9:
        return [0.0] * len(rms)
    return [round(float(v), 4) for v in (arr - arr.mean()) / std]


def speech_ratio(transcript: Transcript, duration_s: float) -> float:
    """Доля времени ролика, занятая словами (с объединением пересечений)."""
    spans = sorted((w.start, w.end) for s in transcript.segments for w in s.words)
    if not spans:
        spans = sorted((s.start, s.end) for s in transcript.segments if s.text.strip())
    total, cur_s, cur_e = 0.0, None, 0.0
    for s, e in spans:
        if cur_s is None or s > cur_e:
            if cur_s is not None:
                total += cur_e - cur_s
            cur_s, cur_e = s, e
        else:
            cur_e = max(cur_e, e)
    if cur_s is not None:
        total += cur_e - cur_s
    return round(min(1.0, total / duration_s), 4) if duration_s > 0 else 0.0


def needs_speech(job: Job, ctx: StageContext, video: Path) -> bool:
    """Свой ролик распознаётся только с галочкой «Субтитры» или «Заголовок» (US5, R10)."""
    from reelsclipper import uploads

    options = uploads.load_options(job)
    if options is None:
        return True
    if not (options.subtitles or options.hook):
        return False
    if not ctx.adapters.ffmpeg.stream_info(video).has_audio:
        ctx.log.warning("analyze.no_audio", STAGE, message=uploads.WARN_NO_AUDIO)
        return False
    return True


def run(job: Job, ctx: StageContext) -> list[Path]:
    source = load_source(job, ctx.settings)
    video = job.job_dir / source.path
    out = job.job_dir / "analysis"
    if not needs_speech(job, ctx, video):
        ctx.log.info("analyze.skip", STAGE, reason="Свой ролик без субтитров и заголовка")
        return [
            atomic_write_json(out / "transcript.json", Transcript()),
            atomic_write_json(out / "signals.json", Signals(window_s=WINDOW_S, speech_ratio=0.0)),
        ]
    wav = out / "audio.wav"
    if not wav.exists():
        tmp = tmp_target(wav)
        ctx.adapters.ffmpeg.extract_wav(video, tmp)
        tmp.replace(wav)
    ctx.log.info("analyze.transcribe.start", STAGE)
    transcriber = ctx.adapters.transcriber
    if hasattr(transcriber, "on_progress"):
        last = [0.0]

        def report(done: float, total: float) -> None:
            now = time.monotonic()
            if now - last[0] >= 2.0:
                last[0] = now
                ctx.log.info("analyze.progress", STAGE, done=round(done, 1), total=round(total, 1))

        transcriber.on_progress = report
    transcript: Transcript = transcriber.transcribe(wav)
    ctx.log.info(
        "analyze.transcribe.done",
        STAGE,
        language=transcript.language,
        segments=len(transcript.segments),
    )
    if job.kind == JobKind.UPLOAD:
        # Свой ролик не выбирает моменты: смены сцен и движение не нужны.
        cuts, motion = [], []
    else:
        cuts, motion = ctx.adapters.ffmpeg.scenes_and_motion(video, WINDOW_S)
    signals = Signals(
        window_s=WINDOW_S,
        loudness=loudness_z(wav),
        scene_cuts=cuts,
        motion=motion,
        speech_ratio=speech_ratio(transcript, source.duration_s),
    )
    t_path = atomic_write_json(out / "transcript.json", transcript)
    s_path = atomic_write_json(out / "signals.json", signals)
    # Язык ролика дописывается в source.json (data-model.md › SourceVideo.language).
    atomic_write_json(
        job.job_dir / "source" / "source.json",
        source.model_copy(update={"language": transcript.language}),
    )
    ctx.log.info(
        "analyze.signals",
        STAGE,
        speech_ratio=signals.speech_ratio,
        scene_cuts=len(cuts),
    )
    return [t_path, s_path]
