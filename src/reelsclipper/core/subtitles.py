"""Субтитры и хук Reel в формате ASS (research.md R4 фичи 002, FR-002…FR-004).

Чистая логика: слова транскрипта с таймкодами → фрагменты по 2–4 слова → ASS-файл, который
ffmpeg вшивает фильтром ``ass`` (libass). ffmpeg здесь не нужен.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from reelsclipper.models import Backdrop, CoverStyle, HookPosition, SubStyle, Word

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

# Фича 004: стиль заголовка из шаблона (research.md R3 фичи 004).
HOOK_SIZES = {"S": 72, "M": 84, "L": 96, "XL": 112}
HOOK_MAX_LINES = 3
HOOK_MARGIN_ABOVE_SUBS = 900  # над двумя строками субтитров (низ субтитров на 640)
BOX_PADDING = 24
OUTLINE_WIDTH = 6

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


def _sub_text(chunk: Chunk, size: int = SUB_FONT_SIZE) -> str:
    lines = wrap_lines(escape_ass(chunk.text), round(LINE_CHARS * SUB_FONT_SIZE / size))
    if len(lines) <= 2:
        return r"\N".join(lines)
    small_size = round(size * SUB_SMALL_FONT_SIZE / SUB_FONT_SIZE)
    small = wrap_lines(escape_ass(chunk.text), round(LINE_CHARS * SUB_FONT_SIZE / small_size))
    return rf"{{\fs{small_size}}}" + r"\N".join(small)


def ass_color(hex_color: str, opacity: int = 100) -> str:
    """``#RRGGBB`` + непрозрачность в процентах → ``&HAABBGGRR`` для libass."""
    alpha = round(255 * (100 - opacity) / 100)
    r, g, b = hex_color[1:3], hex_color[3:5], hex_color[5:7]
    return f"&H{alpha:02X}{b}{g}{r}".upper()


def hook_layout(hook: str, style: CoverStyle) -> tuple[int, list[str]]:
    """Кегль и строки заголовка: перенос по словам, при переборе строк кегль меньше (US4-4)."""
    text = hook.upper() if style.uppercase else hook
    sizes = [v for v in HOOK_SIZES.values() if v <= HOOK_SIZES[style.size.value]]
    for size in reversed(sizes):
        line_chars = max(round(HOOK_LINE_CHARS * HOOK_SIZES["L"] / size), 8)
        lines = wrap_lines(escape_ass(text), line_chars)
        if len(lines) <= HOOK_MAX_LINES:
            return size, lines
    return sizes[0], lines


def hook_style_line(font_family: str, size: int, style: CoverStyle) -> str:
    primary = ass_color(style.text_color)
    if style.backdrop == Backdrop.BOX:
        back = ass_color(style.backdrop_color, style.backdrop_opacity)
        border, outline_col, outline, shadow = 3, back, BOX_PADDING, 0
    elif style.backdrop == Backdrop.OUTLINE:
        back = ass_color(style.backdrop_color, style.backdrop_opacity)
        border, outline_col, outline, shadow = 1, ass_color(style.backdrop_color), OUTLINE_WIDTH, 0
    else:
        back = "&H80000000"
        border, outline_col, outline, shadow = 1, "&H00000000", 0, 2
    align, margin_v = {
        HookPosition.TOP: (8, HOOK_MARGIN_V),
        HookPosition.CENTER: (5, 0),
        HookPosition.ABOVE_SUBS: (2, HOOK_MARGIN_ABOVE_SUBS),
    }[style.position]
    return (
        f"Style: Hook,{font_family},{size},{primary},{primary},{outline_col},"
        f"{back},0,0,0,0,100,100,0,0,{border},{outline},{shadow},{align},80,80,{margin_v},1"
    )


def sub_style_line(font_family: str, subs: SubStyle) -> str:
    """Строка ``Style: Sub``; при значениях по умолчанию совпадает с прежней побайтово."""
    return (
        f"Style: Sub,{font_family},{subs.size},{ass_color(subs.text_color)},"
        f"{ass_color(subs.text_color)},{ass_color(subs.outline_color)},"
        f"&H80000000,0,0,0,0,100,100,0,0,1,6,3,2,{SUB_MARGIN_H},{SUB_MARGIN_H},"
        f"{subs.margin_v},1"
    )


def build_ass(
    chunks: list[Chunk],
    hook: str,
    font_family: str,
    style: CoverStyle | None = None,
    subs: SubStyle | None = None,
) -> str:
    """ASS-файл: стиль ``Sub`` (субтитры внизу) и ``Hook`` (заголовок по стилю шаблона).

    Пустой заголовок не даёт события ``Hook`` (фича 004, FR-004a).
    """
    style = style or CoverStyle()
    fmt = (
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
        "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
        "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding"
    )
    subs = subs or SubStyle()
    sub_size = subs.size
    sub_style = sub_style_line(font_family, subs)
    hook = " ".join(hook.split())
    size, hook_lines = hook_layout(hook, style)
    hook_style = hook_style_line(font_family, size, style)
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
    if hook:
        hook_text = r"\N".join(hook_lines)
        lines.append(
            f"Dialogue: 1,{ass_time(HOOK_START_S)},{ass_time(style.duration_s)},Hook,,0,0,0,,"
            f"{{\\fad(0,{HOOK_FADE_MS})}}{hook_text}"
        )
    for c in chunks:
        times = f"{ass_time(c.start)},{ass_time(c.end)}"
        lines.append(f"Dialogue: 0,{times},Sub,,0,0,0,,{_sub_text(c, sub_size)}")
    return "\n".join(lines) + "\n"


# --- обложка фильма (фича 004, US8, research.md R12) ------------------------------------

FILM_TITLE_SIZES = (112, 96, 84, 72)
FILM_TITLE_LINE_CHARS = 16  # при кегле 112 на ширине ~920 px
FILM_TITLE_MAX_LINES = 2
FILM_META_SIZE = 56
FILM_MARGIN_TOP = 260
FILM_MARGIN_H = 80


def film_title_layout(title: str) -> tuple[int, list[str]]:
    """Кегль и строки названия: до 2 строк, длинное название мельче, но целиком."""
    text = escape_ass(" ".join(title.split()))
    lines: list[str] = []
    for size in FILM_TITLE_SIZES:
        chars = max(round(FILM_TITLE_LINE_CHARS * FILM_TITLE_SIZES[0] / size), 8)
        lines = wrap_lines(text, chars)
        if len(lines) <= FILM_TITLE_MAX_LINES:
            return size, lines
    return FILM_TITLE_SIZES[-1], lines


def build_film_ass(title: str, meta: str, font_family: str) -> str:
    """Название фильма и «Жанр · Год» поверх верха постера: один кадр, весь ролик."""
    fmt = (
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
        "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
        "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding"
    )
    size, lines = film_title_layout(title)
    title_h = round(size * 1.15) * len(lines)
    meta_v = FILM_MARGIN_TOP + title_h + 24
    out = [
        "[Script Info]",
        "ScriptType: v4.00+",
        f"PlayResX: {PLAY_W}",
        f"PlayResY: {PLAY_H}",
        "WrapStyle: 2",
        "ScaledBorderAndShadow: yes",
        "",
        "[V4+ Styles]",
        fmt,
        f"Style: FilmTitle,{font_family},{size},&H00FFFFFF,&H00FFFFFF,&H00000000,&H80000000,"
        f"0,0,0,0,100,100,0,0,1,2,3,8,{FILM_MARGIN_H},{FILM_MARGIN_H},{FILM_MARGIN_TOP},1",
        f"Style: FilmMeta,{font_family},{FILM_META_SIZE},&H00E6E6E6,&H00FFFFFF,&H00000000,"
        f"&H80000000,0,0,0,0,100,100,1,0,1,1,2,8,{FILM_MARGIN_H},{FILM_MARGIN_H},{meta_v},1",
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
        f"Dialogue: 1,{ass_time(0)},{ass_time(3600)},FilmTitle,,0,0,0,,{r'\N'.join(lines)}",
    ]
    meta = escape_ass(" ".join(meta.split()))
    if meta:
        out.append(f"Dialogue: 1,{ass_time(0)},{ass_time(3600)},FilmMeta,,0,0,0,,{meta}")
    return "\n".join(out) + "\n"
