"""Оценка окон: эвристика с причинами, короткий список для LLM, смешивание (FR-007, R4)."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

from reelsclipper.core.windows import Window
from reelsclipper.models import Confidence, LLMVerdict, Signals

LLM_WEIGHT = 0.6
HEURISTIC_WEIGHT = 0.4
WEAK_SCORE = 40
LLM_SHORTLIST_MAX = 30
HOOK_SECONDS = 3.0
MAX_REASON_LEN = 200

_LAUGH = re.compile(r"\[(смех|laughter|laughs?)\]|\((смех|laughs?|laughter)\)|ха-?ха|haha", re.I)
_HOOK_WORDS = frozenset(
    {
        "ты",
        "вы",
        "смотри",
        "смотрите",
        "представь",
        "представьте",
        "знаешь",
        "знаете",
        "слушай",
        "внимание",
        "you",
        "imagine",
        "look",
        "listen",
        "guess",
        "why",
        "почему",
        "как",
        "секрет",
        "secret",
    }
)
_SENTENCE_END = re.compile(r"[.!?…][\"»)]*$")


@dataclass(frozen=True)
class Feature:
    name: str
    points: float  # вклад 0..weight
    reason: str


@dataclass(frozen=True)
class HeuristicResult:
    score: int
    features: tuple[Feature, ...]
    hook: bool
    complete: bool

    @property
    def reasons(self) -> list[str]:
        ranked = sorted(self.features, key=lambda f: f.points, reverse=True)
        return [f.reason for f in ranked if f.points > 0]


def _slice(values: list[float], window_s: float, start: float, end: float) -> list[float]:
    lo = max(0, int(start / window_s))
    hi = max(lo + 1, math.ceil(end / window_s))
    return values[lo:hi]


def _clip01(x: float) -> float:
    return max(0.0, min(1.0, x))


def _norm(token: str) -> str:
    return re.sub(r"[^\w-]", "", token.lower())


def heuristic(window: Window, signals: Signals) -> HeuristicResult:
    """Эвристика 0–100. Веса признаков в сумме 100, каждый сработавший даёт причину."""
    feats: list[Feature] = []
    loud = _slice(signals.loudness, signals.window_s, window.start, window.end)
    if loud:
        peak = max(loud)
        feats.append(Feature("peak", 15 * _clip01(peak / 2.5), "Всплеск громкости"))
        head = loud[: max(1, len(loud) // 3)]
        rise = max(loud) - (sum(head) / len(head))
        feats.append(Feature("rise", 10 * _clip01(rise / 2.0), "Нарастание эмоций к концу"))

    words = window.words
    duration = max(window.duration, 1e-6)
    density = len(words) / duration
    feats.append(
        Feature("density", 15 * _clip01(density / 2.5) * window.speech_ratio, "Плотная речь")
    )

    text = window.text
    marks = text.count("?") + text.count("!")
    feats.append(Feature("punct", 15 * _clip01(marks / 3), "Вопросы и восклицания"))

    laughs = len(_LAUGH.findall(text))
    feats.append(Feature("laugh", 10 * _clip01(laughs / 2), "Смех"))

    head_words = [w.word for w in words if w.start < window.start + HOOK_SECONDS]
    hook = any(
        "?" in w or any(ch.isdigit() for ch in w) or _norm(w) in _HOOK_WORDS for w in head_words
    )
    feats.append(Feature("hook", 15.0 if hook else 0.0, "Цепляющее начало"))

    cuts = [c for c in signals.scene_cuts if window.start <= c <= window.end]
    feats.append(Feature("cuts", 5 * _clip01(len(cuts) / (duration / 10)), "Динамичный монтаж"))

    motion = _slice(signals.motion, signals.window_s, window.start, window.end)
    if not window.has_speech and motion:
        mean_motion = sum(motion) / len(motion)
        feats.append(Feature("motion", 15 * _clip01(mean_motion / 20), "Много движения в кадре"))

    complete = bool(text.strip()) and bool(_SENTENCE_END.search(text.strip()))
    feats.append(Feature("complete", 15.0 if complete else 0.0, "Законченная мысль"))

    total = sum(f.points for f in feats)
    return HeuristicResult(round(min(100.0, total)), tuple(feats), hook, complete)


def make_reason(heuristic_result: HeuristicResult, llm: LLMVerdict | None = None) -> str:
    """Короткая русская фраза: причина LLM, затем признаки эвристики."""
    parts: list[str] = []
    if llm is not None and llm.reason.strip():
        parts.append(llm.reason.strip().rstrip("."))
    for reason in heuristic_result.reasons:
        if len(parts) >= 3:
            break
        if reason not in parts:
            parts.append(reason)
    if not parts:
        return "Ровный фрагмент без ярких признаков"
    first, *rest = parts
    text = first + ("; " + ", ".join(r[0].lower() + r[1:] for r in rest) if rest else "")
    return text[:MAX_REASON_LEN]


def blend(heuristic_score: int, llm_score: int | None) -> int:
    """``round(0.6·llm + 0.4·heuristic)``; без LLM оценка равна эвристике."""
    if llm_score is None:
        return heuristic_score
    return round(LLM_WEIGHT * llm_score + HEURISTIC_WEIGHT * heuristic_score)


_LEVELS = (Confidence.HIGH, Confidence.MEDIUM, Confidence.LOW)


def confidence(score: int, *, has_llm: bool, low_speech: bool) -> Confidence:
    """high/medium по оценке; без LLM на уровень ниже; мало речи или score < 40 → low."""
    if low_speech or score < WEAK_SCORE:
        return Confidence.LOW
    level = 0 if score >= 60 else 1
    if not has_llm:
        level += 1
    return _LEVELS[min(level, 2)]


def overlap_ratio(a: Window, b: Window) -> float:
    """Доля пересечения от более короткого окна."""
    inter = min(a.end, b.end) - max(a.start, b.start)
    if inter <= 0:
        return 0.0
    return inter / min(a.duration, b.duration)


def shortlist(
    scored: list[tuple[Window, HeuristicResult]], n_clips: int, max_overlap: float = 0.5
) -> list[tuple[Window, HeuristicResult]]:
    """Лучшие по эвристике окна без сильного пересечения, до ``min(3·N, 30)`` штук."""
    limit = min(3 * n_clips, LLM_SHORTLIST_MAX)
    ordered = sorted(scored, key=lambda wr: (-wr[1].score, wr[0].start))
    chosen: list[tuple[Window, HeuristicResult]] = []
    for window, result in ordered:
        if all(overlap_ratio(window, w) <= max_overlap for w, _ in chosen):
            chosen.append((window, result))
            if len(chosen) >= limit:
                break
    return chosen
