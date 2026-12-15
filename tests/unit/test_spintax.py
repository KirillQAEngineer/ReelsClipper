"""Спинтакс в формулах описания и заголовка (#132)."""

from __future__ import annotations

import itertools
import random
from pathlib import Path

import pytest

from reelsclipper.core.template import (
    TemplateError,
    expand_spintax,
    first_variant,
    has_spintax,
    longest_variant,
    render_caption,
    render_hook,
    standard_template,
    uses_film,
    validate_template,
)
from reelsclipper.spintax import clip_chooser, pick_index, sample_choosers
from reelsclipper.store import Store


def last(_k: str, options: object) -> int:
    return len(options) - 1  # type: ignore[arg-type]


def test_expand_plain_groups_and_nesting() -> None:
    assert expand_spintax("{Смотри|Глянь} это", first_variant) == "Смотри это"
    assert expand_spintax("{Смотри|Глянь} это", last) == "Глянь это"
    assert expand_spintax("{a|{b|c}}", last) == "c"
    assert expand_spintax("{{x|y} один|два}", first_variant) == "x один"


def test_placeholders_and_literal_braces_untouched() -> None:
    assert expand_spintax("{text}\n\n{hashtags}", last) == "{text}\n\n{hashtags}"
    assert expand_spintax("{{не группа|раз}}", last) == "{{не группа|раз}}"
    assert expand_spintax("{Итог: {hook}|Глянь}", first_variant) == "Итог: {hook}"
    assert expand_spintax("без скобок | и так", first_variant) == "без скобок | и так"


def test_empty_variant_and_unclosed_group() -> None:
    with pytest.raises(TemplateError):
        expand_spintax("{a|}", first_variant)
    assert expand_spintax("{a|b", first_variant) == "{a|b"  # ошибку даст parse_formula


def test_has_spintax_and_uses_film() -> None:
    assert has_spintax("{a|b}") and not has_spintax("{text}")
    assert uses_film("{Фильм {film}|Кино}")


def test_render_uses_chooser() -> None:
    body = standard_template().model_copy(
        update={"caption_formula": "{Смотри|Зацени}: {text}", "hook_formula": "{Глянь|Ого}: {hook}"}
    )
    cap, _ = render_caption(body, "Текст", "Хук", [], None, last)
    assert cap == "Зацени: Текст"
    assert render_hook(body, "Хук", last) == "Ого: Хук"
    assert render_hook(body, "Хук") == "Глянь: Хук"


def test_validate_checks_longest_variant_and_errors() -> None:
    ok = standard_template().model_copy(update={"caption_formula": "{a|b} {text}"})
    assert validate_template(ok).ok
    bad = standard_template().model_copy(update={"caption_formula": "{a|} {text}"})
    assert [i.field for i in validate_template(bad).errors] == ["caption_formula"]
    long_ = standard_template().model_copy(update={"caption_formula": "{x|" + "я" * 2300 + "}"})
    assert not validate_template(long_).ok
    unknown = standard_template().model_copy(update={"caption_formula": "{a|{нет}} {text}"})
    assert longest_variant("k", ["a", "{нет}"]) == 1
    assert not validate_template(unknown).ok


def test_pick_index_avoids_last() -> None:
    rng = random.Random(1)
    assert {pick_index(3, 1, rng) for _ in range(50)} == {0, 2}
    assert pick_index(1, 0, rng) == 0


def test_sample_choosers_differ_between_samples() -> None:
    a, b, c = sample_choosers(3, random.Random(7))
    opts = ["x", "y", "z"]
    picks = [f("k", opts) for f in (a, b, c)]
    assert picks[0] != picks[1] and picks[1] != picks[2]


def test_clip_chooser_memo_and_no_repeat(tmp_path: Path) -> None:
    store = Store(tmp_path / "db.sqlite")
    opts = ["a", "b", "c"]
    seen = []
    for clip in range(1, 6):
        job = store.create_job(f"u{clip}", tmp_path / "jobs", account_key="acc")
        seen.append(
            clip_chooser(store, "acc", job.id, 1, "caption", random.Random(clip))("k", opts)
        )
        # повторный запрос того же клипа стабилен
        again = clip_chooser(store, "acc", job.id, 1, "caption", random.Random(99))("k", opts)
        assert again == seen[-1]
    assert all(x != y for x, y in itertools.pairwise(seen))
    # другой аккаунт и другое поле независимы
    other = store.create_job("uz", tmp_path / "jobs", account_key="acc2")
    assert clip_chooser(store, "acc2", other.id, 1, "hook")("k", opts) in range(3)


def test_clip_chooser_without_store_is_stable() -> None:
    f = clip_chooser(None, "acc", "job", 2, "caption")
    assert f("k", ["a", "b", "c"]) == f("k", ["a", "b", "c"])


def test_validate_checks_every_branch() -> None:
    for formula in ("{длинный текст тут|{bogus}} {text}", "{длинный текст тут|{b|}} {text}"):
        body = standard_template().model_copy(update={"caption_formula": formula})
        assert not validate_template(body).ok, formula


def test_longest_uses_expanded_length() -> None:
    assert longest_variant("k", ["{aaaa|b}", "cccccc"]) == 1


def test_double_brace_escapes_next_to_groups() -> None:
    assert expand_spintax("Цена {{ {a|b}", first_variant) == "Цена {{ a"
    assert expand_spintax("{{ {a|b} }}", last) == "{{ b }}"
    assert uses_film("{{film}|{year}}")
