"""Сборка конвейера с фейками для интеграционных и контрактных тестов."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from reelsclipper.adapters.ffmpeg import FFmpeg
from reelsclipper.config import Settings
from reelsclipper.models import Job, JobMode
from reelsclipper.pipeline import Pipeline
from reelsclipper.stages import Adapters
from reelsclipper.store import Store
from tests.conftest import SyntheticVideo
from tests.fakes import FakeDownloader, FakeLLM, FakeTranscriber

TEXTS = (
    "Ты знаешь, почему это работает?",
    "Вот главный секрет, который все упускают.",
    "Это было невероятно смешно! [смех]",
    "Три простых шага, и всё готово.",
    "Дальше идёт спокойное объяснение деталей",
    "И в конце случился настоящий поворот!",
)


def speech_phrases(duration_s: float, every: float = 2.0) -> list[tuple[float, float, str]]:
    """Фразы на всю длину ролика: каждые ``every`` секунд фраза длиной 0,8·every."""
    phrases = []
    t, i = 0.3, 0
    while t + every * 0.8 < duration_s - 0.3:
        phrases.append((round(t, 3), round(t + every * 0.8, 3), TEXTS[i % len(TEXTS)]))
        t += every
        i += 1
    return phrases


@dataclass
class Notifications:
    sent: list[str] = field(default_factory=list)

    def __call__(self, title: str, message: str) -> None:
        self.sent.append(message)


@dataclass
class Harness:
    settings: Settings
    store: Store
    adapters: Adapters
    notes: Notifications
    lines: list[str]

    def pipeline(self) -> Pipeline:
        return Pipeline(
            self.store,
            self.settings,
            self.adapters,
            progress=self.lines.append,
            notifier=self.notes,
        )

    def new_job(
        self, url: str = "https://youtu.be/fakeVideo42", mode: JobMode = JobMode.AUTO
    ) -> Job:
        return self.store.create_job(url, self.settings.jobs_dir, mode)


def make_adapters(
    video: SyntheticVideo,
    *,
    phrases: list[tuple[float, float, str]] | None = None,
    llm: FakeLLM | None = None,
    ffmpeg: Any = None,
    **downloader: Any,
) -> Adapters:
    return Adapters(
        downloader=FakeDownloader(video.path, {"duration": video.duration_s}, **downloader),
        ffmpeg=ffmpeg or FFmpeg(),
        transcriber=FakeTranscriber(
            speech_phrases(video.duration_s) if phrases is None else phrases
        ),
        llm=llm if llm is not None else FakeLLM(),
        faces=None,
        exiftool=None,
    )


@contextmanager
def harness(settings: Settings, adapters: Adapters, notify: bool = True) -> Iterator[Harness]:
    settings = settings.model_copy(update={"notify": notify, "llm_model": "fake-llm"})
    with Store(settings.db_path) as store:
        yield Harness(settings, store, adapters, Notifications(), [])


def job_files(job: Job) -> set[str]:
    return {
        p.relative_to(job.job_dir).as_posix() for p in Path(job.job_dir).rglob("*") if p.is_file()
    }
