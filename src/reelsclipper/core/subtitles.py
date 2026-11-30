"""Субтитры и хук Reel в формате ASS (research.md R4 фичи 002, FR-002…FR-004).

Чистая логика: слова транскрипта с таймкодами → фрагменты по 2–4 слова → ASS-файл, который
ffmpeg вшивает фильтром ``ass`` (libass). ffmpeg здесь не нужен.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from reelsclipper.models import Word

# Версия оформления: меняется при любой правке стиля, чтобы пересобрать Reels (R6).
STYLE_VERSION = 1
PLAY_W, PLAY_H = 1080, 1920
SUB_FONT_SIZE = 78
SUB_SMALL_FONT_SIZE = 62  # если фрагмент не влез в 2 строки
SUB_MARGIN_V = 640  # нижний край текста от низа кадра: выше подписи и кнопок Instagram
SUB_MARGIN_H = 90
LINE_CHARS = 18  # ~900 px при кегле 78
HOOK_FONT_SIZE = 96
HOOK_MARGIN_V = 400
HOOK_LINE_CHARS = 14
HOOK_START_S = 0.0
HOOK_END_S = 2.0
HOOK_FADE_MS = 200
THUMB_OFFSET_MS = 1000  # кадр с хуком становится обложкой (research.md R3)

MAX_WORDS = 4
MIN_WORDS = 2
PAUSE_S = 0.35
HOLD_S = 1.5
SENTENCE_END = (".", "!", "?", "…")


@dataclass(frozen=True)
class Chunk:
    start: float
    end: float
    words: tuple[str, ...]

    @property
    def text(self) -> str:
        return " ".join(self.words).rstrip(",;:")


def clip_words(words: Iterable[Word], start_s: float, end_s: float) -> list[Word]:
    """Слова, середина которых внутри клипа, со временем от начала клипа."""
    out: list[Word] = []
    length = end_s - start_s
    for w in words:
        mid = (w.start + w.end) / 2
        if not start_s <= mid < end_s:
            continue
        token = w.word.strip()
        if not token:
            continue
        s = min(max(w.start - start_s, 0.0), length)
        e = min(max(w.end - start_s, s), length)
        out.append(Word(start=s, end=e, word=token, prob=w.prob))
    return out


def _ends_sentence(token: str) -> bool:
    return token.rstrip("»\"')").endswith(SENTENCE_END)


def chunk_words(
    words: list[Word],
    *,
    max_words: int = MAX_WORDS,
    pause_s: float = PAUSE_S,
    hold_s: float = HOLD_S,
    clip_len: float | None = None,
) -> list[Chunk]:
    """Фрагменты по 2–4 слова: разрыв на 4 словах, паузе > ``pause_s`` и конце предложения.

    Одно слово сливается с соседом, если тот не полон и между ними нет паузы и конца
    предложения. Фрагмент держится до начала следующего, но не дольше ``hold_s`` после
    своего последнего слова.
    """
    groups: list[list[Word]] = []
    current: list[Word] = []
    for w in words:
        if current:
            prev = current[-1]
            if (
                len(current) >= max_words
                or w.start - prev.end > pause_s
                or _ends_sentence(prev.word)
            ):
                groups.append(current)
                current = []
        current.append(w)
    if current:
        groups.append(current)

    merged: list[list[Word]] = []
    for group in groups:
        if (
            merged
            and (len(group) < MIN_WORDS or len(merged[-1]) < MIN_WORDS)
            and len(merged[-1]) + len(group) <= max_words
            and group[0].start - merged[-1][-1].end <= pause_s
            and not _ends_sentence(merged[-1][-1].word)
        ):
            merged[-1] = merged[-1] + group
        elif (
            merged
            and len(group) < MIN_WORDS
            and len(merged[-1]) > MIN_WORDS
            and group[0].start - merged[-1][-1].end <= pause_s
            and not _ends_sentence(merged[-1][-1].word)
        ):
            # 4 + 1 → 3 + 2: последнее слово соседа переходит в одиночный фрагмент.
            merged.append([merged[-1][-1], *group])
            merged[-2] = merged[-2][:-1]
        else:
            merged.append(group)

    chunks: list[Chunk] = []
    for i, group in enumerate(merged):
        start = group[0].start
        end = group[-1].end + hold_s
        if i + 1 < len(merged):
            end = min(end, merged[i + 1][0].start)
        if clip_len is not None:
            end = min(end, clip_len)
        end = max(end, group[-1].end)
        chunks.append(Chunk(start=start, end=end, words=tuple(w.word for w in group)))
    return chunks


def wrap_lines(text: str, line_chars: int) -> list[str]:
    """Перенос по словам: строка не длиннее ``line_chars``, если слово само не длиннее."""
    lines: list[str] = []
    for word in text.split():
        if lines and len(lines[-1]) + 1 + len(word) <= line_chars:
            lines[-1] += " " + word
        else:
            lines.append(word)
    return lines


def escape_ass(text: str) -> str:
    """Убирает то, что libass понимает как команды: ``{ }`` и обратную косую черту."""
    return text.replace("\\", "/").replace("{", "(").replace("}", ")").replace("\n", " ")


def ass_time(seconds: float) -> str:
    cs = max(0, round(seconds * 100))
    h, rest = divmod(cs, 360_000)
    m, rest = divmod(rest, 6_000)
    s, cs = divmod(rest, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _sub_text(chunk: Chunk) -> str:
    lines = wrap_lines(escape_ass(chunk.text), LINE_CHARS)
    if len(lines) <= 2:
        return r"\N".join(lines)
    small = wrap_lines(
        escape_ass(chunk.text), round(LINE_CHARS * SUB_FONT_SIZE / SUB_SMALL_FONT_SIZE)
    )
    return rf"{{\fs{SUB_SMALL_FONT_SIZE}}}" + r"\N".join(small)


def build_ass(chunks: list[Chunk], hook: str, font_family: str) -> str:
    """ASS-файл: стиль ``Sub`` (субтитры внизу) и ``Hook`` (заголовок сверху, 0–2 с)."""
    fmt = (
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
        "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
        "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding"
    )
    sub_style = (
        f"Style: Sub,{font_family},{SUB_FONT_SIZE},&H00FFFFFF,&H00FFFFFF,&H00000000,"
        f"&H80000000,0,0,0,0,100,100,0,0,1,6,3,2,{SUB_MARGIN_H},{SUB_MARGIN_H},"
        f"{SUB_MARGIN_V},1"
    )
    # BorderStyle 3: полупрозрачная подложка под заголовком.
    hook_style = (
        f"Style: Hook,{font_family},{HOOK_FONT_SIZE},&H00FFFFFF,&H00FFFFFF,&H66000000,"
        f"&H66000000,0,0,0,0,100,100,0,0,3,24,0,8,80,80,{HOOK_MARGIN_V},1"
    )
    lines = [
        "[Script Info]",
        "ScriptType: v4.00+",
        f"PlayResX: {PLAY_W}",
        f"PlayResY: {PLAY_H}",
        "WrapStyle: 2",
        "ScaledBorderAndShadow: yes",
        "",
        "[V4+ Styles]",
        fmt,
        sub_style,
        hook_style,
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    hook_text = r"\N".join(wrap_lines(escape_ass(hook), HOOK_LINE_CHARS))
    lines.append(
        f"Dialogue: 1,{ass_time(HOOK_START_S)},{ass_time(HOOK_END_S)},Hook,,0,0,0,,"
        f"{{\\fad(0,{HOOK_FADE_MS})}}{hook_text}"
    )
    for c in chunks:
        lines.append(
            f"Dialogue: 0,{ass_time(c.start)},{ass_time(c.end)},Sub,,0,0,0,,{_sub_text(c)}"
        )
    return "\n".join(lines) + "\n"
