"""T044: баннеры на синтетическом видео (фича 005, US6, R5).

Клипы в тестах короткие (3–6 с), поэтому отрезок «5–10 с» из спеки сжат до 1–2 с.
"""

from __future__ import annotations

import json
import struct
import zlib
from collections.abc import Callable
from pathlib import Path

import pytest

from reelsclipper import banners, edits
from reelsclipper.adapters.ffmpeg import FFmpeg
from reelsclipper.config import Settings
from reelsclipper.models import JobStatus
from reelsclipper.stages.prepare import load_asset, load_assets
from reelsclipper.stages.render import load_edit
from tests.conftest import SyntheticVideo
from tests.harness import Harness, harness, make_adapters

MAGENTA = (255, 0, 255)


def png_rgba(w: int, h: int, opaque_left: bool = True) -> bytes:
    """PNG: левая половина непрозрачная пурпурная, правая полностью прозрачная."""
    rows = b""
    for _y in range(h):
        row = bytearray([0])
        for x in range(w):
            on = x < w // 2 if opaque_left else True
            row += bytes([*MAGENTA, 255 if on else 0])
        rows += bytes(row)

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


def _pixel(ff: FFmpeg, video: Path, at_s: float, xy: tuple[int, int], tmp: Path) -> tuple[int, ...]:
    import cv2

    frame = tmp / f"f_{at_s:.2f}.png"
    ff.extract_frame(video, round(at_s * 1000), frame)
    img = cv2.imread(str(frame))
    b, g, r = img[xy[1], xy[0]]
    return int(r), int(g), int(b)


def _magenta_share(ff: FFmpeg, video: Path, at_s: float, y: int, tmp: Path) -> float:
    """Доля пурпурных точек в полосе ±40 px вокруг строки ``y``."""
    import cv2
    import numpy as np

    frame = tmp / f"band_{at_s:.2f}.png"
    ff.extract_frame(video, round(at_s * 1000), frame)
    band = cv2.imread(str(frame))[y - 40 : y + 40].astype(int)
    b, g, r = band[..., 0], band[..., 1], band[..., 2]
    return float(np.mean((r > 200) & (b > 200) & (g < 60)))


def _is_magenta(px: tuple[int, ...]) -> bool:
    r, g, b = px
    return r > 200 and b > 200 and g < 60


@pytest.fixture
def done(
    settings: Settings, video_factory: Callable[..., SyntheticVideo]
) -> tuple[Harness, object]:
    video = video_factory(duration_s=60.0, fps=24)
    with harness(settings, make_adapters(video)) as h:
        job = h.pipeline().run(h.new_job())
        assert job.status == JobStatus.DONE
        yield h, job


def test_png_visible_only_in_range_and_keeps_alpha(
    done: tuple[Harness, object], tmp_path: Path
) -> None:
    h, job = done
    ff = FFmpeg()
    before = {a.clip_index: a.fingerprint for a in load_assets(job)}  # type: ignore[arg-type]
    lib = banners.add_image(h.store, h.settings, "Промо", png_rgba(200, 100))
    place = banners.placement(lib, x=0.75, y=0.15, width=0.4, start_s=1.0, end_s=2.0)
    warnings = edits.set_banners(h.store, h.settings, h.adapters, job, 2, [place])  # type: ignore[arg-type]
    assert warnings == []

    after = {a.clip_index: a for a in load_assets(job)}  # type: ignore[arg-type]
    assert after[2].fingerprint != before[2] and after[2].banners == 1
    assert all(after[i].fingerprint == before[i] for i in before if i != 2)

    reel = job.job_dir / after[2].file  # type: ignore[attr-defined]
    info = ff.stream_info(reel)
    # Баннер 0.4 ширины в правом верхнем углу: левая половина непрозрачна, правая прозрачна.
    x0 = round(0.75 * info.width - 0.2 * info.width)
    y = round(0.15 * info.height)
    opaque = (x0 + round(0.1 * info.width), y)
    clear = (x0 + round(0.3 * info.width), y)
    assert _is_magenta(_pixel(ff, reel, 1.5, opaque, tmp_path))
    # Фон testsrc2 может содержать пурпур в любом месте, поэтому «прозрачно» значит
    # «пиксель такой же, как без баннера» (до его начала), а не «не пурпурный».
    base = _pixel(ff, reel, 0.5, clear, tmp_path)
    shown = _pixel(ff, reel, 1.5, clear, tmp_path)
    assert all(abs(a - b) < 40 for a, b in zip(base, shown, strict=True))
    assert not _is_magenta(_pixel(ff, reel, 0.5, opaque, tmp_path))


def test_text_banner_whole_reel_and_library_delete(
    done: tuple[Harness, object], tmp_path: Path
) -> None:
    h, job = done
    ff = FFmpeg()
    lib = banners.add_text(
        h.store,
        "Скидка",
        "−20% ПО КОДУ",
        {"text_color": "#FFFFFF", "backdrop_color": "#FF00FF", "backdrop_opacity": 100},
    )
    place = banners.placement(lib, x=0.5, y=0.1, width=0.6)
    edits.set_banners(h.store, h.settings, h.adapters, job, 3, [place])  # type: ignore[arg-type]
    asset = load_asset(job, 3)  # type: ignore[arg-type]
    assert asset is not None and asset.banners == 1
    reel = job.job_dir / asset.file  # type: ignore[attr-defined]
    info = ff.stream_info(reel)
    # Плашка пурпурная: видна и в начале, и в конце Reel.
    for t in (0.3, info.duration_s - 0.3):
        assert _magenta_share(ff, reel, t, round(0.1 * info.height), tmp_path) > 0.05, t

    # Тот же баннер ставится на другой Reel из библиотеки без ввода текста.
    again = banners.placement(banners.find(h.store, "скидка"), y=0.2)
    edits.set_banners(h.store, h.settings, h.adapters, job, 1, [again])  # type: ignore[arg-type]

    # Удаление из библиотеки не меняет Reels.
    fp = load_asset(job, 3).fingerprint  # type: ignore[arg-type, union-attr]
    banners.delete(h.store, h.settings, lib.id or 0)
    assert h.store.list_banners() == []
    edit = load_edit(job, 3)  # type: ignore[arg-type]
    assert edit is not None and edit.banners[0].text == "−20% ПО КОДУ"
    assert load_asset(job, 3).fingerprint == fp  # type: ignore[arg-type, union-attr]


def test_image_file_kept_while_used_by_reel(done: tuple[Harness, object]) -> None:
    h, job = done
    lib = banners.add_image(h.store, h.settings, "Лого", png_rgba(64, 64))
    image = h.settings.data_dir / (lib.image or "")
    edits.set_banners(  # type: ignore[arg-type]
        h.store, h.settings, h.adapters, job, 1, [banners.placement(lib)]
    )
    banners.delete(h.store, h.settings, "Лого")
    assert image.exists()  # на Reel он ещё стоит
    edits.set_banners(h.store, h.settings, h.adapters, job, 1, [])  # type: ignore[arg-type]
    assert load_edit(job, 1) is None  # без обрезки и баннеров правки нет
    lib2 = banners.add_image(h.store, h.settings, "Лого2", png_rgba(32, 32))
    banners.delete(h.store, h.settings, lib2.id or 0)
    assert not (h.settings.data_dir / (lib2.image or "")).exists()


def test_trim_reset_keeps_banners_and_range_checked(done: tuple[Harness, object]) -> None:
    h, job = done
    lib = banners.add_text(h.store, "Т", "Текст")
    seg = edits.current_segment(job, h.settings, 2)  # type: ignore[arg-type]
    too_long = banners.placement(lib, start_s=1.0, end_s=seg.duration_s + 5)
    with pytest.raises(edits.EditError, match="длится"):
        edits.set_banners(h.store, h.settings, h.adapters, job, 2, [too_long])  # type: ignore[arg-type]
    edits.set_banners(  # type: ignore[arg-type]
        h.store, h.settings, h.adapters, job, 2, [banners.placement(lib)]
    )
    bounds = edits.plan(job, h.settings, 2, seg.start_s, seg.end_s + 1, snap=False)  # type: ignore[arg-type]
    edits.apply(h.store, h.settings, h.adapters, job, 2, bounds, snap=False)  # type: ignore[arg-type]
    edits.apply(h.store, h.settings, h.adapters, job, 2, None)  # type: ignore[arg-type]
    edit = load_edit(job, 2)  # type: ignore[arg-type]
    assert edit is not None and len(edit.banners) == 1
    assert (edit.start_s, edit.end_s) == (seg.start_s, seg.end_s)
    log = (job.job_dir / "job.log").read_text("utf-8")  # type: ignore[attr-defined]
    assert '"edit.banners"' in log
    assert json.loads([x for x in log.splitlines() if '"edit.banners"' in x][-1])["count"] == 1


def test_preview_frame_has_banner(done: tuple[Harness, object]) -> None:
    h, job = done
    lib = banners.add_image(h.store, h.settings, "Промо", png_rgba(100, 100, opaque_left=False))
    place = banners.placement(lib, x=0.5, y=0.5, width=0.3, start_s=1.0, end_s=2.0)
    ff = FFmpeg()
    shown = edits.banner_frame(h.settings, ff, job, 1, 1.5, [place])  # type: ignore[arg-type]
    hidden = edits.banner_frame(h.settings, ff, job, 1, 0.5, [place])  # type: ignore[arg-type]
    import cv2

    a, b = cv2.imread(str(shown)), cv2.imread(str(hidden))
    cy, cx = a.shape[0] // 2, a.shape[1] // 2
    bb, gg, rr = a[cy, cx]
    assert rr > 200 and bb > 200 and gg < 60
    bb, gg, rr = b[cy, cx]
    assert not (rr > 200 and bb > 200 and gg < 60)
