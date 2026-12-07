"""Подпись Reel для Telegram (issue #109)."""

from __future__ import annotations

from reelsclipper.core.tg_caption import tg_caption

LINK = "https://www.instagram.com/reel/abc/"


def test_short_caption_gets_link() -> None:
    assert tg_caption("Привет #тег", LINK) == f"Привет #тег\n\nInstagram: {LINK}"


def test_no_link_no_tail() -> None:
    assert tg_caption("Привет", None) == "Привет"


def test_long_caption_trimmed_by_word_keeps_hashtags_and_link() -> None:
    text = "слово " * 300 + "#один #два"
    out = tg_caption(text, LINK)
    assert len(out) <= 1024
    assert out.endswith(f"#один #два\n\nInstagram: {LINK}")
    assert "…\n#один" in out and "слов…" not in out


def test_huge_hashtag_tail_is_dropped_to_keep_text() -> None:
    tags = " ".join(f"#тег{i}" for i in range(200))
    out = tg_caption("Начало текста. " + "а " * 400 + tags, LINK)
    assert len(out) <= 1024 and out.startswith("Начало текста.") and out.endswith(LINK)
    assert "#тег199" not in out


def test_never_exceeds_limit_without_spaces() -> None:
    out = tg_caption("я" * 5000, LINK)
    assert len(out) <= 1024 and out.endswith(LINK)
