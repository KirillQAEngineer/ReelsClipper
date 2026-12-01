"""Рендер формул шаблона (фича 004, research.md R1, R8, «Обрезка длинного описания»)."""

from __future__ import annotations

import pytest

from reelsclipper.core.caption import compose_caption
from reelsclipper.core.template import (
    TemplateError,
    combine_tags,
    parse_formula,
    render_caption,
    render_hook,
    standard_template,
)
from reelsclipper.models import CAPTION_MAX_CHARS, HASHTAGS_MAX, CoverStyle, TemplateBody

TEXT = "Главная ошибка новичков в бизнесе. Они боятся просить деньги за работу."


def body(**kw: object) -> TemplateBody:
    return TemplateBody.model_validate(kw)


@pytest.mark.parametrize(
    ("topic", "fixed"),
    [([], []), (["бизнес"], []), ([], ["подкаст"]), (["бизнес", "деньги"], ["подкаст", "бизнес"])],
)
def test_standard_equals_compose_caption(topic: list[str], fixed: list[str]) -> None:
    """«Стандартный» даёт ровно то же описание, что фича 002 (SC-005)."""
    assert render_caption(standard_template(fixed), TEXT, "Хук", topic) == compose_caption(
        TEXT, topic, fixed
    )


def test_standard_equals_compose_caption_long_text() -> None:
    long = " ".join(["Очень длинное предложение про деньги и работу."] * 80)
    tags = [f"тег{i}" for i in range(20)]
    assert render_caption(standard_template(tags), long, "Хук", []) == compose_caption(
        long, [], tags
    )


def test_custom_formula_with_cta_and_hook() -> None:
    tpl = body(caption_formula="{hook}\n\n{text}\n\nПодпишись\n\n{hashtags}", hashtags=["подкаст"])
    caption, tags = render_caption(tpl, TEXT, "Ошибка новичков", ["бизнес"])
    assert caption == f"Ошибка новичков\n\n{TEXT}\n\nПодпишись\n\n#бизнес #подкаст"
    assert tags == ["бизнес", "подкаст"]


def test_empty_hook_and_tags_leave_no_gaps() -> None:
    tpl = body(caption_formula="🔥 {hook} 🔥\n\n\n{text}\n\n{hashtags}")
    caption, _ = render_caption(tpl, TEXT, "", [])
    assert caption == f"🔥 🔥\n\n{TEXT}"


def test_braces_escape() -> None:
    tpl = body(caption_formula="{{цитата}} {text}")
    assert render_caption(tpl, "Текст клипа.", "", [])[0] == "{цитата} Текст клипа."


@pytest.mark.parametrize("formula", ["{txt}", "{ text2 }", "ой { скобка", "{text} }"])
def test_unknown_placeholder_or_lonely_brace(formula: str) -> None:
    with pytest.raises(TemplateError) as exc:
        parse_formula(formula, fld="caption_formula")
    assert exc.value.field == "caption_formula"


def test_only_text_is_shortened() -> None:
    cta = "Подпишись на канал! " * 50  # ~1000 символов постоянного текста
    tpl = body(caption_formula=cta + "\n{text}\n{hashtags}", hashtags=["подкаст"])
    long = " ".join(["Предложение про бизнес и деньги."] * 200)
    caption, _ = render_caption(tpl, long, "", [])
    assert len(caption) <= CAPTION_MAX_CHARS
    assert caption.startswith(cta.strip())
    assert caption.endswith("#подкаст")


def test_topic_tags_dropped_first() -> None:
    fixed = [f"f{i}" for i in range(28)]
    tags = combine_tags(["a", "b", "c", "d"], fixed)
    assert len(tags) == HASHTAGS_MAX
    assert tags[:2] == ["a", "b"]
    assert tags[2:] == fixed


@pytest.mark.parametrize(
    ("formula", "hook", "expected"),
    [
        ("{hook}", "Главная ошибка новичков", "Главная ошибка новичков"),
        ("", "Главная ошибка", ""),
        ("{hook}", "", ""),
        (
            "Смотри: {hook}",
            "Главная ошибка новичков в бизнесе сегодня",
            "Смотри: Главная ошибка новичков в",
        ),
        ("Без хука", "Главная ошибка", "Без хука"),
    ],
)
def test_render_hook(formula: str, hook: str, expected: str) -> None:
    out = render_hook(body(hook_formula=formula), hook)
    assert out == expected
    assert len(out) <= 40 and len(out.split()) <= 6


def test_cover_style_default_matches_002() -> None:
    assert CoverStyle().thumb_offset_ms == 1000


def test_film_placeholders() -> None:
    from reelsclipper.core.template import film_values, uses_film
    from reelsclipper.models import FilmInfo

    body = TemplateBody(caption_formula="Название: «{film}» ({year}) {genre}\n{plot}\n\n{text}")
    film = FilmInfo(
        source="manual",
        title="Брат",
        year=1997,
        genres=["Криминал", "драма"],
        overview="  О  Даниле ",
    )
    vals = film_values(film)
    assert vals == {"film": "Брат", "year": "1997", "genre": "Криминал, драма", "plot": "О Даниле"}
    caption, _ = render_caption(body, "Текст", "", [], vals)
    assert caption == "Название: «Брат» (1997) Криминал, драма\nО Даниле\n\nТекст"
    # Без фильма места и скобки вокруг них исчезают, строки не рвутся пустотой.
    empty, _ = render_caption(body, "Текст", "", [])
    assert empty == "Название:\n\nТекст"
    no_year, _ = render_caption(body, "Текст", "", [], {**vals, "year": ""})
    assert no_year.startswith("Название: «Брат» Криминал, драма")
    assert uses_film(body.caption_formula) and not uses_film("{text}") and not uses_film("{x")
    assert film_values(None) == {}


def test_literal_brackets_stay() -> None:
    body = TemplateBody(caption_formula="(смотри) «{hook}» {text}")
    caption, _ = render_caption(body, "Текст", "", [])
    assert caption == "(смотри) Текст"


def test_film_tags() -> None:
    from types import SimpleNamespace

    from reelsclipper.core.template import film_tags

    film = SimpleNamespace(title="Брат 2", genres=["Боевик", "Криминал", "боевик"])
    assert film_tags(film) == ["брат2", "боевик", "криминал"]
    assert film_tags(None) == []
    assert film_tags(SimpleNamespace(title="Ёлки-палки!", genres=[])) == ["елкипалки"]
