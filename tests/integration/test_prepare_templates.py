"""Подготовка Reels по шаблону задачи (фича 004, US3/US4, research.md R4, R8)."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import timedelta

from reelsclipper import templates
from reelsclipper.config import Settings
from reelsclipper.core.caption import compose_caption
from reelsclipper.models import PublicationStatus, Stage, utcnow
from reelsclipper.stages import read_json
from reelsclipper.stages.prepare import load_assets, load_captions
from tests.conftest import SyntheticVideo
from tests.fakes import FakeCaptionLLM
from tests.harness import harness, make_adapters

CTA = "Подпишись, чтобы не пропустить"


def _mtimes(job, assets) -> dict[int, int]:  # type: ignore[no-untyped-def]
    return {a.clip_index: (job.job_dir / a.file).stat().st_mtime_ns for a in assets}


def test_standard_equals_002_and_new_jobs_use_default(
    settings: Settings, video_factory: Callable[..., SyntheticVideo]
) -> None:
    video = video_factory(duration_s=40.0, fps=24)
    settings = settings.model_copy(update={"hashtags": ["reels"]})
    with harness(settings, make_adapters(video, llm=FakeCaptionLLM())) as h:
        job = h.pipeline().run(h.new_job())
        snap = read_json(job.job_dir / "publish" / "template.json")
        assert snap["name"] == "Стандартный" and snap["version"] == 1
        caps = load_captions(job)
        for a in load_assets(job):
            entry = caps.get(a.clip_index)
            assert entry is not None
            # SC-005: оформление как у фичи 002; темы модели в хэштеги не идут (2026-12-01).
            assert a.caption == compose_caption(entry.text, [], ["reels"])[0]
            assert a.thumb_offset_ms == 1000 and a.hook == entry.hook

        # Свой шаблон основным: новая задача собирается по нему (US3-1).
        tpl, _ = templates.save(
            h.store,
            settings,
            {
                "name": "Подкаст",
                "caption_formula": "{text}\n\n" + CTA + "\n\n{hashtags}",
                "hashtags": "#подкаст",
                "cover": {"text_color": "#FFE600", "position": "above_subs"},
            },
        )
        templates.set_default(h.store, tpl.id or 0)
        job2 = h.pipeline().run(h.new_job(url="https://youtu.be/other"))
        for a in load_assets(job2):
            assert CTA in a.caption and a.caption.endswith("#подкаст")
            ass = (job2.job_dir / "publish" / f"clip_{a.clip_index:02d}.ass").read_text("utf-8")
            assert "&H0000E6FF" in ass  # жёлтый заголовок
        # Старая задача не поменялась сама (FR-018).
        assert read_json(job.job_dir / "publish" / "template.json")["name"] == "Стандартный"


def test_apply_text_only_template_reencodes_nothing_and_keeps_edits(
    settings: Settings, video_factory: Callable[..., SyntheticVideo]
) -> None:
    video = video_factory(duration_s=40.0, fps=24)
    with harness(settings, make_adapters(video, llm=FakeCaptionLLM())) as h:
        job = h.pipeline().run(h.new_job())
        before = load_assets(job)
        mtimes = _mtimes(job, before)

        path = job.job_dir / "publish" / "captions.json"
        data = read_json(path)
        data["clips"][1] |= {"text": "Моё описание клипа.", "edited": True}
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

        tpl, _ = templates.save(
            h.store, settings, {"name": "CTA", "caption_formula": "{text}\n\n" + CTA}
        )
        job = templates.apply_to_job(h.store, settings, job, tpl.id)
        state = templates.job_state(h.store, settings, job)
        assert state.name == "CTA" and not state.outdated
        h.pipeline().run(job, only=Stage.PREPARE)

        after = {a.clip_index: a for a in load_assets(job)}
        assert _mtimes(job, after.values()) == mtimes  # SC-007: без перекодирования
        assert after[2].caption == "Моё описание клипа.\n\n" + CTA  # SC-004: правка цела
        assert all(CTA in a.caption for a in after.values())

        # Шаблон изменили: задача видит, что снимок устарел, но не меняется сама.
        templates.save(h.store, settings, {"caption_formula": "{text}"}, tpl.id)
        state = templates.job_state(h.store, settings, h.store.get_job(job.id))
        assert state.outdated and state.version == 1 and state.current_version == 2


def test_style_change_rebuilds_and_published_clip_is_untouched(
    settings: Settings, video_factory: Callable[..., SyntheticVideo]
) -> None:
    video = video_factory(duration_s=40.0, fps=24)
    with harness(settings, make_adapters(video, llm=FakeCaptionLLM())) as h:
        job = h.pipeline().run(h.new_job())
        before = {a.clip_index: a for a in load_assets(job)}
        h.store.add_publications(job.id, [(1, utcnow() + timedelta(days=1))])
        pub = h.store.job_publications(job.id)[0]
        h.store.update_publication(
            pub.id, status=PublicationStatus.PUBLISHED, media_id="1", published_at=utcnow()
        )

        tpl, _ = templates.save(
            h.store,
            settings,
            {"name": "Низ", "cover": {"position": "above_subs", "duration_s": 3, "cover_at": 0.5}},
        )
        job = templates.apply_to_job(h.store, settings, job, tpl.id)
        h.pipeline().run(job, only=Stage.PREPARE)
        after = {a.clip_index: a for a in load_assets(job)}
        assert after[1] == before[1]  # FR-019: выложенный клип не тронут
        for i in (2, 3):
            assert after[i].file != before[i].file  # стиль вшит в видео: новый Reel
            assert after[i].thumb_offset_ms == 1500


def test_empty_hook_formula_gives_reels_without_title(
    settings: Settings, video_factory: Callable[..., SyntheticVideo]
) -> None:
    video = video_factory(duration_s=40.0, fps=24)
    with harness(settings, make_adapters(video, llm=FakeCaptionLLM())) as h:
        tpl, _ = templates.save(h.store, settings, {"name": "Без заголовка", "hook_formula": ""})
        job = h.store.create_job("https://youtu.be/x", settings.jobs_dir, template_id=tpl.id)
        job = h.pipeline().run(job)
        for a in load_assets(job):
            assert a.hook == ""
            ass = (job.job_dir / "publish" / f"clip_{a.clip_index:02d}.ass").read_text("utf-8")
            assert ",Hook,," not in ass


def test_cover_variants_and_still_frame(
    settings: Settings, video_factory: Callable[..., SyntheticVideo]
) -> None:
    """US7: варианты обложки, выбор пересобирает только этот Reel, поздний кадр стоп-кадром."""
    from reelsclipper import services
    from reelsclipper.stages.prepare import load_cover_index

    video = video_factory(duration_s=40.0, fps=24)
    with harness(settings, make_adapters(video, llm=FakeCaptionLLM())) as h:
        job = h.pipeline().run(h.new_job())
        before = load_assets(job)
        mtimes = _mtimes(job, before)
        idx = load_cover_index(job)
        first = before[0].clip_index
        opts = idx[str(first)]["options"]
        assert opts[0]["source"] == "template" and 2 <= len(opts) <= 4
        assert all((job.job_dir / o["preview"]).exists() for o in opts)

        late = max(opts, key=lambda o: o["at_s"])
        assert late["at_s"] > 2.0
        entry = services.set_cover(h.store, job, first, option=late["k"])
        assert entry.cover_at_s == late["at_s"]
        h.pipeline().run(job, only=Stage.PREPARE)
        after = {a.clip_index: a for a in load_assets(job)}
        new = after[first]
        assert new.has_still and new.thumb_offset_ms == 250
        assert new.duration_s > before[0].duration_s + 0.3
        changed = {i for i, t in _mtimes(job, list(after.values())).items() if t != mtimes[i]}
        assert changed == {first}

        # Свой момент внутри окна заголовка: без стоп-кадра, обложка этим кадром.
        services.set_cover(h.store, job, first, at_s=1.5)
        h.pipeline().run(job, only=Stage.PREPARE)
        new = {a.clip_index: a for a in load_assets(job)}[first]
        assert not new.has_still and new.thumb_offset_ms == 1500
        # Вариант 0 возвращает момент шаблона.
        assert services.set_cover(h.store, job, first, option=0).cover_at_s is None


def test_film_poster_cover_is_prepended(
    settings: Settings, video_factory: Callable[..., SyntheticVideo], tmp_path
) -> None:  # type: ignore[no-untyped-def]
    """US8: у задачи «Фильм» с выбранным постером обложка это постер с названием."""
    import cv2
    import numpy as np

    from reelsclipper import films

    video = video_factory(duration_s=40.0, fps=24)
    with harness(settings, make_adapters(video, llm=FakeCaptionLLM())) as h:
        job = h.store.create_job("https://youtu.be/film", settings.jobs_dir, content_type="film")
        job = h.pipeline().run(job)
        before = {a.clip_index: a for a in load_assets(job)}
        assert not any(a.has_still for a in before.values())  # фильм не подтверждён

        films.confirm_manual(job, "Брат", 1997, ["криминал", "драма"])
        poster = tmp_path / "poster.png"
        cv2.imwrite(str(poster), np.full((1170, 780, 3), (40, 90, 160), np.uint8))
        films.choose(job, films.add_own(job, poster).k)
        h.pipeline().run(job, only=Stage.PREPARE)
        for a in load_assets(job):
            assert a.has_still and a.thumb_offset_ms == 250
            assert a.duration_s > before[a.clip_index].duration_s + 0.3
            # Хэштеги фильма вместо тем модели (решение владельца 2026-12-01).
            assert "#брат #криминал #драма" in a.caption
            assert "#спорт" not in a.caption
        # Повторная подготовка без изменений ничего не перекодирует.
        mtimes = _mtimes(job, load_assets(job))
        h.pipeline().run(job, only=Stage.PREPARE)
        assert _mtimes(job, load_assets(job)) == mtimes
