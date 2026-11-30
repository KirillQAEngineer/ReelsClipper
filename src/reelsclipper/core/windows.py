"""Окна-кандидаты 30–60 с (FR-008, FR-010, research.md R4).

Окна с речью строятся только по границам слов: начало = начало первого слова минус
0,15 с, конец = конец последнего слова плюс 0,25 с, но без захода в соседнее слово.
Перебираются все стартовые фразы. Окна без речи режутся по паузам громкости и сменам
сцен и помечаются низкой уверенностью.
"""

from __future__ import annotations

import re
from bisect import bisect_left, bisect_right
from dataclasses import dataclass, field

from reelsclipper.models import Signals, Transcript, Word

PAD_BEFORE = 0.15
PAD_AFTER = 0.25
LOW_SPEECH_RATIO = 0.2
# Фраза длиннее этого делится по знакам препинания, чтобы окна не были слишком грубыми.
MAX_PHRASE_S = 15.0
_SENTENCE_END = re.compile(r"[.!?…]+[\"»)]*$")


@dataclass(frozen=True)
class Phrase:
    words: tuple[Word, ...]

    @property
    def start(self) -> float:
        return self.words[0].start

    @property
    def end(self) -> float:
        return self.words[-1].end

    @property
    def text(self) -> str:
        return " ".join(w.word.strip() for w in self.words).strip()


@dataclass(frozen=True)
class Window:
    start: float
    end: float
    text: str = ""
    words: tuple[Word, ...] = field(default=(), repr=False)
    speech_ratio: float = 0.0
    has_speech: bool = True

    @property
    def duration(self) -> float:
        return self.end - self.start

    @property
    def low_speech(self) -> bool:
        return not self.has_speech or self.speech_ratio < LOW_SPEECH_RATIO


def _segment_words(transcript: Transcript) -> list[list[Word]]:
    groups: list[list[Word]] = []
    for seg in transcript.segments:
        words = [w for w in seg.words if w.word.strip()]
        if not words and seg.text.strip():
            words = [Word(start=seg.start, end=seg.end, word=seg.text.strip(), prob=1.0)]
        if words:
            groups.append(words)
    return groups


def split_phrases(transcript: Transcript, max_phrase_s: float = MAX_PHRASE_S) -> list[Phrase]:
    """Фразы из сегментов Whisper; длинные сегменты делятся по концу предложения."""
    phrases: list[Phrase] = []
    for words in _segment_words(transcript):
        if words[-1].end - words[0].start <= max_phrase_s:
            phrases.append(Phrase(tuple(words)))
            continue
        chunk: list[Word] = []
        for w in words:
            chunk.append(w)
            too_long = chunk[-1].end - chunk[0].start >= max_phrase_s
            if _SENTENCE_END.search(w.word.strip()) or too_long:
                phrases.append(Phrase(tuple(chunk)))
                chunk = []
        if chunk:
            phrases.append(Phrase(tuple(chunk)))
    phrases.sort(key=lambda p: p.start)
    return phrases


def speech_coverage(words: tuple[Word, ...] | list[Word], start: float, end: float) -> float:
    """Доля времени окна, занятая словами."""
    if end <= start:
        return 0.0
    covered = 0.0
    for w in words:
        lo, hi = max(w.start, start), min(w.end, end)
        if hi > lo:
            covered += hi - lo
    return min(1.0, covered / (end - start))


def build_speech_windows(
    transcript: Transcript,
    duration_s: float,
    min_s: float,
    max_s: float,
) -> list[Window]:
    """Все окна, начинающиеся с фразы и заканчивающиеся на конце фразы, длиной min_s..max_s."""
    phrases = split_phrases(transcript)
    all_words = [w for p in phrases for w in p.words]
    windows: list[Window] = []
    word_index = 0
    for i, first in enumerate(phrases):
        prev_end = all_words[word_index - 1].end if word_index > 0 else 0.0
        start = max(0.0, prev_end, first.start - PAD_BEFORE)
        next_word_idx = word_index
        for j in range(i, len(phrases)):
            last = phrases[j]
            next_word_idx += len(last.words)
            next_start = (
                all_words[next_word_idx].start if next_word_idx < len(all_words) else duration_s
            )
            end = min(duration_s, next_start, last.end + PAD_AFTER)
            length = end - start
            if length > max_s:
                break
            if length >= min_s:
                words = tuple(w for p in phrases[i : j + 1] for w in p.words)
                windows.append(
                    Window(
                        start=start,
                        end=end,
                        text=" ".join(p.text for p in phrases[i : j + 1]),
                        words=words,
                        speech_ratio=speech_coverage(words, start, end),
                    )
                )
        word_index += len(first.words)
    return windows


def pause_points(signals: Signals, threshold_z: float = -0.8) -> list[float]:
    """Середины тихих участков громкости (z-оценка ниже порога)."""
    points: list[float] = []
    run_start: int | None = None
    values = [*signals.loudness, float("inf")]
    for idx, z in enumerate(values):
        if z < threshold_z and run_start is None:
            run_start = idx
        elif z >= threshold_z and run_start is not None:
            points.append((run_start + idx) / 2 * signals.window_s)
            run_start = None
    return points


def build_silent_windows(
    signals: Signals,
    duration_s: float,
    min_s: float,
    max_s: float,
    transcript_words: list[Word] | None = None,
) -> list[Window]:
    """Окна по паузам, сменам сцен и сетке min_s/2; без подходящей границы окно max_s."""
    if duration_s < min_s:
        return []
    # Сетка с шагом min_s/2 закрывает ролики без пауз и смен сцен.
    step = min_s / 2
    grid = [i * step for i in range(int(duration_s / step) + 1)]
    bounds = sorted({0.0, duration_s, *signals.scene_cuts, *pause_points(signals), *grid})
    words = transcript_words or []
    # Граница не должна резать слово (FR-010).
    bounds = [
        b for b in bounds if 0.0 <= b <= duration_s and not any(w.start < b < w.end for w in words)
    ]
    windows: list[Window] = []
    seen: set[tuple[float, float]] = set()
    for start in bounds:
        if start + min_s > duration_s:
            break
        lo = bisect_left(bounds, start + min_s)
        hi = bisect_right(bounds, start + max_s)
        ends = bounds[lo:hi]
        if not ends:
            fallback = min(duration_s, start + max_s)
            if any(w.start < fallback < w.end for w in words):
                continue
            ends = [fallback]
        for end in ends:
            key = (round(start, 3), round(end, 3))
            if key in seen or end - start < min_s:
                continue
            seen.add(key)
            inside = tuple(w for w in words if w.start >= start and w.end <= end)
            windows.append(
                Window(
                    start=start,
                    end=end,
                    text=" ".join(w.word.strip() for w in inside),
                    words=inside,
                    speech_ratio=speech_coverage(inside, start, end),
                    has_speech=False,
                )
            )
    return windows


def build_windows(
    transcript: Transcript,
    signals: Signals,
    duration_s: float,
    min_s: float,
    max_s: float,
) -> list[Window]:
    """Окна по фразам плюс окна по паузам/сценам, чтобы закрыть участки без речи.

    Окно по сетке или сцене берётся, только если речи в нём меньше ``LOW_SPEECH_RATIO``:
    иначе оно начинается посреди фразы и вытесняет окна по границам фраз (FR-010).
    """
    speech = build_speech_windows(transcript, duration_s, min_s, max_s)
    words = [w for p in split_phrases(transcript) for w in p.words]
    silent = [
        w
        for w in build_silent_windows(signals, duration_s, min_s, max_s, words)
        if w.speech_ratio < LOW_SPEECH_RATIO
    ]
    return speech + silent
