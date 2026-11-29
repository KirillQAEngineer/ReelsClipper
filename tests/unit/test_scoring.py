from __future__ import annotations

import pytest

from reelsclipper.core.scoring import (
    blend,
    confidence,
    heuristic,
    make_reason,
    overlap_ratio,
    shortlist,
)
from reelsclipper.core.windows import Window
from reelsclipper.models import Confidence, LLMVerdict, Signals, Word


def _window(start: float, text: str, *, density: int = 60, has_speech: bool = True) -> Window:
    tokens = text.split()
    dur = 40.0
    step = dur / max(density, 1)
    words = tuple(
        Word(
            start=start + i * step,
            end=start + i * step + step * 0.8,
            word=tokens[i % len(tokens)],
            prob=1,
        )
        for i in range(density if tokens else 0)
    )
    ratio = 0.8 if has_speech else 0.0
    return Window(start, start + dur, text, words, ratio, has_speech)


QUIET = Signals(loudness=[0.0] * 400, speech_ratio=0.5)


def test_score_range_and_reasons() -> None:
    w = _window(0, "Ты знаешь почему? Это невероятно! [смех] ха-ха. Вот и всё.")
    loud = [0.0] * 40 + [3.0] * 40 + [0.0] * 320
    sig = Signals(loudness=loud, scene_cuts=[5, 15, 25, 35], speech_ratio=0.8)
    r = heuristic(w, sig)
    assert 0 <= r.score <= 100
    assert r.score >= 70
    assert r.hook and r.complete
    reasons = r.reasons
    assert "Цепляющее начало" in reasons and "Законченная мысль" in reasons
    assert "Смех" in reasons and "Всплеск громкости" in reasons


def test_dull_window_scores_low() -> None:
    w = _window(0, "", density=0, has_speech=False)
    r = heuristic(w, QUIET)
    assert r.score < 20
    assert not r.hook and not r.complete
    assert make_reason(r) == "Ровный фрагмент без ярких признаков"


def test_hook_only_in_first_three_seconds() -> None:
    late = _window(0, "обычно " * 10 + "почему?")
    early = _window(0, "Почему так? " + "обычно " * 10)
    assert heuristic(early, QUIET).hook
    assert not heuristic(late, QUIET).hook


def test_number_is_hook() -> None:
    assert heuristic(_window(0, "Три 3 способа заработать"), QUIET).hook


def test_motion_counts_for_silent_windows() -> None:
    sig = Signals(loudness=[0.0] * 400, motion=[30.0] * 400, speech_ratio=0.0)
    w = _window(0, "", density=0, has_speech=False)
    assert "Много движения в кадре" in heuristic(w, sig).reasons


def test_blend() -> None:
    assert blend(50, 90) == round(0.6 * 90 + 0.4 * 50)
    assert blend(73, None) == 73


@pytest.mark.parametrize(
    ("score", "has_llm", "low_speech", "expected"),
    [
        (80, True, False, Confidence.HIGH),
        (50, True, False, Confidence.MEDIUM),
        (80, False, False, Confidence.MEDIUM),
        (50, False, False, Confidence.LOW),
        (39, True, False, Confidence.LOW),
        (95, True, True, Confidence.LOW),
    ],
)
def test_confidence(score: int, has_llm: bool, low_speech: bool, expected: Confidence) -> None:
    assert confidence(score, has_llm=has_llm, low_speech=low_speech) == expected


def test_reason_combines_llm_and_heuristics() -> None:
    r = heuristic(_window(0, "Ты не поверишь! Конец."), QUIET)
    llm = LLMVerdict(score=90, reason="Неожиданная развязка.", hook=True, complete=True)
    reason = make_reason(r, llm)
    assert reason.startswith("Неожиданная развязка; ")
    assert len(reason) <= 200
    assert make_reason(r).split(";")[0] in r.reasons


def test_overlap_ratio() -> None:
    a = Window(0, 40)
    assert overlap_ratio(a, Window(20, 60)) == 0.5
    assert overlap_ratio(a, Window(50, 90)) == 0.0


def test_shortlist_limits_and_overlap() -> None:
    windows = [Window(i * 5.0, i * 5.0 + 40) for i in range(200)]
    scored = [(w, heuristic(w, QUIET)) for w in windows]
    short = shortlist(scored, n_clips=5)
    assert len(short) <= 15
    for i, (a, _) in enumerate(short):
        for b, _ in short[i + 1 :]:
            assert overlap_ratio(a, b) <= 0.5
    many = shortlist(scored, n_clips=10)
    assert len(many) <= 30
