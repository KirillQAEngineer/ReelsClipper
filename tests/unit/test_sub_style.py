"""Профиль оформления аккаунта: стиль субтитров и баннеры в шаблоне (спека #140, тикет #145)."""

from __future__ import annotations

from reelsclipper.core.subtitles import build_ass, chunk_words
from reelsclipper.models import (
    BannerKind,
    BannerPlacement,
    SubStyle,
    TemplateBody,
    TemplateSnapshot,
    Word,
)
from reelsclipper.templates import parse_body

WORDS = [
    Word(word=t, prob=0.9, start=i * 0.4, end=i * 0.4 + 0.35)
    for i, t in enumerate(["раз", "два", "три"])
]
FONT = "Montserrat ExtraBold"


def _sub_line(ass: str) -> str:
    return next(x for x in ass.splitlines() if x.startswith("Style: Sub,"))


def test_default_sub_style_is_the_old_look() -> None:
    line = _sub_line(build_ass(chunk_words(WORDS, clip_len=5), "", FONT))
    assert line == (
        f"Style: Sub,{FONT},78,&H00FFFFFF,&H00FFFFFF,&H00000000,"
        "&H80000000,0,0,0,0,100,100,0,0,1,6,3,2,90,90,640,1"
    )
    assert build_ass([], "x", FONT) == build_ass([], "x", FONT, None, SubStyle())


def test_custom_sub_style_changes_style_line() -> None:
    subs = SubStyle(text_color="#FFE600", outline_color="#112233", size=96, margin_v=500)
    line = _sub_line(build_ass(chunk_words(WORDS, clip_len=5), "", FONT, None, subs))
    assert ",96,&H0000E6FF,&H0000E6FF,&H00332211," in line and line.endswith(",500,1")


def test_old_template_json_loads_with_defaults() -> None:
    body = TemplateBody.model_validate_json('{"caption_formula": "{text}", "hashtags": []}')
    assert body.subs == SubStyle() and body.banners == []
    snap = TemplateSnapshot.model_validate(body.model_dump() | {"version": 1})
    assert snap.subs == SubStyle()


def test_parse_body_merges_subs_and_banners() -> None:
    place = {"kind": "text", "text": "Подписка", "banner_id": 1}
    body = parse_body({"subs": {"size": 90}, "banners": [place]})
    assert body.subs.size == 90 and body.subs.text_color == "#FFFFFF"
    assert body.banners == [BannerPlacement(kind=BannerKind.TEXT, text="Подписка", banner_id=1)]
