"""Демо-данные для ``reelsclipper gui --browser --demo`` (smoke-тесты интерфейса, T014).

Во временной папке настоящий конвейер прогоняется на синтетическом ролике ffmpeg с
фейковыми загрузкой, распознаванием и LLM: сети и моделей не нужно. Получаются задачи во
всех основных состояниях: готовая и подготовленная с очередью, ждущая выбора, упавшая.
Действия, которые запускают воркеры, в демо ничего не делают.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import shutil
import struct
import subprocess
import sys
import tempfile
import zlib
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

from reelsclipper.config import Settings
from reelsclipper.gui.server import GuiContext
from reelsclipper.models import (
    IgAccount,
    IgAccountType,
    JobMode,
    JobStatus,
    Language,
    LLMVerdict,
    PublicationStatus,
    Segment,
    Stage,
    Transcript,
    Word,
    utcnow,
)
from reelsclipper.stages import Adapters, AwaitingSelection

if TYPE_CHECKING:
    from reelsclipper.store import Store

PHRASES = (
    "Ты знаешь, почему это работает?",
    "Вот главный секрет, который все упускают.",
    "Это было невероятно смешно!",
    "Три простых шага, и всё готово.",
    "Дальше идёт спокойное объяснение деталей.",
    "И в конце случился настоящий поворот!",
)


@dataclass
class _Downloader:
    source: Path
    duration: float
    title: str

    def probe(self, url: str) -> dict[str, Any]:
        vid = hashlib.sha1(url.encode()).hexdigest()[:11]
        return {
            "id": vid,
            "extractor": "youtube",
            "extractor_key": "Youtube",
            "title": self.title,
            "duration": self.duration,
            "is_live": False,
            "live_status": "not_live",
            "webpage_url": url,
            "original_url": url,
        }

    def download(self, url: str, dest: Path) -> dict[str, Any]:
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(self.source, dest)
        return self.probe(url)


@dataclass
class _Transcriber:
    duration: float

    def transcribe(self, wav: Path, language: Language | None = None) -> Transcript:
        segments, t, i = [], 0.3, 0
        while t + 1.6 < self.duration - 0.3:
            text = PHRASES[i % len(PHRASES)]
            tokens = text.split()
            step = 1.6 / len(tokens)
            words = [
                Word(start=t + k * step, end=t + (k + 1) * step - 0.05, word=w, prob=0.9)
                for k, w in enumerate(tokens)
            ]
            segments.append(Segment(start=t, end=t + 1.6, text=text, words=words))
            t += 2.0
            i += 1
        return Transcript(language=Language.RU, segments=segments)


@dataclass
class _LLM:
    model: str = "demo"
    n: int = field(default=0)

    def available(self) -> bool:
        return True

    def score(self, text: str, language: Language | None = None) -> LLMVerdict | None:
        d = hashlib.sha256(text.encode()).digest()
        return LLMVerdict(
            score=45 + d[0] % 50,
            reason="Законченная мысль с сильной концовкой",
            hook="?" in text or "!" in text,
            complete=True,
        )

    def caption(self, text: str, language: Language | None = None) -> dict[str, Any] | None:
        self.n += 1
        hooks = [
            "Главная ошибка новичков",
            "Секрет, о котором молчат",
            "Три шага к результату",
            "Неожиданный поворот",
            "Смешнее не бывает",
            "Почему это работает",
        ]
        return {
            "hook": hooks[self.n % len(hooks)],
            "caption": "Короткая мысль из ролика, которую стоит досмотреть до конца.",
            "hashtags": ["советы", "мотивация", "reels"],
        }


@dataclass
class _Instagram:
    def publishing_limit(self) -> tuple[int, int]:
        return 1, 50

    def me(self) -> dict[str, Any]:
        return {"user_id": "1", "username": "demo.reels", "account_type": "MEDIA_CREATOR"}

    def media_stats(self, media_id: str) -> dict[str, int | None]:
        """Окно аккаунта (#114): правдоподобные цифры без сети."""
        seed = sum(map(ord, media_id))
        return {"likes": 800 + seed * 37 % 4000, "comments": 12 + seed % 90, "views": None}


def _analytics_demo(store: Store, now: datetime) -> None:
    """«Аналитика» (#115): два канала с сохранёнными роликами, без сети."""
    account = store.get_account()
    if account is None or account.id is None:
        return
    for name, base, spike in (("cinema.daily", 220, 1900), ("kino.moments", 90, 640)):
        cid = store.add_channel(account.id, name)
        media = [
            {
                "id": f"{name}-{i}",
                "permalink": f"https://www.instagram.com/reel/{name}{i}/",
                "thumb": "",
                "caption": f"Сцена {i + 1}: момент, после которого фильм уже не забыть",
                "timestamp": (now - timedelta(days=i + 1)).strftime("%Y-%m-%dT%H:%M:%S+0000"),
                "video": True,
                "likes": spike if i in (2, 9) else base + i * 7,
                "comments": 20 + i * 3,
                "views": None if i % 2 else (base + i) * 40,
            }
            for i in range(25)
        ]
        store.save_channel(cid, "ok", None, media, now)
    cid = store.add_channel(account.id, "private.account")
    store.save_channel(cid, "unavailable", "Unable to find the requested user", [], now)


def _video(path: Path, duration: float) -> None:
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        raise RuntimeError("Для демо нужен ffmpeg")
    subprocess.run(
        [
            ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"testsrc2=size=640x360:rate=24:duration={duration}",
            "-f",
            "lavfi",
            "-t",
            str(duration),
            "-i",
            "sine=frequency=330:sample_rate=48000",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-shortest",
            str(path),
        ],
        check=True,
    )


def build(root: Path) -> Settings:
    """Создаёт демо-задачи в ``root`` и возвращает настройки для них."""
    from reelsclipper.pipeline import Pipeline, PipelineError
    from reelsclipper.publisher import queue_job
    from reelsclipper.store import Store

    settings = Settings(
        _env_file=None,
        jobs_dir=root / "jobs",
        data_dir=root / "data",
        notify=False,
        llm_model="demo",
        min_source_s=20.0,
        max_source_s=600.0,
        clip_min_s=4.0,
        clip_max_s=7.0,
        reel_preset="ultrafast",
        hashtags=["demo"],
        timezone="Europe/Moscow",
        # Фича 005, US4: слоты каждый день, по будням и по числам месяца.
        schedule=json.dumps(
            [
                {"time": "10:00"},
                {"time": "19:00", "kind": "weekdays", "days": [1, 2, 3, 4, 5]},
                {"time": "12:00", "kind": "monthdays", "days": [1, 15]},
            ]
        ),
    )
    duration = 60.0
    src = root / "source.mp4"
    _video(src, duration)

    def adapters(title: str) -> Adapters:
        from reelsclipper.adapters.ffmpeg import FFmpeg

        return Adapters(
            downloader=_Downloader(src, duration, title),
            ffmpeg=FFmpeg(),
            transcriber=_Transcriber(duration),
            llm=_LLM(),
            faces=None,
            exiftool=None,
        )

    def log(msg: str) -> None:
        sys.stdout.write(f"  демо: {msg}\n")
        sys.stdout.flush()

    now = utcnow()
    with Store(settings.db_path) as store:
        store.upsert_account(
            IgAccount(
                ig_user_id="1",
                username="demo.reels",
                account_type=IgAccountType.MEDIA_CREATOR,
                token_issued_at=now,
                token_expires_at=now + timedelta(days=55),
            )
        )

        log("готовая задача с очередью")
        job = store.create_job("https://youtu.be/demoReady01", settings.jobs_dir, JobMode.AUTO)
        job = Pipeline(store, settings, adapters("Как начать бегать и не бросить")).run(job)
        # Фича 004, US6: два Reels не в очереди, один из них снят с публикации.
        from reelsclipper import services

        pubs = queue_job(store, settings, job, now, clips=[1, 2, 3])
        with contextlib.suppress(services.ServiceError):
            services.update_caption(store, job, 5, publish=False)
        if pubs:
            store.update_publication(
                pubs[0].id,
                status=PublicationStatus.PUBLISHED,
                published_at=now - timedelta(hours=3),
                media_id="1",
                permalink="https://www.instagram.com/reel/demo/",
            )
            # Окно аккаунта (#114): ключа в демо нет, статистика уже сохранена.
            store.save_media_stats({"1": {"likes": 1840, "comments": 63, "views": 21500}}, now)
            _analytics_demo(store, now)
        if len(pubs) > 1:
            store.update_publication(
                pubs[1].id,
                status=PublicationStatus.FAILED,
                attempts=3,
                error="Instagram не ответил вовремя, попробуй позже",
            )

        if len(pubs) > 2:
            from reelsclipper.publisher import write_progress

            store.update_publication(
                pubs[2].id,
                status=PublicationStatus.UPLOADING,
                attempts=1,
                error="Instagram ответил HTTP 503",
                next_attempt_at=now + timedelta(minutes=1),
            )
            write_progress(settings.data_dir, pubs[2].id, "uploading", 7 * 2**20, 12 * 2**20)

        _features_005(store, settings, job, adapters("Как начать бегать и не бросить"), now, log)

        log("задача ждёт выбора моментов")
        job2 = store.create_job("https://youtu.be/demoPick002", settings.jobs_dir, JobMode.PICK)
        with contextlib.suppress(AwaitingSelection):
            Pipeline(store, settings, adapters("Интервью с тренером: ошибки новичков")).run(job2)

        log("упавшая задача")
        job3 = store.create_job("https://youtu.be/demoFail003", settings.jobs_dir, JobMode.AUTO)
        with contextlib.suppress(PipelineError):
            Pipeline(store, settings, adapters("Подкаст про питание, выпуск 12")).run(
                job3, until=Stage.ANALYZE
            )
        store.set_stage(job3.id, Stage.SELECT, store.get_stage(job3.id, Stage.SELECT).status)
        store.update_job(
            job3.id,
            status=JobStatus.FAILED,
            current_stage=Stage.SELECT,
            error="Ошибка этапа выбор моментов: Ollama не ответила за 60 с",
        )

    log("запуск, отклонённый до создания задачи")
    from reelsclipper import worker

    short = worker.write(
        settings.data_dir,
        worker.WorkerRun(
            id=worker.new_id(),
            op="run",
            args={"url": "https://youtu.be/demoShort004"},
            status="failed",
            exit_code=4,
            message="Ролик слишком короткий: 2:34. Нужно от 5 минут.",
            finished_at=now,
        ),
    )
    worker.log_path(settings.data_dir, short.id).write_text(
        "$ reelsclipper run https://youtu.be/demoShort004\n"
        "Ролик слишком короткий: 2:34. Нужно от 5 минут.\n",
        "utf-8",
    )
    return settings


def _png(w: int, h: int, rgb: tuple[int, int, int]) -> bytes:
    """PNG с прозрачностью без Pillow: левая половина цветная, правая полупрозрачная."""
    row = bytearray([0])
    for x in range(w):
        row += bytes([*rgb, 255 if x < w // 2 else 128])
    rows = bytes(row) * h

    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    ihdr = struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(rows))
        + chunk(b"IEND", b"")
    )


def _features_005(
    store: Store,
    settings: Settings,
    job: Any,
    adapters: Adapters,
    now: Any,
    log: Any,
) -> None:
    """Фича 005 (T061): второй аккаунт, библиотека баннеров, правленный Reel, свой ролик."""
    from reelsclipper import banners, edits, uploads
    from reelsclipper.pipeline import Pipeline
    from reelsclipper.publisher import queue_job
    from reelsclipper.templates import ensure_templates

    log("второй аккаунт и баннеры")
    second = store.upsert_account(
        IgAccount(
            ig_user_id="2",
            username="demo.second",
            account_type=IgAccountType.BUSINESS,
            token_issued_at=now,
            token_expires_at=now + timedelta(days=40),
        )
    )
    ensure_templates(store, settings, second.account_key)
    promo = banners.add_text(
        store,
        "Скидка",
        "−20% ПО КОДУ RUN",
        {"text_color": "#FFFFFF", "backdrop_color": "#E4405F", "backdrop_opacity": 90},
    )
    logo = banners.add_image(store, settings, "Логотип", _png(240, 120, (255, 106, 0)))
    # Reel 4: баннеры (картинка 1–3 с в углу и плашка на весь Reel), уходит во второй аккаунт.
    edits.set_banners(
        store,
        settings,
        adapters,
        job,
        4,
        [
            banners.placement(logo, x=0.8, y=0.12, width=0.3, start_s=1.0, end_s=3.0),
            banners.placement(promo, x=0.5, y=0.72, width=0.7),
        ],
    )
    queue_job(store, settings, job, now, clips=[4], account_id=second.id)
    # Reel 5: обрезан на 1 с с начала (пометка «изменено»).
    with contextlib.suppress(edits.EditError):
        cur = edits.current_segment(job, settings, 5)
        bounds = edits.plan(job, settings, 5, cur.start_s + 1.0, cur.end_s, snap=False)
        edits.apply(store, settings, adapters, job, 5, bounds, snap=False)

    log("свой ролик")
    src = settings.jobs_dir.parent / "source.mp4"
    up = uploads.receive_file(settings, adapters.ffmpeg, src)
    own = uploads.create_job(store, settings, up.upload_id, subtitles=True, account_id=second.id)
    Pipeline(store, settings, adapters).run(own)


def demo_context(token: str) -> GuiContext:
    root = Path(tempfile.mkdtemp(prefix="reelsclipper-demo-"))
    settings = build(root)
    return GuiContext(
        token=token,
        settings_loader=lambda: settings,
        spawner=lambda argv: 0,
        client_factory=lambda *a, **kw: _Instagram(),
        adapters_factory=lambda s: Adapters(
            downloader=None,
            ffmpeg=__import__("reelsclipper.adapters.ffmpeg", fromlist=["FFmpeg"]).FFmpeg(),
            transcriber=None,
            llm=_LLM(),
            faces=None,
            exiftool=None,
        ),
        opener=lambda path: None,
        stop_worker=lambda data_dir, run: True,
        workdir=root,
    )
