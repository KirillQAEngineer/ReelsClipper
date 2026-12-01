"""Баннеры на Reel: геометрия, перекрытия, оверлеи ffmpeg и события ASS (фича 005, US6, R5).

Чистая логика без ffmpeg. Место баннера задаётся долями кадра (центр ``x``, ``y`` и ширина
``width``), поэтому не зависит от 1080×1920. Прямоугольник всегда целиком внутри кадра:
центр сдвигается к краю, если баннер вылезает. Одна и та же геометрия используется для
прожига, предпросмотра и предупреждений о перекрытии.

Картинка (PNG с альфой) накладывается фильтром ``overlay`` с ``enable=between(t,a,b)``.
Текстовая плашка это событие ASS со своим стилем ``Banner<N>`` (``BorderStyle=3`` даёт
фон), так что новых зависимостей нет.
"""

from __future__ import annotations

import struct
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

from reelsclipper.core.subtitles import (
    HOOK_MARGIN_ABOVE_SUBS,
    HOOK_MARGIN_V,
    PLAY_H,
    PLAY_W,
    SUB_FONT_SIZE,
    SUB_MARGIN_H,
    SUB_MARGIN_V,
    ass_color,
    ass_time,
    escape_ass,
    hook_layout,
    wrap_lines,
)
from reelsclipper.models import (
    BANNER_IMAGE_MAX_BYTES,
    BANNER_IMAGE_MAX_SIDE,
    MAX_BANNERS_PER_REEL,
    BannerKind,
    BannerPlacement,
    BannerSize,
    CoverStyle,
    HookPosition,
)

TEXT_SIZES = {BannerSize.S: 44, BannerSize.M: 60, BannerSize.L: 80}
TEXT_PADDING = 16
LINE_HEIGHT = 1.25
CHAR_WIDTH = 0.55  # средняя ширина буквы в долях кегля (шрифт приложения)
HOOK_MARGIN_H = 80
STYLE_PREFIX = "Banner"
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


class BannerError(ValueError):
    """Баннер нельзя поставить: отрезок вне Reel, больше 5 штук, плохой PNG."""


@dataclass(frozen=True)
class Rect:
    x0: float
    y0: float
    x1: float
    y1: float

    @property
    def w(self) -> float:
        return self.x1 - self.x0

    @property
    def h(self) -> float:
        return self.y1 - self.y0

    def intersects(self, other: Rect) -> bool:
        return (
            self.x0 < other.x1 and other.x0 < self.x1 and self.y0 < other.y1 and other.y0 < self.y1
        )


@dataclass(frozen=True)
class Overlay:
    """Картинка для ``overlay``: левый верхний угол и размер в пикселях кадра."""

    path: Path
    x: int
    y: int
    w: int
    h: int
    start_s: float | None
    end_s: float | None

    def enable(self) -> str:
        if self.start_s is None or self.end_s is None:
            return ""
        return f":enable='between(t,{self.start_s:.3f},{self.end_s:.3f})'"


# --- PNG ------------------------------------------------------------------------------


def png_size(data: bytes) -> tuple[int, int]:
    """Ширина и высота из заголовка PNG (IHDR); не PNG → ``BannerError``."""
    if len(data) < 24 or not data.startswith(PNG_SIGNATURE) or data[12:16] != b"IHDR":
        raise BannerError("Нужна картинка PNG")
    w, h = struct.unpack(">II", data[16:24])
    if w <= 0 or h <= 0:
        raise BannerError("Картинка PNG повреждена")
    return w, h


def check_png(data: bytes) -> tuple[int, int]:
    """Проверка картинки для библиотеки (data-model.md › Banner.image)."""
    if len(data) > BANNER_IMAGE_MAX_BYTES:
        mb = BANNER_IMAGE_MAX_BYTES // (1024 * 1024)
        raise BannerError(f"Картинка больше {mb} МБ")
    w, h = png_size(data)
    if max(w, h) > BANNER_IMAGE_MAX_SIDE:
        raise BannerError(f"Сторона картинки больше {BANNER_IMAGE_MAX_SIDE} px")
    return w, h


def image_size(path: Path) -> tuple[int, int]:
    with path.open("rb") as fh:
        return png_size(fh.read(24))


# --- геометрия ------------------------------------------------------------------------


def _even(v: float) -> int:
    return max(2, round(v / 2) * 2)


def text_layout(p: BannerPlacement, frame_w: int = PLAY_W) -> tuple[int, list[str]]:
    """Кегль и строки текстовой плашки в координатах ``frame_w``."""
    scale = frame_w / PLAY_W
    size = TEXT_SIZES[p.style.size] * scale
    inner = max(p.width * frame_w - 2 * TEXT_PADDING * scale, size)
    chars = max(4, int(inner / (size * CHAR_WIDTH)))
    return round(size), wrap_lines(escape_ass(p.text or ""), chars)


def _box(cx: float, cy: float, w: float, h: float, fw: int, fh: int) -> Rect:
    w, h = min(w, fw), min(h, fh)
    x0 = min(max(cx - w / 2, 0.0), fw - w)
    y0 = min(max(cy - h / 2, 0.0), fh - h)
    return Rect(x0, y0, x0 + w, y0 + h)


def rect(
    p: BannerPlacement,
    image_wh: tuple[int, int] | None = None,
    frame: tuple[int, int] = (PLAY_W, PLAY_H),
) -> Rect:
    """Прямоугольник баннера в пикселях кадра ``frame`` (целиком внутри кадра)."""
    fw, fh = frame
    w = p.width * fw
    if p.kind == BannerKind.IMAGE:
        iw, ih = image_wh or (1, 1)
        h = w * ih / iw
        if h > fh:  # высокая картинка: вписываем по высоте
            w, h = fh * iw / ih, float(fh)
    else:
        # Фон плашки облегает текст, поэтому прямоугольник по самой длинной строке.
        size, lines = text_layout(p, fw)
        pad = 2 * TEXT_PADDING * fw / PLAY_W
        longest = max((len(line) for line in lines), default=1)
        w = min(w, longest * size * CHAR_WIDTH + pad)
        h = len(lines) * size * LINE_HEIGHT + pad
    return _box(p.x * fw, p.y * fh, w, h, fw, fh)


def subtitles_zone() -> Rect:
    """Две строки субтитров над подписью Instagram (core/subtitles.py)."""
    bottom = PLAY_H - SUB_MARGIN_V
    return Rect(
        SUB_MARGIN_H, bottom - 2 * SUB_FONT_SIZE * LINE_HEIGHT, PLAY_W - SUB_MARGIN_H, bottom
    )


def hook_zone(hook: str, style: CoverStyle) -> Rect | None:
    """Где стоит заголовок по стилю шаблона; пустой заголовок → ``None``."""
    if not hook.strip():
        return None
    size, lines = hook_layout(" ".join(hook.split()), style)
    h = len(lines) * size * LINE_HEIGHT
    if style.position == HookPosition.TOP:
        y0 = float(HOOK_MARGIN_V)
    elif style.position == HookPosition.CENTER:
        y0 = (PLAY_H - h) / 2
    else:
        y0 = PLAY_H - HOOK_MARGIN_ABOVE_SUBS - h
    return Rect(HOOK_MARGIN_H, y0, PLAY_W - HOOK_MARGIN_H, y0 + h)


def _times_meet(p: BannerPlacement, a: float, b: float) -> bool:
    if p.start_s is None or p.end_s is None:
        return True
    return p.start_s < b and a < p.end_s


def overlaps(
    placements: Sequence[BannerPlacement],
    *,
    hook: str = "",
    style: CoverStyle | None = None,
    subtitles: bool = True,
    images: dict[str, tuple[int, int]] | None = None,
) -> list[str]:
    """Предупреждения о перекрытии заголовка и субтитров (FR-053); сохранить всё равно можно."""
    style = style or CoverStyle()
    hz = hook_zone(hook, style)
    sz = subtitles_zone() if subtitles else None
    out: list[str] = []
    for n, p in enumerate(placements, start=1):
        r = rect(p, (images or {}).get(p.image or ""))
        if hz is not None and _times_meet(p, 0.0, style.duration_s) and r.intersects(hz):
            out.append(f"Баннер {n} закрывает заголовок")
        if sz is not None and r.intersects(sz):
            out.append(f"Баннер {n} закрывает субтитры")
    return out


def validate(placements: Sequence[BannerPlacement], duration_s: float) -> None:
    """Не больше 5 баннеров, отрезок внутри Reel (T043)."""
    if len(placements) > MAX_BANNERS_PER_REEL:
        raise BannerError(f"На Reel не больше {MAX_BANNERS_PER_REEL} баннеров")
    for n, p in enumerate(placements, start=1):
        if p.start_s is None or p.end_s is None:
            continue
        if p.end_s > duration_s + 0.05:
            raise BannerError(
                f"Баннер {n}: показ до {p.end_s:.1f} с, а Reel длится {duration_s:.1f} с"
            )


# --- прожиг ---------------------------------------------------------------------------


def overlays(
    placements: Iterable[BannerPlacement],
    data_dir: Path,
    frame: tuple[int, int],
    duration_s: float | None = None,
) -> list[Overlay]:
    """Картинки для ffmpeg. Отрезок обрезается по длине Reel; пустой отрезок пропускается."""
    out: list[Overlay] = []
    for p in placements:
        if p.kind != BannerKind.IMAGE or not p.image:
            continue
        path = data_dir / p.image
        r = rect(p, image_size(path), frame)
        start, end = p.start_s, p.end_s
        if duration_s is not None and end is not None and start is not None:
            end = min(end, duration_s)
            if end <= start:
                continue
        w, h = _even(r.w), _even(r.h)
        x = min(max(0, round(r.x0)), frame[0] - w)
        y = min(max(0, round(r.y0)), frame[1] - h)
        out.append(Overlay(path, x, y, w, h, start, end))
    return out


def overlay_graph(first_input: int, items: Sequence[Overlay], src: str = "0:v") -> tuple[str, str]:
    """Цепочка ``overlay`` для ``-filter_complex``: (граф, метка выхода).

    Картинки подаются входами ffmpeg начиная с ``first_input``; однокадровый PNG
    повторяется до конца ролика (``eof_action=repeat`` по умолчанию).
    """
    parts: list[str] = []
    cur = src
    for i, o in enumerate(items):
        k = first_input + i
        parts.append(f"[{k}:v]format=rgba,scale={o.w}:{o.h}[bn{i}]")
        nxt = f"bo{i}"
        parts.append(f"[{cur}][bn{i}]overlay=x={o.x}:y={o.y}:format=auto{o.enable()}[{nxt}]")
        cur = nxt
    return ";".join(parts), cur


def _style_line(n: int, p: BannerPlacement, font_family: str) -> str:
    size, _lines = text_layout(p)
    text = ass_color(p.style.text_color)
    back = ass_color(p.style.backdrop_color, p.style.backdrop_opacity)
    return (
        f"Style: {STYLE_PREFIX}{n},{font_family},{size},{text},{text},{back},{back},"
        f"-1,0,0,0,100,100,0,0,3,{TEXT_PADDING},0,5,0,0,0,1"
    )


def strip_banners(ass: str) -> str:
    """ASS без стилей и событий баннеров (для предпросмотра поверх готового ASS)."""
    keep = [
        line
        for line in ass.splitlines()
        if not line.startswith(f"Style: {STYLE_PREFIX}")
        and not (line.startswith("Dialogue:") and f",{STYLE_PREFIX}" in line.split(",,", 1)[0])
    ]
    return "\n".join(keep) + "\n"


def add_to_ass(
    ass: str, placements: Sequence[BannerPlacement], font_family: str, duration_s: float
) -> str:
    """Добавляет текстовые плашки в ASS Reel: свой стиль и событие на отрезок баннера."""
    texts = [(n, p) for n, p in enumerate(placements, start=1) if p.kind == BannerKind.TEXT]
    if not texts:
        return ass
    styles = [_style_line(n, p, font_family) for n, p in texts]
    events: list[str] = []
    for n, p in texts:
        r = rect(p)
        _size, lines = text_layout(p)
        start = p.start_s if p.start_s is not None else 0.0
        end = p.end_s if p.end_s is not None else duration_s + 1.0
        cx, cy = round((r.x0 + r.x1) / 2), round((r.y0 + r.y1) / 2)
        body = r"\N".join(lines)
        events.append(
            f"Dialogue: 2,{ass_time(start)},{ass_time(end)},{STYLE_PREFIX}{n},,0,0,0,,"
            f"{{\\an5\\pos({cx},{cy})\\q2}}{body}"
        )
    out = ass.rstrip("\n").splitlines()
    # Стили баннеров идут сразу за последним стилем, события в конец файла.
    last_style = max(i for i, line in enumerate(out) if line.startswith("Style: "))
    out[last_style + 1 : last_style + 1] = styles
    out.extend(events)
    return "\n".join(out) + "\n"


def fingerprint_part(placements: Sequence[BannerPlacement]) -> str:
    """Строка для отпечатка Reel: пусто без баннеров, чтобы другие Reels не пересобирались."""
    if not placements:
        return ""
    return "banners:" + ";".join(p.model_dump_json(exclude={"banner_id"}) for p in placements)


__all__ = [
    "BannerError",
    "Overlay",
    "Rect",
    "add_to_ass",
    "check_png",
    "fingerprint_part",
    "hook_zone",
    "image_size",
    "overlaps",
    "overlay_graph",
    "overlays",
    "png_size",
    "rect",
    "strip_banners",
    "subtitles_zone",
    "text_layout",
    "validate",
]
