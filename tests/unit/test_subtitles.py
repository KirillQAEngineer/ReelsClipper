"""T013: субтитры по 2–4 слова и ASS-файл (research.md R4 фичи 002)."""

from __future__ import annotations

from reelsclipper.core.subtitles import (
    HOOK_END_S,
    LINE_CHARS,
    Chunk,
    ass_time,
    build_ass,
    chunk_words,
    clip_words,
    escape_ass,
    wrap_lines,
)
from reelsclipper.models import Word


def _w(start: float, end: float, word: str) -> Word:
    return Word(start=start, end=end, word=word, prob=0.9)


def _even(text: str, start: float = 0.0, step: float = 0.3) -> list[Word]:
    return [
        _w(start + i * step, start + i * step + step - 0.05, t) for i, t in enumerate(text.split())
    ]


def test_clip_words_shift_and_bounds() -> None:
    words = [
        _w(9.0, 9.4, "до"),
        _w(10.1, 10.4, "раз"),
        _w(39.8, 40.3, "край"),
        _w(41, 41.2, "после"),
    ]
    out = clip_words(words, 10.0, 40.0)
    assert [w.word for w in out] == ["раз"]
    assert abs(out[0].start - 0.1) < 1e-6
    out = clip_words([_w(39.7, 39.9, "внутри"), _w(39.9, 40.4, "граница")], 10.0, 40.0)
    assert [w.word for w in out] == ["внутри"]


def test_chunks_are_two_to_four_words() -> None:
    words = _even("почему большинство людей бросает спорт уже через месяц после начала")
    chunks = chunk_words(words)
    assert all(2 <= len(c.words) <= 4 for c in chunks)
    assert " ".join(" ".join(c.words) for c in chunks) == " ".join(w.word for w in words)


def test_break_on_pause_and_sentence_end() -> None:
    words = [*_even("это правда"), *_even("Нет. Совсем нет", start=1.5)]
    chunks = chunk_words(words)
    assert chunks[0].words == ("это", "правда")  # пауза 0,95 с
    assert chunks[1].words == ("Нет.",)  # конец предложения, слить нельзя
    assert chunks[2].words == ("Совсем", "нет")


def test_four_plus_one_rebalanced() -> None:
    chunks = chunk_words(_even("раз два три четыре пять"))
    assert [len(c.words) for c in chunks] == [3, 2]


def test_hold_until_next_but_not_longer_than_limit() -> None:
    words = [*_even("первый фрагмент"), *_even("второй фрагмент", start=1.2)]
    first, second = chunk_words(words)
    assert first.end == second.start  # держится до следующего
    lonely = chunk_words(_even("одинокий фрагмент"), clip_len=30)
    assert abs(lonely[0].end - (0.55 + 1.5)) < 1e-6
    capped = chunk_words(_even("в самом конце", start=29.0), clip_len=30)
    assert capped[-1].end <= 30


def test_empty_transcript() -> None:
    assert chunk_words([]) == []


def test_wrap_and_escape() -> None:
    assert wrap_lines("очень длинная фраза для переноса", LINE_CHARS) == [
        "очень длинная",
        "фраза для переноса",
    ]
    assert escape_ass(r"a{\b1}c\Nd") == "a(/b1)c/Nd"
    assert ass_time(3723.456) == "1:02:03.46"
    assert ass_time(0) == "0:00:00.00"


def test_build_ass_styles_and_events() -> None:
    chunks = [Chunk(0.5, 1.8, ("Привет,", "мир")), Chunk(2.0, 3.0, ("hello", "world"))]
    ass = build_ass(chunks, "Главная ошибка {новичков}", "Montserrat ExtraBold")
    assert "PlayResX: 1080" in ass and "PlayResY: 1920" in ass
    assert "Style: Sub,Montserrat ExtraBold,78," in ass
    assert "Style: Hook,Montserrat ExtraBold,96," in ass
    hook_line = next(ln for ln in ass.splitlines() if ",Hook," in ln)
    assert hook_line.startswith(f"Dialogue: 1,0:00:00.00,{ass_time(HOOK_END_S)},Hook")
    assert r"{\fad(0,200)}" in hook_line and "(новичков)" in hook_line
    subs = [ln for ln in ass.splitlines() if ",Sub," in ln]
    assert subs[0].endswith(",Привет, мир") or subs[0].endswith(",Привет,\\Nмир")
    assert "0:00:02.00,0:00:03.00,Sub" in subs[1]


def test_three_lines_get_smaller_font() -> None:
    long = Chunk(
        0, 1, ("сверхдлиннословие", "антиконституционно", "превысокомногорассмотрительствующий")
    )
    ass = build_ass([long], "Хук", "F")
    assert r"{\fs62}" in ass
