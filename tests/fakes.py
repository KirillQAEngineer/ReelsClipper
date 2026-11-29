"""Фейки внешних инструментов: сети, моделей Whisper и Ollama в тестах нет."""

from __future__ import annotations

import hashlib
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from reelsclipper.errors import SourceRejected
from reelsclipper.models import Language, LLMVerdict, Segment, Transcript, Word


@dataclass
class FakeDownloader:
    """Копирует локальный файл вместо загрузки и отдаёт ``info.json`` как yt-dlp."""

    source_file: Path
    info: dict[str, Any] = field(default_factory=dict)
    reject: SourceRejected | None = None
    fail_on_download: Exception | None = None
    probes: int = 0
    downloads: int = 0

    def __post_init__(self) -> None:
        defaults: dict[str, Any] = {
            "id": "fakeVideo42",
            "extractor_key": "Youtube",
            "extractor": "youtube",
            "title": "Секретное название исходника",
            "uploader": "Канал Автора Исходника",
            "channel": "Канал Автора Исходника",
            "webpage_url": "https://www.youtube.com/watch?v=fakeVideo42",
            "duration": 0.0,
            "is_live": False,
            "live_status": "not_live",
        }
        self.info = defaults | self.info

    @property
    def source_key(self) -> str:
        return f"{self.info['extractor']}:{self.info['id']}"

    def probe(self, url: str) -> dict[str, Any]:
        self.probes += 1
        if self.reject is not None:
            raise self.reject
        return dict(self.info, original_url=url)

    def download(self, url: str, dest: Path) -> dict[str, Any]:
        self.downloads += 1
        if self.fail_on_download is not None:
            raise self.fail_on_download
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(self.source_file, dest)
        return dict(self.info, original_url=url)


def phrases_to_transcript(
    phrases: list[tuple[float, float, str]], language: Language | None = Language.RU
) -> Transcript:
    """Фразы ``(start, end, text)`` → Transcript со словами, равномерно по времени фразы."""
    segments = []
    for start, end, text in phrases:
        tokens = text.split()
        step = (end - start) / max(len(tokens), 1)
        words = [
            Word(
                start=start + i * step,
                end=start + (i + 1) * step - min(0.05, step / 4),
                word=tok,
                prob=0.9,
            )
            for i, tok in enumerate(tokens)
        ]
        segments.append(Segment(start=start, end=end, text=text, words=words))
    return Transcript(language=language, segments=segments)


@dataclass
class FakeTranscriber:
    phrases: list[tuple[float, float, str]] = field(default_factory=list)
    language: Language | None = Language.RU
    calls: int = 0

    def transcribe(self, wav: Path, language: Language | None = None) -> Transcript:
        self.calls += 1
        return phrases_to_transcript(self.phrases, language or self.language)


@dataclass
class FakeLLM:
    """Детерминированная «LLM»: оценка из хэша текста; ``available=False`` = Ollama нет."""

    model: str = "fake-llm"
    is_available: bool = True
    calls: int = 0

    def available(self) -> bool:
        return self.is_available

    def score(self, text: str, language: Language | None = None) -> LLMVerdict | None:
        if not self.is_available:
            return None
        self.calls += 1
        digest = hashlib.sha256(text.encode("utf-8")).digest()
        return LLMVerdict(
            score=40 + digest[0] % 60,
            reason="Законченная мысль с сильной концовкой",
            hook="?" in text or "!" in text,
            complete=text.rstrip().endswith((".", "!", "?")),
        )
