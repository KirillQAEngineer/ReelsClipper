"""T035: обрезка одного Reel на синтетическом видео (фича 005, US2, R2).

Пороги тестов маленькие (клипы 3–6 с), поэтому сдвиги в секундах, а не +5/+3 из спеки.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import timedelta

import pytest

from reelsclipper import edits
from reelsclipper.adapters.ffmpeg import FFmpeg
from reelsclipper.config import Settings
from reelsclipper.models import JobReport, JobStatus, PublicationStatus, utcnow
from reelsclipper.pipeline import accept_selection
from reelsclipper.stages.metadata import load_meta
from reelsclipper.stages.prepare import (
    captions_path,
    load_asset,
    load_assets,
    load_captions,
)
from reelsclipper.stages.render import edit_path, load_edit
from tests.conftest import SyntheticVideo
from tests.harness import Harness, harness, make_adapters


def _events(job_dir: object, name: str) -> list[dict[str, object]]:
    path = job_dir / "job.log"  # type: ignore[operator]
    return [json.loads(x) for x in path.read_text("utf-8").splitlines() if f'"{name}"' in x]


@pytest.fixture
def done(
    settings: Settings, video_factory: Callable[..., SyntheticVideo]
) -> tuple[Harness, object]:
    video = video_factory(duration_s=60.0, fps=24)
    with harness(settings, make_adapters(video)) as h:
        job = h.pipeline().run(h.new_job())
        assert job.status == JobStatus.DONE
        yield h, job


def test_trim_rebuilds_only_one_reel(done: tuple[Harness, object]) -> None:
    h, job = done
    ff = FFmpeg()
    before = {a.clip_index: a for a in load_assets(job)}  # type: ignore[arg-type]
    mtimes = {
        i: (job.job_dir / a.file).stat().st_mtime_ns  # type: ignore[attr-defined]
        for i, a in before.items()
    }
    # Владелец правил текст и снял отметку «Публиковать» у Reel 2 до обрезки.
    caps = load_captions(job)  # type: ignore[arg-type]
    clips = [
        c.model_copy(
            update={"text": "Мой текст", "edited": True, "publish": False, "cover_at_s": 2.0}
        )
        if c.index == 2
        else c
        for c in caps.clips
    ]
    captions_path(job).write_text(  # type: ignore[arg-type]
        json.dumps({"clips": [c.model_dump(mode="json") for c in clips]}, ensure_ascii=False),
        "utf-8",
    )
    old_meta = load_meta(job, 2)  # type: ignore[arg-type]
    cur = edits.current_segment(job, h.settings, 2)  # type: ignore[arg-type]

    bounds = edits.plan(
        job,
        h.settings,
        2,
        cur.start_s + 1.0,
        cur.end_s + 2.0,
        snap=False,  # type: ignore[arg-type]
    )
    seg = edits.apply(h.store, h.settings, h.adapters, job, 2, bounds, snap=False)  # type: ignore[arg-type]
    assert abs(seg.duration_s - (cur.duration_s + 1.0)) < 1e-6

    after = {a.clip_index: a for a in load_assets(job)}  # type: ignore[arg-type]
    reel = job.job_dir / after[2].file  # type: ignore[attr-defined]
    assert abs(ff.stream_info(reel).duration_s - seg.duration_s) < 0.2
    assert after[2].file != before[2].file and not (job.job_dir / before[2].file).exists()  # type: ignore[attr-defined]
    # Остальные Reels не перекодированы.
    for i, a in after.items():
        if i != 2:
            assert a.file == before[i].file
            assert (job.job_dir / a.file).stat().st_mtime_ns == mtimes[i]  # type: ignore[attr-defined]
    # Текст и «Публиковать» сохранились, момент обложки сдвинут на тот же кадр исходника.
    entry = load_captions(job).get(2)  # type: ignore[arg-type]
    assert entry is not None and entry.text == "Мой текст" and entry.publish is False
    assert entry.cover_at_s == 1.0
    # Метаданные новые: другой файл клипа и другой uid.
    new_meta = load_meta(job, 2)  # type: ignore[arg-type]
    assert new_meta["file"] != old_meta["file"]
    assert new_meta["new_metadata"]["uid"] != old_meta["new_metadata"]["uid"]
    assert after[2].metadata_check.passed
    assert not (job.job_dir / old_meta["file"]).exists()  # type: ignore[attr-defined]
    # Субтитры по словам нового отрезка: ASS пересобран.
    ass = (job.job_dir / "publish" / "clip_02.ass").read_text("utf-8")  # type: ignore[attr-defined]
    assert ",Sub," in ass
    # Отчёт с пометкой правки и событие в журнале.
    report = JobReport.model_validate_json(
        (job.job_dir / "report.json").read_text("utf-8"),  # type: ignore[attr-defined]
        context={"settings": h.settings},
    )
    c2 = report.clips[1]
    assert c2.edited and abs(c2.start_s - bounds.start_s) < 1e-6
    assert not report.clips[0].edited
    ev = _events(job.job_dir, "edit.trim")  # type: ignore[attr-defined]
    assert ev and ev[-1]["index"] == 2 and ev[-1]["reset"] is False

    # Сброс возвращает отрезок системы.
    back = edits.apply(h.store, h.settings, h.adapters, job, 2, None)  # type: ignore[arg-type]
    assert (back.start_s, back.end_s) == (cur.start_s, cur.end_s)
    assert load_edit(job, 2) is None  # type: ignore[arg-type]
    reel = job.job_dir / load_asset(job, 2).file  # type: ignore[union-attr, attr-defined]
    assert abs(ff.stream_info(reel).duration_s - cur.duration_s) < 0.2


def test_published_or_publishing_reel_is_locked(done: tuple[Harness, object]) -> None:
    h, job = done
    now = utcnow()
    (pub,) = h.store.add_publications(job.id, [(1, now + timedelta(days=1))])  # type: ignore[attr-defined]
    h.store.update_publication(pub.id, status=PublicationStatus.UPLOADING)
    with pytest.raises(edits.EditLocked) as busy:
        edits.ensure_unlocked(h.store, job, 1)  # type: ignore[arg-type]
    assert busy.value.code == 5
    h.store.update_publication(
        pub.id, status=PublicationStatus.PUBLISHED, media_id="m1", published_at=now
    )
    cur = edits.current_segment(job, h.settings, 1)  # type: ignore[arg-type]
    bounds = edits.plan(job, h.settings, 1, cur.start_s, cur.end_s + 1, snap=False)  # type: ignore[arg-type]
    with pytest.raises(edits.EditLocked) as locked:
        edits.apply(h.store, h.settings, h.adapters, job, 1, bounds)  # type: ignore[arg-type]
    assert locked.value.code == 4 and "опубликован" in locked.value.message
    assert not edit_path(job, 1).exists()  # type: ignore[arg-type]


def test_queued_reel_keeps_its_slot(done: tuple[Harness, object]) -> None:
    h, job = done
    slot = utcnow().replace(microsecond=0) + timedelta(days=2)
    (pub,) = h.store.add_publications(job.id, [(3, slot)])  # type: ignore[attr-defined]
    cur = edits.current_segment(job, h.settings, 3)  # type: ignore[arg-type]
    bounds = edits.plan(job, h.settings, 3, cur.start_s - 1, cur.end_s, snap=False)  # type: ignore[arg-type]
    edits.apply(h.store, h.settings, h.adapters, job, 3, bounds)  # type: ignore[arg-type]
    again = h.store.get_publication(pub.id)
    assert again.status == PublicationStatus.QUEUED and again.slot_at == slot


def test_failed_render_restores_previous_edit(
    done: tuple[Harness, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    h, job = done
    from reelsclipper.stages import render

    before = load_asset(job, 1)  # type: ignore[arg-type]
    cur = edits.current_segment(job, h.settings, 1)  # type: ignore[arg-type]
    bounds = edits.plan(job, h.settings, 1, cur.start_s, cur.end_s + 1, snap=False)  # type: ignore[arg-type]

    def boom(*_a: object, **_k: object) -> None:
        raise RuntimeError("кодек упал")

    monkeypatch.setattr(render, "render_clip", boom)
    with pytest.raises(RuntimeError):
        edits.apply(h.store, h.settings, h.adapters, job, 1, bounds)  # type: ignore[arg-type]
    assert load_edit(job, 1) is None  # type: ignore[arg-type]
    assert load_asset(job, 1) == before  # type: ignore[arg-type]
    assert _events(job.job_dir, "edit.trim.failed")  # type: ignore[attr-defined]


def test_length_limits_and_source_edges(done: tuple[Harness, object]) -> None:
    h, job = done
    with pytest.raises(edits.EditError) as err:
        edits.plan(job, h.settings, 1, 10.0, 11.0, snap=False)  # type: ignore[arg-type]
    assert err.value.code == 4 and err.value.status == 422
    b = edits.plan(job, h.settings, 1, -5.0, 4.0, snap=False)  # type: ignore[arg-type]
    assert b.start_s == 0.0 and any("начало ролика" in w for w in b.warnings)
    with pytest.raises(edits.EditError) as missing:
        edits.plan(job, h.settings, 9, 1.0, 5.0)  # type: ignore[arg-type]
    assert missing.value.status == 404


def test_repick_drops_edits(done: tuple[Harness, object]) -> None:
    h, job = done
    cur = edits.current_segment(job, h.settings, 1)  # type: ignore[arg-type]
    bounds = edits.plan(job, h.settings, 1, cur.start_s, cur.end_s + 1, snap=False)  # type: ignore[arg-type]
    edits.apply(h.store, h.settings, h.adapters, job, 1, bounds)  # type: ignore[arg-type]
    assert edit_path(job, 1).exists()  # type: ignore[arg-type]
    accept_selection(h.store, h.settings, job, None)  # type: ignore[arg-type]
    assert not edit_path(job, 1).exists()  # type: ignore[arg-type]


def test_failed_metadata_restores_render_and_clip_record(
    done: tuple[Harness, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    h, job = done
    from reelsclipper.stages import metadata
    from reelsclipper.stages.render import load_render_meta, render_paths

    meta_before = load_meta(job, 1)  # type: ignore[arg-type]
    render_before = load_render_meta(job, 1)  # type: ignore[arg-type]
    mp4 = render_paths(job, 1)[0]  # type: ignore[arg-type]
    size_before = mp4.stat().st_size
    cur = edits.current_segment(job, h.settings, 1)  # type: ignore[arg-type]
    bounds = edits.plan(job, h.settings, 1, cur.start_s, cur.end_s + 1, snap=False)  # type: ignore[arg-type]

    def rejected(*_a: object, **_k: object) -> None:
        raise metadata.StageFailed("В клипе 1 остались исходные метаданные")

    monkeypatch.setattr(metadata, "metadata_one", rejected)
    with pytest.raises(metadata.StageFailed):
        edits.apply(h.store, h.settings, h.adapters, job, 1, bounds)  # type: ignore[arg-type]
    assert load_edit(job, 1) is None  # type: ignore[arg-type]
    assert load_meta(job, 1) == meta_before  # type: ignore[arg-type]
    assert load_render_meta(job, 1) == render_before  # type: ignore[arg-type]
    assert mp4.stat().st_size == size_before
    assert not list(mp4.parent.glob("*.bak"))
    assert h.store.stage_is_done(job, metadata.Stage.METADATA)  # type: ignore[arg-type]
