"""Проверки шаблона при сохранении (фича 004, FR-005, data-model.md › PublicationTemplate)."""

from __future__ import annotations

import pytest

from reelsclipper.core.template import (
    TemplateError,
    contrast,
    ensure_valid,
    standard_template,
    validate_template,
)
from reelsclipper.models import CoverStyle, TemplateBody


def fields(check_list: list) -> set[str]:
    return {i.field for i in check_list}


def test_standard_is_clean() -> None:
    check = validate_template(standard_template(["подкаст"]))
    assert check.ok and not check.warnings


@pytest.mark.parametrize(
    ("kw", "field"),
    [
        ({"caption_formula": "{txt}"}, "caption_formula"),
        ({"hook_formula": "{text}"}, "hook_formula"),
        ({"hook_formula": "{hook} {hook}"}, "hook_formula"),
        ({"hook_formula": "один два три четыре пять шесть семь {hook}"}, "hook_formula"),
        (
            {"caption_formula": "x" * 2190 + "{hashtags}", "hashtags": ["длинныйтег"]},
            "caption_formula",
        ),
        (
            {
                "caption_formula": " ".join(f"#t{i}" for i in range(25)) + "{text}{hashtags}",
                "hashtags": [f"h{i}" for i in range(6)],
            },
            "hashtags",
        ),
        ({"caption_formula": " ".join(f"@u{i}" for i in range(21)) + "{text}"}, "caption_formula"),
    ],
)
def test_errors(kw: dict, field: str) -> None:
    check = validate_template(TemplateBody.model_validate(kw))
    assert field in fields(check.errors)
    with pytest.raises(TemplateError):
        ensure_valid(TemplateBody.model_validate(kw))


def test_warnings() -> None:
    check = validate_template(
        TemplateBody(
            caption_formula="Только свой текст",
            hashtags=["подкаст"],
            cover=CoverStyle(text_color="#222222", backdrop_color="#000000"),
        )
    )
    assert check.ok
    assert fields(check.warnings) == {"caption_formula", "hashtags", "cover"}


def test_empty_hook_formula_ok() -> None:
    assert validate_template(TemplateBody(hook_formula="")).ok


def test_contrast() -> None:
    assert contrast("#FFFFFF", "#000000") == pytest.approx(21.0)
    assert contrast("#777777", "#777777") == pytest.approx(1.0)


def test_film_placeholders_warn_but_save() -> None:
    from reelsclipper.core.template import validate_template
    from reelsclipper.models import TemplateBody

    check = validate_template(TemplateBody(caption_formula="{film} {year} {genre} {plot} {text}"))
    assert check.ok and any("{film}" in w.message for w in check.warnings)


def test_repeated_and_glued_placeholders_warn() -> None:
    check = validate_template(
        TemplateBody(caption_formula="{text}\n{hashtags}{film}{film}", hashtags=["кино"])
    )
    messages = " ".join(w.message for w in check.warnings)
    assert check.ok
    assert "{film} в описании больше одного раза" in messages
    assert "вплотную" in messages


def test_spaced_placeholders_do_not_warn() -> None:
    check = validate_template(TemplateBody(caption_formula="{text}\n\n{hashtags}"))
    messages = " ".join(w.message for w in check.warnings)
    assert "вплотную" not in messages and "больше одного раза" not in messages
