"""Свой ролик (фича 005, US5, T052, SC-006): от файла до Reel 9:16 на синтетике."""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from pathlib import Path

import pytest

from reelsclipper import uploads
from reelsclipper.adapters.ffmpeg import FFmpeg
from reelsclipper.config import Settings
from reelsclipper.models import (
    IgAccount,
    IgAccountType,
    Job,
    JobKind,
    JobReport,
    JobStatus,
    PublicationTemplate,
    job_settings,
)
from reelsclipper.stages import read_json
from reelsclipper.stages.prepare import load_assets, load_captions
from tests.conftest import SOURCE_TAGS, SyntheticVideo
from tests.harness import Harness, harness, make_adapters
from tests.publish_helpers import NOW


def _run(h: Harness, video: Path, **options: object) -> Job:
    up = uploads.receive_file(h.settings, h.adapters.ffmpeg, video)
    job = uploads.create_job(h.store, h.settings, up.upload_id, **options)  # type: ignore[arg-type]
    return h.pipeline().run(job)


def _report(job: Job, settings: Settings) -> JobReport:
    return JobReport.model_validate_json(
        (job.job_dir / "report.json").read_text(encoding="utf-8"),
        context={"settings": job_settings(settings, job)},
    )


def _dialogues(job: Job) -> list[str]:
    ass = (job.job_dir / "publish" / "clip_01.ass").read_text(encoding="utf-8")
    return [line for line in ass.splitlines() if line.startswith("Dialogue:")]


def test_landscape_without_checkboxes(
    settings: Settings, video_factory: Callable[..., SyntheticVideo]
) -> None:
    video = video_factory(width=320, height=180, duration_s=8.0)
    with harness(settings, make_adapters(video)) as h:
        job = _run(h, video.path)
        assert job.status == JobStatus.DONE
        assert job.kind == JobKind.UPLOAD
        assert job.url == f"file://{video.path.name}"
        clips = sorted((job.job_dir / "clips").glob("clip_*.mp4"))
        assert len(clips) == 1
        info = FFmpeg().stream_info(clips[0])
        assert (info.width, info.height) == (1080, 1920)
        assert abs(info.duration_s - 8.0) < 0.3
        # Без галочек: ни распознавания, ни субтитров, ни заголовка.
        assert h.adapters.transcriber.calls == 0
        assert load_captions(job).clips[0].hook == ""
        assert _dialogues(job) == []
        (asset,) = load_assets(job)
        assert asset.hook == ""
        report = _report(job, h.settings)
        assert report.n_clips == 1
        assert report.clips[0].metadata_check.passed
        assert uploads.WARN_REFRAME in report.warnings
        assert not any("LLM" in w for w in report.warnings)
        # Файл ушёл из «Загрузок» в папку задачи, исходные теги не перешли в Reel.
        assert not list(uploads.uploads_dir(h.settings).iterdir())
        tags = (FFmpeg().probe(job.job_dir / asset.file).get("format") or {}).get("tags") or {}
        for value in SOURCE_TAGS.values():
            assert value not in tags.values()


def test_portrait_with_subtitles(
    settings: Settings, video_factory: Callable[..., SyntheticVideo]
) -> None:
    video = video_factory(width=180, height=320, duration_s=6.0)
    with harness(settings, make_adapters(video)) as h:
        job = _run(h, video.path, subtitles=True)
        assert job.status == JobStatus.DONE
        assert h.adapters.transcriber.calls == 1
        dialogues = _dialogues(job)
        assert any(",Sub," in line for line in dialogues), "с галочкой «Субтитры» есть субтитры"
        # Заголовок без галочки пустой, хотя речь есть.
        assert load_captions(job).clips[0].hook == ""
        report = _report(job, h.settings)
        assert uploads.WARN_REFRAME not in report.warnings
        assert any("1080" in w for w in report.warnings)  # 180 px по ширине


def test_hook_checkbox_gives_title(
    settings: Settings, video_factory: Callable[..., SyntheticVideo]
) -> None:
    video = video_factory(width=180, height=320, duration_s=6.0)
    with harness(settings, make_adapters(video)) as h:
        job = _run(h, video.path, hook=True)
        assert load_captions(job).clips[0].hook != ""
        # Заголовок есть, субтитров нет: в ASS только событие заголовка.
        styles = {line.split(",")[3] for line in _dialogues(job)}
        assert styles == {"Hook"}


def test_silent_with_subtitles_explains(
    settings: Settings, video_factory: Callable[..., SyntheticVideo]
) -> None:
    video = video_factory(width=180, height=320, duration_s=5.0, silent=True)
    with harness(settings, make_adapters(video, phrases=[])) as h:
        # anullsrc даёт дорожку тишины: нет речи, а не нет звука. Проверяем ветку без звука
        # подменой stream_info, как у ролика без аудиодорожки.
        ff = h.adapters.ffmpeg
        real = ff.stream_info

        def no_audio(path: Path) -> object:
            info = real(path)
            return type(info)(info.width, info.height, info.fps, info.duration_s, False)

        ff.stream_info = no_audio  # type: ignore[method-assign]
        job = _run(h, video.path, subtitles=True)
        assert job.status == JobStatus.DONE
        assert h.adapters.transcriber.calls == 0
        assert _dialogues(job) == []
        assert uploads.WARN_NO_AUDIO in _report(job, h.settings).warnings


def test_caption_by_account_template(
    settings: Settings, video_factory: Callable[..., SyntheticVideo]
) -> None:
    video = video_factory(width=180, height=320, duration_s=5.0)
    with harness(settings, make_adapters(video)) as h:
        acc = h.store.upsert_account(
            IgAccount(
                ig_user_id="222",
                username="second",
                account_type=IgAccountType.BUSINESS,
                token_issued_at=NOW - timedelta(hours=1),
                token_expires_at=NOW + timedelta(days=60),
            )
        )
        h.store.save_template(
            PublicationTemplate(
                name="Второй", account_key=acc.account_key, is_default=True, hashtags=["второй"]
            )
        )
        job = _run(h, video.path, account_id=acc.id)
        assert job.account_key == acc.account_key
        (asset,) = load_assets(job)
        assert "#второй" in asset.caption
        assert load_captions(job).clips[0].account_id == acc.id
        opts = read_json(job.job_dir / uploads.OPTIONS_FILE)
        assert opts["account_id"] == acc.id


def test_account_removed_during_processing(
    settings: Settings, video_factory: Callable[..., SyntheticVideo]
) -> None:
    """Аккаунт удалили до подготовки: Reel и описание основного, не удалённого (Polish 005)."""
    video = video_factory(width=180, height=320, duration_s=5.0)
    with harness(settings, make_adapters(video)) as h:
        acc = h.store.upsert_account(
            IgAccount(
                ig_user_id="222",
                username="second",
                account_type=IgAccountType.BUSINESS,
                token_issued_at=NOW - timedelta(hours=1),
                token_expires_at=NOW + timedelta(days=60),
            )
        )
        h.store.save_template(
            PublicationTemplate(
                name="Второй", account_key=acc.account_key, is_default=True, hashtags=["второй"]
            )
        )
        up = uploads.receive_file(h.settings, h.adapters.ffmpeg, video.path)
        job = uploads.create_job(h.store, h.settings, up.upload_id, account_id=acc.id)
        h.store.delete_account(acc.id)
        job = h.pipeline().run(job)
        assert job.status == JobStatus.DONE
        assert job.account_key == h.store.current_account_key()
        assert job.template_id is None
        (asset,) = load_assets(job)
        assert "#второй" not in asset.caption
        assert load_captions(job).clips[0].account_id is None
        assert read_json(job.job_dir / uploads.OPTIONS_FILE)["account_id"] is None


def test_link_limits_untouched(settings: Settings) -> None:
    """Лимиты нарезки по ссылке не ослаблены: job_settings меняет только свой ролик."""
    with harness(settings, make_adapters(_dummy())) as h:
        link = h.new_job()
        assert job_settings(h.settings, link) is h.settings
        assert not h.settings.single_clip


def _dummy() -> SyntheticVideo:
    return SyntheticVideo(Path("/nonexistent.mp4"), 20.0, 320, 240, 12, True)


@pytest.mark.parametrize("publish", ["queue", "at"])
def test_publish_choice_after_processing(
    settings: Settings, video_factory: Callable[..., SyntheticVideo], publish: str
) -> None:
    from reelsclipper import services

    video = video_factory(width=180, height=320, duration_s=4.0)
    s = settings.model_copy(update={"timezone": "Europe/Moscow", "publish_times": ["18:00"]})
    with harness(s, make_adapters(video)) as h:
        at = NOW + timedelta(days=1, hours=3)
        job = _run(h, video.path, publish=publish, at=at if publish == "at" else None)
        pubs, now = services.publish_upload(h.store, h.settings, job, NOW)
        assert not now and len(pubs) == 1
        if publish == "at":
            assert pubs[0].fixed and pubs[0].slot_at == at
        again, _ = services.publish_upload(h.store, h.settings, job, NOW)
        assert [p.id for p in again] == [pubs[0].id]
        assert len(h.store.job_publications(job.id)) == 1
