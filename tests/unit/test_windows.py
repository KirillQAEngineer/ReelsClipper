from __future__ import annotations

from reelsclipper.core.windows import (
    PAD_AFTER,
    PAD_BEFORE,
    build_silent_windows,
    build_speech_windows,
    build_windows,
    pause_points,
    speech_coverage,
    split_phrases,
)
from reelsclipper.models import Segment, Signals, Transcript, Word
from tests.fakes import phrases_to_transcript


def _regular_transcript(n: int = 20, length: float = 4.0, gap: float = 1.0) -> Transcript:
    phrases = []
    t = 1.0
    for i in range(n):
        phrases.append((t, t + length, f"Фраза номер {i} про дело."))
        t += length + gap
    return phrases_to_transcript(phrases)


def _all_words(tr: Transcript) -> list[Word]:
    return [w for s in tr.segments for w in s.words]


def test_windows_length_and_word_boundaries() -> None:
    tr = _regular_transcript()
    words = _all_words(tr)
    windows = build_speech_windows(tr, duration_s=120, min_s=30, max_s=60)
    assert windows
    for w in windows:
        assert 30 <= w.duration <= 60
        # Окно не режет слово: каждое слово либо целиком внутри, либо целиком снаружи.
        for word in words:
            inside = w.start <= word.start and word.end <= w.end
            outside = word.end <= w.start or word.start >= w.end
            assert inside or outside
        first = next(x for x in words if x.start >= w.start)
        assert w.start >= first.start - PAD_BEFORE - 1e-9
        last = [x for x in words if x.end <= w.end][-1]
        assert w.end <= last.end + PAD_AFTER + 1e-9


def test_every_phrase_is_a_start() -> None:
    tr = _regular_transcript()
    windows = build_speech_windows(tr, duration_s=120, min_s=30, max_s=60)
    starts = {round(s.start - PAD_BEFORE, 3) for s in tr.segments}
    window_starts = {round(w.start, 3) for w in windows}
    # Все фразы, от которых до конца ролика хватает 30 с, начинают хотя бы одно окно.
    eligible = {
        round(s.start - PAD_BEFORE, 3)
        for s in tr.segments
        if s.start - PAD_BEFORE + 30 <= 100 + PAD_AFTER
    }
    assert eligible <= window_starts <= starts


def test_padding_does_not_enter_neighbour_word() -> None:
    # Слова вплотную: отступ 0,15/0,25 с упирается в соседнее слово.
    phrases = [(t, t + 2.0, "раз два") for t in range(0, 80, 2)]
    tr = phrases_to_transcript(phrases)
    words = _all_words(tr)
    for w in build_speech_windows(tr, duration_s=80, min_s=10, max_s=20):
        for word in words:
            assert not (word.start < w.start < word.end)
            assert not (word.start < w.end < word.end)


def test_long_segment_split_by_sentences() -> None:
    words = [
        Word(start=i, end=i + 0.8, word=("конец." if i % 10 == 9 else "слово"), prob=1)
        for i in range(40)
    ]
    tr = Transcript(segments=[Segment(start=0, end=40, text="...", words=words)])
    phrases = split_phrases(tr)
    assert len(phrases) == 4
    assert all(p.end - p.start <= 15 for p in phrases)


def test_segment_without_words_uses_segment_bounds() -> None:
    tr = Transcript(segments=[Segment(start=2, end=40, text="Без слов.")])
    phrases = split_phrases(tr)
    assert phrases[0].start == 2 and phrases[0].end == 40


def test_speech_coverage() -> None:
    words = [Word(start=0, end=5, word="a", prob=1), Word(start=10, end=15, word="b", prob=1)]
    assert speech_coverage(words, 0, 20) == 0.5
    assert speech_coverage(words, 5, 5) == 0.0


def test_silent_windows_on_pauses_and_cuts() -> None:
    loud = [0.5] * 240
    for i in range(60, 64):
        loud[i] = -2.0  # пауза около 31 с
    signals = Signals(loudness=loud, scene_cuts=[65.0, 100.0], speech_ratio=0.0)
    assert pause_points(signals) == [31.0]
    windows = build_silent_windows(signals, duration_s=120, min_s=30, max_s=60)
    assert windows
    assert all(30 <= w.duration <= 60 and not w.has_speech and w.low_speech for w in windows)
    bounds = {0.0, 31.0, 65.0, 100.0, 120.0}
    assert any(round(w.start, 3) in bounds and round(w.end, 3) in bounds for w in windows)


def test_silent_windows_respect_words_and_short_video() -> None:
    signals = Signals(loudness=[0.0] * 40, scene_cuts=[5.0], speech_ratio=0.1)
    words = [Word(start=4.0, end=6.0, word="слово", prob=1)]
    windows = build_silent_windows(signals, 20, 3, 6, words)
    assert all(not (4.0 < w.start < 6.0) and not (4.0 < w.end < 6.0) for w in windows)
    assert build_silent_windows(signals, 2, 3, 6) == []


def test_build_windows_combines() -> None:
    tr = _regular_transcript(n=6)
    signals = Signals(loudness=[0.0] * 200, scene_cuts=[], speech_ratio=0.5)
    all_w = build_windows(tr, signals, duration_s=100, min_s=10, max_s=20)
    assert any(w.has_speech for w in all_w) and any(not w.has_speech for w in all_w)
    empty = build_windows(Transcript(), signals, duration_s=100, min_s=10, max_s=20)
    assert empty and all(w.low_speech for w in empty)


def test_grid_windows_dropped_where_there_is_speech() -> None:
    """На участке с речью нет окон по сетке: они начинались бы посреди фразы (FR-010)."""
    tr = _regular_transcript(n=10)  # речь 1–50 с, дальше тишина до 100 с
    signals = Signals(loudness=[0.0] * 200, scene_cuts=[], speech_ratio=0.5)
    windows = build_windows(tr, signals, duration_s=100, min_s=10, max_s=20)
    silent = [w for w in windows if not w.has_speech]
    assert silent, "тихий хвост ролика должен закрываться окнами без речи"
    assert all(w.speech_ratio < 0.2 for w in silent)
    assert all(w.start >= 40 for w in silent)
