"""ASS-заголовок по стилю обложки (фича 004, research.md R3, R10)."""

from __future__ import annotations

from reelsclipper.core.subtitles import (
    HOOK_FONT_SIZE,
    HOOK_MARGIN_V,
    SUB_MARGIN_V,
    ass_color,
    build_ass,
    hook_layout,
)
from reelsclipper.models import CoverStyle


def hook_style(ass: str) -> list[str]:
    line = next(x for x in ass.splitlines() if x.startswith("Style: Hook,"))
    return line.split(",")


def hook_event(ass: str) -> str | None:
    return next((x for x in ass.splitlines() if ",Hook,," in x), None)


def test_default_style_is_002_bytes() -> None:
    ass = build_ass([], "Главная ошибка", "F")
    assert (
        f"Style: Hook,F,{HOOK_FONT_SIZE},&H00FFFFFF,&H00FFFFFF,&H66000000,"
        f"&H66000000,0,0,0,0,100,100,0,0,3,24,0,8,80,80,{HOOK_MARGIN_V},1"
    ) in ass
    assert ass == build_ass([], "Главная ошибка", "F", CoverStyle())


def test_ass_color() -> None:
    assert ass_color("#FFE600") == "&H0000E6FF"
    assert ass_color("#000000", 60) == "&H66000000"
    assert ass_color("#102030", 0) == "&HFF302010"


def test_positions_stay_above_ig_ui() -> None:
    for pos, align in (("top", "8"), ("center", "5"), ("above_subs", "2")):
        st = hook_style(build_ass([], "Хук", "F", CoverStyle(position=pos)))
        assert st[18] == align
        if pos == "above_subs":
            assert int(st[21]) > SUB_MARGIN_V + 2 * 78  # над двумя строками субтитров


def test_backdrops() -> None:
    box = hook_style(build_ass([], "Хук", "F", CoverStyle(backdrop="box")))
    outline = hook_style(build_ass([], "Хук", "F", CoverStyle(backdrop="outline")))
    none = hook_style(build_ass([], "Хук", "F", CoverStyle(backdrop="none")))
    assert box[15] == "3"
    assert outline[15] == "1" and outline[16] == "6"
    assert none[15] == "1" and none[16] == "0"


def test_uppercase_and_duration() -> None:
    ass = build_ass([], "Главная ошибка", "F", CoverStyle(uppercase=True, duration_s=3.5))
    ev = hook_event(ass)
    assert ev is not None and "ГЛАВНАЯ" in ev and ",0:00:03.50,Hook" in ev


def test_empty_hook_has_no_event() -> None:
    assert hook_event(build_ass([], "", "F")) is None
    assert hook_event(build_ass([], "   ", "F")) is None


def test_long_hook_shrinks() -> None:
    size, lines = hook_layout(
        "Невероятно длинный заголовок про предпринимательство", CoverStyle(size="XL")
    )
    assert len(lines) <= 3
    assert size < 112
