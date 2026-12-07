"""Подпись Reel для Telegram: лимит 1024 символа вместо 2200 у Instagram (issue #109)."""

from __future__ import annotations

CAPTION_LIMIT = 1024
LINK_PREFIX = "Instagram: "


def _split_tags(text: str) -> tuple[str, str]:
    """Описание без хвоста из хэштегов и сам хвост."""
    words = text.split()
    i = len(words)
    while i > 0 and words[i - 1].startswith("#"):
        i -= 1
    return " ".join(words[:i]), " ".join(words[i:])


def _cut(text: str, limit: int) -> str:
    """Обрезка по слову до ``limit`` символов с многоточием; переносы строк сохраняются."""
    if len(text) <= limit:
        return text
    cut = text[: max(limit - 1, 0)]
    if " " in cut and not text[len(cut)].isspace():
        cut = cut.rsplit(" ", 1)[0]
    return cut.rstrip(" ,.;:-—") + "…"


def tg_caption(caption: str, link: str | None, limit: int = CAPTION_LIMIT) -> str:
    """Описание Reel + ссылка на него в Instagram, не длиннее ``limit``.

    Длинное описание обрезается по слову, хэштеги в конце сохраняются, если на них
    остаётся не больше половины места; ссылка остаётся всегда.
    """
    caption = caption.strip()
    tail = f"\n\n{LINK_PREFIX}{link}" if link else ""
    budget = limit - len(tail)
    if len(caption) <= budget:
        return caption + tail
    body, tags = _split_tags(caption)
    if tags and body and len(tags) + 1 <= budget // 2:
        return _cut(body, budget - len(tags) - 1) + "\n" + tags + tail
    return _cut(caption, budget) + tail
