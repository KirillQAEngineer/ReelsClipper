"""T016: этап prepare на синтетическом ролике (US1 фичи 002, FR-001…FR-009)."""

from __future__ import annotations

import json
import re
from collections.abc import Callable

from reelsclipper.adapters.ffmpeg import FFmpeg
from reelsclipper.config import Settings
from reelsclipper.models import JobReport, JobStatus, PublishAsset, Stage, TextSource
from reelsclipper.stages import read_json
from reelsclipper.stages.prepare import load_assets, load_captions
from tests.conftest import SOURCE_TAGS, SyntheticVideo
from tests.fakes import FakeCaptionLLM
from tests.harness import harness, make_adapters

REEL_RE = re.compile(r"^reel_\d{2}_[0-9a-f]{8}\.mp4$")


def test_prepare_builds_reels_with_subtitles_hook_and_caption(
    settings: Settings, video_factory: Callable[..., SyntheticVideo]
) -> None:
    video = video_factory(duration_s=60.0, fps=24)
    llm = FakeCaptionLLM()
    settings = settings.model_copy(update={"hashtags": ["reels"]})
    with harness(settings, make_adapters(video, llm=llm)) as h:
        job = h.pipeline().run(h.new_job())
        assert job.status == JobStatus.DONE
        assert any(line.startswith("[6/7] Подготовка") and "5 LLM" in line for line in h.lines)

        assets = load_assets(job)
        assert [a.clip_index for a in assets] == [1, 2, 3, 4, 5]
        ff = FFmpeg()
        for a in assets:
            reel = job.job_dir / a.file
            assert REEL_RE.match(reel.name)
            assert a.text_source is TextSource.LLM and a.has_subtitles
            assert a.hook == "Главная ошибка новичков"
            # Темы модели в хэштеги больше не идут: только хэштеги шаблона/фильма/свои.
            assert a.caption.endswith("#reels")
            assert "#спорт" not in a.caption
            assert a.metadata_check.passed
            info = ff.stream_info(reel)
            clip_info = ff.stream_info(job.job_dir / a.clip_file)
            assert (info.width, info.height) == (1080, 1920)
            assert abs(info.duration_s - clip_info.duration_s) < 0.15
            tags = ff.probe(reel)["format"].get("tags", {})
            assert not set(SOURCE_TAGS.values()) & set(tags.values())
            assert "Секретное название исходника".encode() not in reel.read_bytes()
            assert (job.job_dir / a.cover_preview).stat().st_size > 1000
            ass = (job.job_dir / "publish" / f"clip_{a.clip_index:02d}.ass").read_text("utf-8")
            assert ",Hook," in ass and ",Sub," in ass

        report = JobReport.model_validate_json(
            (job.job_dir / "report.json").read_text(encoding="utf-8"),
            context={"settings": h.settings},
        )
        assert all(c.reel_file and c.hook and c.caption for c in report.clips)
        md = (job.job_dir / "report.md").read_text(encoding="utf-8")
        assert "Хук: **Главная ошибка новичков** · текст: LLM" in md


def test_prepare_without_speech_and_without_llm(
    settings: Settings, video_factory: Callable[..., SyntheticVideo]
) -> None:
    video = video_factory(duration_s=40.0, fps=24)
    llm = FakeCaptionLLM(is_available=False)
    with harness(settings, make_adapters(video, phrases=[], llm=llm)) as h:
        job = h.pipeline().run(h.new_job())
        assert job.status == JobStatus.DONE
        for a in load_assets(job):
            assert a.text_source is TextSource.TEMPLATE
            assert not a.has_subtitles
            assert a.hook == "Смотри до конца"
            ass = (job.job_dir / "publish" / f"clip_{a.clip_index:02d}.ass").read_text("utf-8")
            assert ",Sub," not in ass.split("[Events]")[1]


def test_bad_llm_reply_falls_back_to_template(
    settings: Settings, video_factory: Callable[..., SyntheticVideo]
) -> None:
    video = video_factory(duration_s=40.0, fps=24)
    llm = FakeCaptionLLM(caption_reply={"hook": "x", "caption": "смотри https://spam.ru"})
    with harness(settings, make_adapters(video, llm=llm)) as h:
        job = h.pipeline().run(h.new_job())
        assets = load_assets(job)
        assert assets and all(a.text_source is TextSource.TEMPLATE for a in assets)
        assert all("https" not in a.caption for a in assets)


def test_rerun_rebuilds_only_changed(
    settings: Settings, video_factory: Callable[..., SyntheticVideo]
) -> None:
    video = video_factory(duration_s=40.0, fps=24)
    llm = FakeCaptionLLM()
    with harness(settings, make_adapters(video, llm=llm)) as h:
        job = h.pipeline().run(h.new_job())
        before = {a.clip_index: a for a in load_assets(job)}
        mtimes = {i: (job.job_dir / a.file).stat().st_mtime_ns for i, a in before.items()}
        calls = llm.caption_calls

        # Повтор без изменений: ничего не перекодируется, LLM не зовётся.
        h.pipeline().run(job, only=Stage.PREPARE)
        assert llm.caption_calls == calls
        assert {i: (job.job_dir / a.file).stat().st_mtime_ns for i, a in before.items()} == mtimes

        # Владелец правит текст клипа 2 и хук клипа 3.
        path = job.job_dir / "publish" / "captions.json"
        data = read_json(path)
        data["clips"][1] |= {"text": "Моё описание клипа.", "edited": True}
        data["clips"][2] |= {"hook": "Новый хук", "edited": True}
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        h.pipeline().run(job, only=Stage.PREPARE)

        after = {a.clip_index: a for a in load_assets(job)}
        assert after[2].caption.startswith("Моё описание клипа.")
        assert after[2].text_source is TextSource.OWNER
        assert after[2].file == before[2].file  # только текст: видео то же
        assert (job.job_dir / after[2].file).stat().st_mtime_ns == mtimes[2]
        assert after[3].file != before[3].file  # хук вшит в видео: новый Reel
        assert not (job.job_dir / before[3].file).exists()
        assert after[1].file == before[1].file
        assert llm.caption_calls == calls
        caps = load_captions(job)
        assert caps.get(2) is not None and caps.get(2).edited  # type: ignore[union-attr]
        assert PublishAsset.model_validate(after[3].model_dump()).hook == "Новый хук"


def test_done_job_from_feature_001_gets_prepared(
    settings: Settings, video_factory: Callable[..., SyntheticVideo]
) -> None:
    """Задача фичи 001 после миграции: run догоняет prepare и отчёт (data-model.md › Stage)."""
    import shutil

    from reelsclipper.models import StageStatus

    video = video_factory(duration_s=40.0, fps=24)
    with harness(settings, make_adapters(video)) as h:
        job = h.pipeline().run(h.new_job())
        shutil.rmtree(job.job_dir / "publish")
        h.store.set_stage(job.id, Stage.PREPARE, StageStatus.PENDING)
        h.lines.clear()
        job = h.pipeline().run(h.store.get_job(job.id))
        assert job.status == JobStatus.DONE
        assert [ln[:5] for ln in h.lines] == ["[6/7]", "[7/7]"]
        assert len(load_assets(job)) == 5
