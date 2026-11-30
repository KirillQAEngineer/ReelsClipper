"""T014: описание, хук и хэштеги (research.md R5, R10 фичи 002)."""

from __future__ import annotations

from typing import Any

import pytest

from reelsclipper.core.caption import (
    caption_problems,
    compose_caption,
    fit_hook,
    fit_text,
    normalize_hashtags,
    template_caption,
    validate_llm_caption,
)
from reelsclipper.models import Language, TextSource

CLIP = "Почему большинство людей бросает спорт уже через месяц? Всё дело в ожиданиях."
GOOD: dict[str, Any] = {
    "hook": "Почему все бросают спорт",
    "caption": "Главная ошибка новичков в спорте. Разбираем, как не сдаться в первый месяц.",
    "hashtags": ["Спорт", "#мотивация", "спорт", "zож", "123"],
}


def test_valid_llm_reply() -> None:
    d = validate_llm_caption(GOOD, CLIP, Language.RU)
    assert d is not None
    assert d.source is TextSource.LLM
    assert d.hook == "Почему все бросают спорт"
    assert d.hashtags == ["спорт", "мотивация", "zож"]


@pytest.mark.parametrize(
    "patch",
    [
        {"caption": "Подробнее на https://example.com"},
        {"caption": "Пиши мне @someone в директ, расскажу всё"},
        {"caption": "Читай на site.ru и подписывайся"},
        {"caption": ""},
        {"caption": "Коротко"},
        {"caption": "Это текст, который обрывается на запятой,"},
        {"hook": ""},
        {"hook": 42},
        {"caption": "This answer is fully in English, not in Russian."},
        {"caption": "Отлично 😀😀😀😀 супер 😀"},
        {"caption": CLIP},
    ],
)
def test_garbage_rejected(patch: dict[str, Any]) -> None:
    assert validate_llm_caption(GOOD | patch, CLIP, Language.RU) is None


def test_empty_reply_rejected() -> None:
    assert validate_llm_caption(None, CLIP, Language.RU) is None
    assert validate_llm_caption({}, CLIP, Language.RU) is None


def test_long_hook_and_text_trimmed() -> None:
    d = validate_llm_caption(
        GOOD | {"hook": "Раз два три четыре пять шесть семь восемь", "caption": "Слово. " * 60},
        CLIP,
        Language.RU,
    )
    assert d is not None
    assert d.hook == "Раз два три четыре пять шесть"
    assert len(d.text) <= 220 and d.text.endswith(".")


def test_english_clip_accepts_english() -> None:
    reply = {"hook": "Why everyone quits", "caption": "The biggest beginner mistake, explained."}
    assert validate_llm_caption(reply, "Why do people quit?", Language.EN) is not None


def test_fit_helpers() -> None:
    assert fit_hook("Очень-очень-очень-длинное-слово-которое-не-влезает в хук") == ""
    assert fit_hook("Что? Да!") == "Что? Да"
    cut = fit_text("слово " * 100, 50)
    assert len(cut) <= 50 and cut.endswith("…")


def test_template_from_first_phrase() -> None:
    d = template_caption(CLIP, Language.RU)
    assert d.source is TextSource.TEMPLATE
    assert d.hook == "Почему большинство людей бросает спорт"  # 6-е слово не влезает в 40
    assert d.text == "Почему большинство людей бросает спорт уже через месяц?"


def test_template_without_speech() -> None:
    assert template_caption("", Language.RU).hook == "Смотри до конца"
    assert template_caption("  ", None).text == "Лучший момент из видео."
    assert template_caption("", Language.EN).hook == "Watch till the end"


def test_normalize_hashtags() -> None:
    assert normalize_hashtags(["#Reels", "мой тег", "reels", "", "2026"]) == ["reels", "мой_тег"]


def test_compose_caption_limits() -> None:
    caption, tags = compose_caption("Текст.", ["спорт"], ["reels", "спорт"])
    assert caption == "Текст.\n\n#спорт #reels"
    assert tags == ["спорт", "reels"]
    many = [f"тег{i}" for i in range(40)]
    caption, tags = compose_caption("Длинный текст. " * 300, many, [])
    assert len(tags) == 30
    assert len(caption) <= 2200
    assert caption_problems(caption) == []
    assert compose_caption("Без тегов.", [], []) == ("Без тегов.", [])


def test_caption_problems() -> None:
    assert caption_problems("a" * 2201) == ["описание длиннее 2200 символов"]
    assert caption_problems(" ".join(f"#t{i}" for i in range(31))) == ["больше 30 хэштегов"]
    assert caption_problems(" ".join(f"@u{i}" for i in range(21))) == ["больше 20 упоминаний"]
