"""Хук, описание и хэштеги Reel (research.md R5, R10 фичи 002, FR-004…FR-007).

Ответ локальной LLM проверяется на признаки мусора; если он не годится, текст собирается
по шаблону из первой фразы клипа. Итоговое описание укладывается в лимиты Instagram.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from reelsclipper.config import normalize_hashtag
from reelsclipper.models import (
    CAPTION_MAX_CHARS,
    HASHTAGS_MAX,
    HOOK_MAX_CHARS,
    HOOK_MAX_WORDS,
    MENTIONS_MAX,
    Language,
    TextSource,
)

TEXT_MAX_CHARS = 220  # 1–2 предложения (research.md R5)
TOPIC_TAGS_MAX = 5
MIN_CYRILLIC_SHARE = 0.6
MAX_EMOJI = 3
_URL = re.compile(r"(https?://|www\.|\b[\w-]+\.(com|ru|net|org|io|me|ly)\b)", re.IGNORECASE)
_CYR = re.compile(r"[а-яё]", re.IGNORECASE)
_LETTER = re.compile(r"[^\W\d_]", re.UNICODE)
_SENTENCE = re.compile(r"(?<=[.!?…])\s+")
_EDGE_PUNCT = " \t\n.,;:!?…-—«»\"'()"

NO_SPEECH_HOOK = {Language.RU: "Смотри до конца", Language.EN: "Watch till the end"}
NO_SPEECH_TEXT = {Language.RU: "Лучший момент из видео.", Language.EN: "Best moment of the video."}


@dataclass(frozen=True)
class CaptionDraft:
    hook: str
    text: str
    hashtags: list[str] = field(default_factory=list)
    source: TextSource = TextSource.TEMPLATE


def _words(text: str) -> list[str]:
    return text.split()


def fit_hook(text: str) -> str:
    """Первые ≤ 6 слов, ≤ 40 символов, без висящей пунктуации."""
    words: list[str] = []
    for w in _words(text):
        candidate = " ".join([*words, w])
        if len(words) >= HOOK_MAX_WORDS or len(candidate.strip(_EDGE_PUNCT)) > HOOK_MAX_CHARS:
            break
        words.append(w)
    return " ".join(words).strip(_EDGE_PUNCT)


def fit_text(text: str, limit: int = TEXT_MAX_CHARS) -> str:
    """Целые предложения в пределах ``limit``; иначе обрезка по слову с многоточием."""
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    out = ""
    for sentence in _SENTENCE.split(text):
        candidate = f"{out} {sentence}".strip()
        if len(candidate) > limit:
            break
        out = candidate
    if out:
        return out
    cut = text[: limit - 1].rsplit(" ", 1)[0].rstrip(_EDGE_PUNCT)
    return cut + "…"


def normalize_hashtags(tags: Iterable[str]) -> list[str]:
    out: list[str] = []
    for raw in tags:
        tag = normalize_hashtag(str(raw))
        if tag and not tag.isdigit() and tag not in out:
            out.append(tag)
    return out


def _language_ok(text: str, language: Language | None) -> bool:
    letters = _LETTER.findall(text)
    if not letters:
        return False
    share = len(_CYR.findall(text)) / len(letters)
    if language == Language.RU:
        return share >= MIN_CYRILLIC_SHARE
    if language == Language.EN:
        return share <= 1 - MIN_CYRILLIC_SHARE
    return True


def _emoji_count(text: str) -> int:
    return sum(1 for ch in text if ord(ch) > 0xFFFF or 0x2600 <= ord(ch) <= 0x27BF)


def _norm(text: str) -> str:
    return " ".join(re.sub(r"[^\w\s]", " ", text.lower()).split())


def validate_llm_caption(
    reply: Mapping[str, Any] | None, clip_text: str, language: Language | None
) -> CaptionDraft | None:
    """Годный ответ LLM → черновик; мусор, пустой или неполный ответ → ``None``."""
    if not reply:
        return None
    hook_raw, text_raw = reply.get("hook"), reply.get("caption")
    if not isinstance(hook_raw, str) or not isinstance(text_raw, str):
        return None
    joined = f"{hook_raw} {text_raw}"
    if _URL.search(joined) or "@" in joined or _emoji_count(joined) > MAX_EMOJI:
        return None
    hook = fit_hook(hook_raw.replace("#", ""))
    text = fit_text(text_raw.replace("#", "").strip())
    if not hook or len(text) < 10 or text.endswith((",", ":", "—", "-")):
        return None
    if not _language_ok(f"{hook} {text}", language):
        return None
    norm_text, norm_clip = _norm(text), _norm(clip_text)
    # Повтор расшифровки целиком это не описание.
    if norm_clip and len(norm_text) > 40 and norm_text in norm_clip:
        return None
    raw_tags = reply.get("hashtags")
    tags = normalize_hashtags(raw_tags if isinstance(raw_tags, list) else [])[:TOPIC_TAGS_MAX]
    return CaptionDraft(hook=hook, text=text, hashtags=tags, source=TextSource.LLM)


def template_caption(clip_text: str, language: Language | None) -> CaptionDraft:
    """Шаблон: хук из начала первой фразы, описание из первой фразы клипа."""
    lang = language or Language.RU
    text = " ".join(clip_text.split())
    if not _LETTER.search(text):
        return CaptionDraft(hook=NO_SPEECH_HOOK[lang], text=NO_SPEECH_TEXT[lang])
    first = _SENTENCE.split(text, maxsplit=1)[0]
    hook = fit_hook(first) or NO_SPEECH_HOOK[lang]
    body = fit_text(first)
    if len(body) < 10:
        body = fit_text(text)
    return CaptionDraft(hook=hook, text=body)


def compose_caption(
    text: str, topic_tags: Iterable[str], fixed_tags: Iterable[str]
) -> tuple[str, list[str]]:
    """Описание + хэштеги в лимитах Instagram: ≤ 2200 символов, ≤ 30 хэштегов (FR-005)."""
    tags = normalize_hashtags([*topic_tags, *fixed_tags])[:HASHTAGS_MAX]
    tail = " ".join(f"#{t}" for t in tags)
    room = CAPTION_MAX_CHARS - (len(tail) + 2 if tail else 0)
    body = fit_text(text, max(room, 1))
    caption = f"{body}\n\n{tail}" if tail else body
    return caption.strip(), tags


def caption_problems(caption: str) -> list[str]:
    """Нарушения лимитов Instagram в готовом описании (FR-020); пусто, если всё в порядке."""
    problems = []
    if len(caption) > CAPTION_MAX_CHARS:
        problems.append(f"описание длиннее {CAPTION_MAX_CHARS} символов")
    if len(re.findall(r"(?<!\w)#\w+", caption)) > HASHTAGS_MAX:
        problems.append(f"больше {HASHTAGS_MAX} хэштегов")
    if len(re.findall(r"(?<!\w)@\w+", caption)) > MENTIONS_MAX:
        problems.append(f"больше {MENTIONS_MAX} упоминаний")
    return problems
