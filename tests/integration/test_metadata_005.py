"""T064, SC-003: ни один новый файл фичи 005 не несёт метаданных исходника.

Проверяются обрезанный Reel, Reel с баннером, скачанные Reel и клип и свой ролик:
теги ffprobe (контейнер и дорожки) и сырые байты файла.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

from reelsclipper import banners, edits, exports, uploads
from reelsclipper.adapters.ffmpeg import FFmpeg
from reelsclipper.config import Settings
from reelsclipper.models import JobStatus
from reelsclipper.stages.prepare import load_asset
from tests.conftest import SOURCE_TAGS, SyntheticVideo
from tests.harness import harness, make_adapters
from tests.integration.test_banners_render import png_rgba

# creation_time исходника ищется по дате: формат записи у ffmpeg бывает разный.
NEEDLES = [v for k, v in SOURCE_TAGS.items() if k != "creation_time"] + [
    SOURCE_TAGS["creation_time"][:10]
]


def _leaks(path: Path) -> list[str]:
    probe = FFmpeg().probe(path)
    tags = [probe.get("format", {}).get("tags") or {}]
    tags += [s.get("tags") or {} for s in probe.get("streams", [])]
    text = json.dumps(tags, ensure_ascii=False)
    data = path.read_bytes()
    return [
        n
        for n in NEEDLES
        if n in text or n.encode("utf-8") in data or n.encode("utf-16-be") in data
    ]


def test_no_source_metadata_in_005_files(
    settings: Settings, video_factory: Callable[..., SyntheticVideo], tmp_path: Path
) -> None:
    video = video_factory(duration_s=60.0, fps=24)
    assert _leaks(video.path), "в исходнике должны быть теги, иначе проверка пустая"
    with harness(settings, make_adapters(video)) as h:
        job = h.pipeline().run(h.new_job())
        assert job.status == JobStatus.DONE
        checked: dict[str, Path] = {}

        cur = edits.current_segment(job, h.settings, 2)
        bounds = edits.plan(job, h.settings, 2, cur.start_s + 1.0, cur.end_s, snap=False)
        edits.apply(h.store, h.settings, h.adapters, job, 2, bounds, snap=False)
        trimmed = load_asset(job, 2)
        assert trimmed is not None
        checked["обрезка"] = job.job_dir / trimmed.file

        lib = banners.add_image(h.store, h.settings, "Промо", png_rgba(200, 100))
        place = banners.placement(lib, x=0.75, y=0.15, width=0.4, start_s=1.0, end_s=2.0)
        edits.set_banners(h.store, h.settings, h.adapters, job, 3, [place])
        bannered = load_asset(job, 3)
        assert bannered is not None and bannered.banners == 1
        checked["баннер"] = job.job_dir / bannered.file

        dest = tmp_path / "Downloads"
        checked["скачан Reel"] = exports.export(job, 2, "reel", dest).path
        checked["скачан клип"] = exports.export(job, 3, "raw", dest).path

        up = uploads.receive_file(h.settings, h.adapters.ffmpeg, video.path)
        own = uploads.create_job(h.store, h.settings, up.upload_id, subtitles=True)
        own = h.pipeline().run(own)
        assert own.status == JobStatus.DONE
        own_asset = load_asset(own, 1)
        assert own_asset is not None
        checked["свой ролик"] = own.job_dir / own_asset.file

        leaks = {name: _leaks(path) for name, path in checked.items()}
        assert all(not v for v in leaks.values()), leaks
