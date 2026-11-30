"""Выбор моментов без пересечений (FR-006, FR-009, research.md R6)."""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass, replace

from reelsclipper.core.windows import PAD_AFTER, Window, speech_coverage
from reelsclipper.models import MAX_CLIPS, MIN_CLIPS, Confidence, MomentCandidate

MIN_GAP_S = 1.0


@dataclass(frozen=True)
class Scored:
    """Окно с итоговой оценкой, готовое к выбору."""

    window: Window
    score: int
    heuristic_score: int
    llm_score: int | None
    reason: str
    confidence: Confidence

    @property
    def start(self) -> float:
        return self.window.start

    @property
    def end(self) -> float:
        return self.window.end


class NotEnoughMoments(RuntimeError):
    pass


def _fits(item: Scored, chosen: list[Scored], gap: float) -> bool:
    return all(item.end + gap <= c.start or c.end + gap <= item.start for c in chosen)


def _greedy(pool: list[Scored], k: int, gap: float, chosen: list[Scored]) -> list[Scored]:
    for item in sorted(pool, key=lambda s: (-s.score, s.start)):
        if len(chosen) >= k:
            break
        if _fits(item, chosen, gap):
            chosen.append(item)
    return chosen


def _shortened(item: Scored, min_s: float) -> Scored:
    """Укорачивание окна к ``min_s`` по концу слова (FR-010); без речи ровно ``min_s``."""
    w = item.window
    if w.duration <= min_s:
        return item
    if w.has_speech and w.words:
        idx = next((i for i, x in enumerate(w.words) if x.end + PAD_AFTER - w.start >= min_s), None)
        if idx is None:
            return item
        new_end = w.words[idx].end + PAD_AFTER
        if idx + 1 < len(w.words):
            new_end = min(new_end, w.words[idx + 1].start)
        new_end = min(new_end, w.end)
        if new_end - w.start < min_s:
            return item
        words = w.words[: idx + 1]
        text = " ".join(x.word.strip() for x in words)
    else:
        new_end = w.start + min_s
        words = tuple(x for x in w.words if x.end <= new_end)
        text = " ".join(x.word.strip() for x in words)
    nw = replace(
        w,
        end=new_end,
        words=words,
        text=text,
        speech_ratio=speech_coverage(words, w.start, new_end),
    )
    return replace(item, window=nw)


def select_non_overlapping(
    pool: list[Scored],
    k: int,
    min_s: float,
    gap: float = MIN_GAP_S,
) -> list[Scored]:
    """Жадно по оценке (при равенстве раньше в ролике), зазор ≥ ``gap``.

    Если непересекающихся окон меньше ``k``, все окна укорачиваются к ``min_s`` и выбор
    повторяется.
    """
    chosen = _greedy(pool, k, gap, [])
    if len(chosen) < k:
        shortened = [_shortened(s, min_s) for s in pool]
        short = _greedy(shortened, k, gap, [])
        if len(short) < k:
            # Жадный выбор оставляет дыры: ровно k окон с максимальной суммой оценок.
            packed = _best_k(shortened, k, gap)
            short = packed if len(packed) > len(short) else short
        if len(short) > len(chosen):
            chosen = short
    return chosen


def select_preferring(
    preferred: list[Scored],
    rest: list[Scored],
    k: int,
    min_s: float,
    gap: float = MIN_GAP_S,
) -> list[Scored]:
    """Сначала окна из ``preferred`` (оценённые LLM), остальные только на свободные места.

    Без этого окно без оценки LLM с чистой эвристикой обгоняет соседнее оценённое окно,
    и оценка LLM до выбора не доходит. Если вместе всё равно меньше ``k``, выбор по всем.
    """
    if not preferred:
        return select_non_overlapping(rest, k, min_s, gap)
    chosen = select_non_overlapping(preferred, k, min_s, gap)
    if len(chosen) < k:
        chosen = _greedy(rest, k, gap, list(chosen))
    if len(chosen) < k:
        fallback = select_non_overlapping(preferred + rest, k, min_s, gap)
        if len(fallback) > len(chosen):
            chosen = fallback
    return chosen


def _best_k(pool: list[Scored], k: int, gap: float) -> list[Scored]:
    """Динамика по окнам, отсортированным по концу: до k непересекающихся окон.

    Сначала максимум окон (не больше k), затем максимум суммы оценок.
    """
    items = sorted(pool, key=lambda s: (s.end, s.start))
    ends = [s.end for s in items]
    neg = (-1, -1.0)
    # best[i][c] = (число окон, сумма) среди первых i окон, ровно c выбранных
    best = [[(0, 0.0)] + [neg] * k]
    choice: list[list[bool]] = [[False] * (k + 1)]
    for i, item in enumerate(items, start=1):
        prev = bisect_right(ends, item.start - gap, 0, i - 1)
        row, took = list(best[i - 1]), [False] * (k + 1)
        for c in range(1, k + 1):
            base = best[prev][c - 1]
            if base == neg:
                continue
            cand = (c, base[1] + item.score)
            if cand > row[c]:
                row[c], took[c] = cand, True
        best.append(row)
        choice.append(took)
    c = max(range(k + 1), key=lambda j: best[-1][j])
    result: list[Scored] = []
    i = len(items)
    while c > 0 and i > 0:
        if choice[i][c]:
            item = items[i - 1]
            result.append(item)
            i = bisect_right(ends, item.start - gap, 0, i - 1)
            c -= 1
        else:
            i -= 1
    return sorted(result, key=lambda s: (-s.score, s.start))


def to_candidates(
    chosen: list[Scored], n_clips: int, context: dict[str, object] | None = None
) -> list[MomentCandidate]:
    """Ранги по убыванию оценки, ``id = c<rank>``, ``selected`` у лучших N."""
    if len(chosen) < n_clips:
        raise NotEnoughMoments(
            f"Нашлось только {len(chosen)} непересекающихся моментов, нужно {n_clips}"
        )
    ordered = sorted(chosen, key=lambda s: (-s.score, s.start))
    return [
        MomentCandidate.model_validate(
            {
                "rank": rank,
                "id": f"c{rank}",
                "start_s": round(s.start, 3),
                "end_s": round(s.end, 3),
                "score": s.score,
                "heuristic_score": s.heuristic_score,
                "llm_score": s.llm_score,
                "reason": s.reason,
                "text": s.window.text,
                "confidence": s.confidence,
                "selected": rank <= n_clips,
            },
            context=context,
        )
        for rank, s in enumerate(ordered, start=1)
    ]


# --- Выбор владельца (US2, FR-012) ----------------------------------------------------


class SelectionError(ValueError):
    """Неверный выбор; ``str(exc)`` это фраза для владельца (код выхода 2)."""


def parse_selection(text: str, k: int) -> list[int]:
    """``"1,3,5-8"`` → ``[1, 3, 5, 6, 7, 8]``; номера из колонки № (rank 1..k)."""
    ranks: list[int] = []
    for token in text.replace(";", ",").replace(" ", ",").split(","):
        token = token.strip()
        if not token:
            continue
        lo_s, sep, hi_s = token.partition("-")
        if not lo_s.isdigit() or (sep and not hi_s.isdigit()):
            raise SelectionError(f"Не понял выбор «{token}». Пример: 1,3,5-8")
        lo, hi = int(lo_s), int(hi_s) if sep else int(lo_s)
        if lo > hi:
            raise SelectionError(f"Диапазон «{token}» задан наоборот. Пример: 5-8")
        for n in range(lo, hi + 1):
            if not 1 <= n <= k:
                raise SelectionError(f"Нет кандидата с номером {n}, есть 1–{k}")
            if n not in ranks:
                ranks.append(n)
    return sorted(ranks)


def check_count(count: int) -> None:
    if not MIN_CLIPS <= count <= MAX_CLIPS:
        raise SelectionError(
            f"Нужно выбрать от {MIN_CLIPS} до {MAX_CLIPS} клипов, выбрано: {count}"
        )


def apply_selection(
    candidates: list[MomentCandidate], ranks: list[int] | None, n_clips: int
) -> list[MomentCandidate]:
    """Отмечает выбранные номера; ``None`` или пусто = лучшие N (US2-4). 5 ≤ выбрано ≤ 10."""
    chosen = set(ranks) if ranks else {c.rank for c in candidates if c.rank <= n_clips}
    check_count(len(chosen))
    known = {c.rank for c in candidates}
    missing = sorted(chosen - known)
    if missing:
        raise SelectionError(f"Нет кандидата с номером {missing[0]}")
    return [c.model_copy(update={"selected": c.rank in chosen}) for c in candidates]
