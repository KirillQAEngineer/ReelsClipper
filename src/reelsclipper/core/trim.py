"""Границы Reel при обрезке владельцем (фича 005, US2, research.md R2–R4).

Чистые функции без файлов: прилипание к границе фразы, проверка границ по исходнику и
лимитам Reels, сдвиг момента обложки.
"""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Literal

from reelsclipper.core.windows import PAD_AFTER, PAD_BEFORE
from reelsclipper.models import REEL_MAX_S, REEL_MIN_S, Word

MIN_PAUSE_S = 0.25
Edge = Literal["start", "end"]


class TrimError(ValueError):
    """Отрезок нельзя сохранить: длина вне лимитов Reels или пустые границы."""


@dataclass(frozen=True)
class Bounds:
    start_s: float
    end_s: float
    warnings: list[str] = field(default_factory=list)

    @property
    def duration_s(self) -> float:
        return self.end_s - self.start_s


def phrase_edges(words: Sequence[Word]) -> tuple[list[float], list[float]]:
    """Возможные начала и концы фраз: стыки слов с паузой ≥ 0,25 с.

    Начало фразы чуть раньше первого слова, конец чуть позже последнего, но без захода
    в соседнее слово (как у окон-кандидатов, ``windows.py``).
    """
    ws = sorted(words, key=lambda w: w.start)
    starts: list[float] = []
    ends: list[float] = []
    for i, w in enumerate(ws):
        prev = ws[i - 1] if i else None
        nxt = ws[i + 1] if i + 1 < len(ws) else None
        if prev is None or w.start - prev.end >= MIN_PAUSE_S:
            floor = prev.end if prev is not None else 0.0
            starts.append(round(max(floor, w.start - PAD_BEFORE, 0.0), 3))
        if nxt is None or nxt.start - w.end >= MIN_PAUSE_S:
            ceil = nxt.start if nxt is not None else w.end + PAD_AFTER
            ends.append(round(min(ceil, w.end + PAD_AFTER), 3))
    return starts, ends


def _in_pause(ws: Sequence[Word], t: float) -> bool:
    """``t`` не внутри слова и не в короткой щели между словами одной фразы."""
    starts = [w.start for w in ws]
    i = bisect_right(starts, t) - 1
    if i < 0:
        return True  # до первого слова
    if t < ws[i].end:
        return False  # внутри слова
    if i + 1 >= len(ws):
        return True  # после последнего слова
    return ws[i + 1].start - ws[i].end >= MIN_PAUSE_S


def snap_to_phrase(words: Sequence[Word], t: float, edge: Edge) -> float:
    """Граница ``t`` к ближайшей границе фразы (FR-011); в паузе остаётся как есть."""
    ws = sorted(words, key=lambda w: w.start)
    if not ws or _in_pause(ws, t):
        return t
    starts, ends = phrase_edges(ws)
    points = starts if edge == "start" else ends
    return min(points, key=lambda p: (abs(p - t), p)) if points else t


def check_bounds(
    start_s: float,
    end_s: float,
    source_s: float,
    *,
    auto_min_s: float = 30.0,
    auto_max_s: float = 60.0,
) -> Bounds:
    """Упор в начало и конец исходника, лимиты Reels 3 с – 15 мин (R3).

    Выход за длину автонарезки (30–60 с) не ошибка, а предупреждение.
    """
    warnings: list[str] = []
    start, end = float(start_s), float(end_s)
    if start < 0:
        start = 0.0
        warnings.append("Начало упёрлось в начало ролика: раньше сдвинуть нельзя")
    if end > source_s:
        end = float(source_s)
        warnings.append("Конец упёрся в конец ролика: дальше сдвинуть нельзя")
    length = end - start
    if length <= 0:
        raise TrimError("Конец Reel должен быть позже начала")
    if not REEL_MIN_S <= length <= REEL_MAX_S:
        raise TrimError(
            f"Длина {length:.1f} с: Instagram принимает Reels от {REEL_MIN_S:g} с до "
            f"{REEL_MAX_S / 60:g} мин"
        )
    if not auto_min_s <= length <= auto_max_s:
        warnings.append(
            f"Длина {length:.1f} с вне обычных {auto_min_s:g}–{auto_max_s:g} с: "
            "Reel можно сохранить, но короткие и длинные смотрят хуже"
        )
    return Bounds(round(start, 3), round(end, 3), warnings)


def resolve(
    words: Sequence[Word],
    start_s: float,
    end_s: float,
    source_s: float,
    *,
    snap: bool = True,
    auto_min_s: float = 30.0,
    auto_max_s: float = 60.0,
) -> Bounds:
    """Итоговые границы: прилипание (если ``snap``), потом проверка (R2 шаг 1)."""
    start, end = start_s, end_s
    if snap:
        start = snap_to_phrase(words, start, "start")
        end = snap_to_phrase(words, end, "end")
    return check_bounds(start, end, source_s, auto_min_s=auto_min_s, auto_max_s=auto_max_s)


def shift_cover(
    cover_at_s: float | None, old_start_s: float, new_start_s: float, new_duration_s: float
) -> float | None:
    """Момент обложки остаётся на том же кадре исходника и обрезается в пределы Reel."""
    if cover_at_s is None:
        return None
    moved = cover_at_s + (old_start_s - new_start_s)
    return round(min(max(moved, 0.0), max(0.0, new_duration_s - 0.1)), 3)


__all__ = [
    "Bounds",
    "TrimError",
    "check_bounds",
    "phrase_edges",
    "resolve",
    "shift_cover",
    "snap_to_phrase",
]
