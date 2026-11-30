"""Транскрипция faster-whisper со словами и таймкодами (research.md R2, FR-011)."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from reelsclipper.models import Language, Segment, Transcript, Word

ALLOWED = ("ru", "en")


def _device(requested: str) -> tuple[str, str]:
    if requested == "cpu":
        return "cpu", "int8"
    if requested == "cuda":
        return "cuda", "float16"
    try:
        import ctranslate2

        if ctranslate2.get_cuda_device_count() > 0:
            return "cuda", "float16"
    except Exception:
        pass
    return "cpu", "int8"


class WhisperTranscriber:
    def __init__(self, model: str, device: str, download_root: Path) -> None:
        self.model_name = model
        self.device, self.compute_type = _device(device)
        self.download_root = download_root
        self._model: Any = None
        # Прогресс распознавания (секунды речи, всего секунд): окно приложения (фича 003).
        self.on_progress: Callable[[float, float], None] | None = None

    def _load(self) -> Any:
        if self._model is None:
            from faster_whisper import WhisperModel

            self.download_root.mkdir(parents=True, exist_ok=True)
            self._model = WhisperModel(
                self.model_name,
                device=self.device,
                compute_type=self.compute_type,
                download_root=str(self.download_root),
            )
        return self._model

    def detect_language(self, wav: Path) -> Language | None:
        model = self._load()
        _, info = model.transcribe(str(wav), word_timestamps=False, vad_filter=True)
        if info.language in ALLOWED:
            return Language(info.language)
        probs = dict(getattr(info, "all_language_probs", None) or [])
        if not probs:
            return None
        best = max(ALLOWED, key=lambda lang: probs.get(lang, 0.0))
        return Language(best) if probs.get(best, 0.0) > 0 else None

    def transcribe(self, wav: Path, language: Language | None = None) -> Transcript:
        """Язык ограничен ru/en: если Whisper определил другой, берётся вероятнейший из двух."""
        model = self._load()
        lang = language.value if language else None
        segments_iter, info = model.transcribe(
            str(wav), language=lang, word_timestamps=True, vad_filter=True
        )
        if lang is None and info.language not in ALLOWED:
            detected = self.detect_language(wav)
            if detected is not None:
                segments_iter, info = model.transcribe(
                    str(wav), language=detected.value, word_timestamps=True, vad_filter=True
                )
        segments = []
        total = float(getattr(info, "duration", 0.0) or 0.0)
        for seg in segments_iter:
            if self.on_progress is not None and total > 0:
                self.on_progress(min(float(seg.end), total), total)
            words = [
                Word(
                    start=max(0.0, w.start),
                    end=max(w.start, w.end),
                    word=w.word.strip(),
                    prob=min(1.0, max(0.0, w.probability)),
                )
                for w in (seg.words or [])
                if w.word.strip()
            ]
            segments.append(
                Segment(
                    start=seg.start, end=max(seg.start, seg.end), text=seg.text.strip(), words=words
                )
            )
        final = info.language if info.language in ALLOWED else None
        return Transcript(language=Language(final) if final else None, segments=segments)
