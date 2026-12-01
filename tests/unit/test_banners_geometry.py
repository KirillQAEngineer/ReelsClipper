"""T043: геометрия баннеров, перекрытия, фильтры и события ASS (фича 005, US6, R5)."""

from __future__ import annotations

import struct
import zlib
from pathlib import Path

import pytest

from reelsclipper.core import banners as b
from reelsclipper.core.subtitles import build_ass
from reelsclipper.models import BannerPlacement, CoverStyle, HookPosition

IMG = "banners/" + "a" * 64 + ".png"


def _png(w: int, h: int) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    raw = b"".join(b"\0" + b"\0\0\0\0" * w for _ in range(h))
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)
    return (
        b.PNG_SIGNATURE
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


def _img(**kw: object) -> BannerPlacement:
    return BannerPlacement.model_validate(
        {
            "kind": "image",
            "image": IMG,
            **kw,
        }
    )


def _txt(text: str = "Скидка 20%", **kw: object) -> BannerPlacement:
    return BannerPlacement.model_validate({"kind": "text", "text": text, **kw})


def test_rect_by_frame_shares_and_clamped_inside() -> None:
    r = b.rect(_img(x=0.5, y=0.5, width=0.5), (200, 100))
    assert (r.x0, r.x1) == (270, 810) and r.h == pytest.approx(270)
    assert r.y0 == pytest.approx(960 - 135)
    # Правый нижний угол: прямоугольник прижимается к краю, а не вылезает.
    corner = b.rect(_img(x=1.0, y=1.0, width=0.4), (100, 100))
    assert corner.x1 == 1080 and corner.y1 == 1920 and corner.w == pytest.approx(432)
    # В другом размере кадра доли те же.
    half = b.rect(_img(x=0.5, y=0.5, width=0.5), (200, 100), frame=(540, 960))
    assert (half.x0, half.x1) == (135, 405)


def test_text_rect_hugs_text_and_wraps() -> None:
    short = b.rect(_txt("Да", width=0.8))
    assert short.w < 0.8 * 1080
    size, lines = b.text_layout(_txt("очень длинный текст плашки на два ряда", width=0.3))
    assert size == 60 and len(lines) >= 2


def test_overlaps_hook_and_subtitles() -> None:
    style = CoverStyle(position=HookPosition.TOP)
    on_hook = _txt(y=0.25, width=0.6)
    on_subs = _img(y=(1920 - 640 - 80) / 1920, width=0.5)
    free = _img(x=0.85, y=0.95, width=0.2)
    sizes = {IMG: (100, 100)}
    warns = b.overlaps([on_hook, on_subs, free], hook="Заголовок", style=style, images=sizes)
    assert warns == ["Баннер 1 закрывает заголовок", "Баннер 2 закрывает субтитры"]
    # Без заголовка и субтитров предупреждений нет; заголовок только в своём окне времени.
    assert b.overlaps([on_hook], hook="", style=style) == []
    late = _txt(y=0.25, width=0.6, start_s=style.duration_s + 1, end_s=style.duration_s + 3)
    assert b.overlaps([late], hook="Заголовок", style=style, subtitles=False) == []
    assert b.overlaps([on_subs], subtitles=False, images=sizes) == []


def test_overlay_filter_with_enable_between(tmp_path: Path) -> None:
    (tmp_path / "banners").mkdir()
    (tmp_path / "banners" / ("a" * 64 + ".png")).write_bytes(_png(200, 100))
    items = b.overlays(
        [_img(x=0.8, y=0.85, width=0.3, start_s=5, end_s=10), _txt()], tmp_path, (1080, 1920), 30
    )
    assert len(items) == 1
    o = items[0]
    assert o.w % 2 == 0 and o.h % 2 == 0 and o.x + o.w <= 1080 and o.y + o.h <= 1920
    graph, out = b.overlay_graph(2, items)
    assert graph.startswith("[2:v]format=rgba,scale=")
    assert "enable='between(t,5.000,10.000)'" in graph and out == "bo0"
    # Отрезок обрезается по длине Reel; полностью за концом пропускается.
    assert b.overlays([_img(start_s=5, end_s=40)], tmp_path, (1080, 1920), 30)[0].end_s == 30
    assert b.overlays([_img(start_s=31, end_s=40)], tmp_path, (1080, 1920), 30) == []
    assert b.overlay_graph(1, []) == ("", "0:v")


def test_ass_event_for_text_banner() -> None:
    ass = build_ass([], "Хук", "Font")
    p = _txt(
        "Код {KINO}",
        style={"text_color": "#FF0000", "backdrop_color": "#000000", "backdrop_opacity": 50},
    )
    out = b.add_to_ass(ass, [_img(), p], "Font", 12.0)
    assert "Style: Banner2,Font,60,&H000000FF" in out and ",3,16,0,5," in out
    assert "&H80000000" in out  # фон 50%
    ev = [x for x in out.splitlines() if ",Banner2," in x]
    assert len(ev) == 1 and ev[0].startswith("Dialogue: 2,0:00:00.00,0:00:13.00,Banner2")
    assert "Код (KINO)" in ev[0] and "\\an5\\pos(" in ev[0]
    # Стиль идёт перед [Events], а strip_banners возвращает исходный ASS.
    assert out.index("Style: Banner2") < out.index("[Events]")
    assert b.strip_banners(out) == ass
    timed = b.add_to_ass(ass, [_txt(start_s=1.5, end_s=4)], "Font", 12.0)
    assert "Dialogue: 2,0:00:01.50,0:00:04.00,Banner1" in timed
    assert b.add_to_ass(ass, [], "Font", 12.0) == ass


def test_validate_range_and_count() -> None:
    b.validate([_txt(start_s=1, end_s=9.9)], 10.0)
    with pytest.raises(b.BannerError, match=r"длится 10\.0"):
        b.validate([_txt(start_s=5, end_s=12)], 10.0)
    with pytest.raises(b.BannerError, match=r"не больше 5"):
        b.validate([_txt()] * 6, 10.0)


def test_png_checks() -> None:
    assert b.check_png(_png(10, 20)) == (10, 20)
    with pytest.raises(b.BannerError, match="PNG"):
        b.check_png(b"\xff\xd8jpeg" * 10)
    with pytest.raises(b.BannerError, match="4096"):
        b.check_png(_png(1, 1)[:16] + struct.pack(">II", 5000, 10) + b"\0" * 10)
    with pytest.raises(b.BannerError, match="5 МБ"):
        b.check_png(_png(1, 1) + b"\0" * (5 * 1024 * 1024))


def test_image_path_only_inside_banner_folder() -> None:
    with pytest.raises(ValueError):
        _img(image="../../secret.png")
    with pytest.raises(ValueError):
        BannerPlacement.model_validate({"kind": "image", "image": "/etc/passwd"})


def test_fingerprint_part_empty_without_banners() -> None:
    assert b.fingerprint_part([]) == ""
    a = b.fingerprint_part([_txt(banner_id=1)])
    assert a == b.fingerprint_part([_txt(banner_id=2)])  # id библиотеки не влияет
    assert a != b.fingerprint_part([_txt(x=0.3)])
