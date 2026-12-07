"""Адаптеры без сети и моделей: ffmpeg на синтетике, разбор ошибок, клиенты-заглушки."""

from __future__ import annotations

import json
import wave
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

from reelsclipper.adapters import faces as faces_mod
from reelsclipper.adapters.downloader import map_download_error, source_key
from reelsclipper.adapters.exiftool import ExifTool
from reelsclipper.adapters.ffmpeg import FFmpeg, FFmpegError, parse_frame_metadata
from reelsclipper.adapters.llm import OllamaLLM
from reelsclipper.adapters.transcriber import WhisperTranscriber, _device
from reelsclipper.config import Settings
from reelsclipper.errors import SourceRejected
from reelsclipper.models import Language
from reelsclipper.stages.analyze import loudness_z, speech_ratio
from reelsclipper.stages.download import check_probe
from tests.conftest import SyntheticVideo
from tests.fakes import phrases_to_transcript

# --- ffmpeg ------------------------------------------------------------------------


def test_parse_frame_metadata() -> None:
    text = "\n".join(
        [
            "frame:0 pts:0 pts_time:0",
            "lavfi.signalstats.YDIF=0.0",
            "frame:1 pts:1 pts_time:0.1",
            "lavfi.signalstats.YDIF=4.0",
            "frame:2 pts:2 pts_time:1.2",
            "lavfi.scd.score=30.1",
            "lavfi.scd.time=1.2",
            "lavfi.signalstats.YDIF=10.0",
        ]
    )
    cuts, motion = parse_frame_metadata(text, 0.5)
    assert cuts == [1.2]
    assert motion == [2.0, 0.0, 10.0]
    assert parse_frame_metadata("", 0.5) == ([], [])


def test_ffmpeg_probe_wav_scenes(tmp_path: Path, landscape_video: SyntheticVideo) -> None:
    ff = FFmpeg()
    assert ff.available() and ff.version()
    info = ff.stream_info(landscape_video.path)
    assert (info.width, info.height) == (320, 240) and info.has_audio
    assert abs(info.fps - 12) < 0.01
    wav = ff.extract_wav(landscape_video.path, tmp_path / "a.wav")
    with wave.open(str(wav)) as wf:
        assert wf.getframerate() == 16000 and wf.getnchannels() == 1
    cuts, motion = ff.scenes_and_motion(landscape_video.path)
    assert isinstance(cuts, list) and len(motion) >= 30


def test_ffmpeg_remux_clean_strips_everything(
    tmp_path: Path, landscape_video: SyntheticVideo
) -> None:
    ff = FFmpeg()
    out = ff.remux_clean(
        landscape_video.path,
        tmp_path / "c.mp4",
        creation_time="2026-11-29T19:05:12.000000Z",
        uid="5f1c8a6e-1234-4abc-9def-0123456789ab",
    )
    probe = ff.probe(out)
    tags = probe["format"]["tags"]
    assert tags["comment"] == "5f1c8a6e-1234-4abc-9def-0123456789ab"
    assert tags["creation_time"].startswith("2026-11-29T19:05:12")
    assert "title" not in tags and "location" not in tags
    assert not probe.get("chapters")
    assert len(probe["streams"]) == 2  # обложка отброшена


def test_ffmpeg_cut_head_trims_and_strips_metadata(
    tmp_path: Path, landscape_video: SyntheticVideo
) -> None:
    ff = FFmpeg()
    out = ff.cut_head(landscape_video.path, tmp_path / "story.mp4", 1.0)
    probe = ff.probe(out)
    assert float(probe["format"]["duration"]) <= 1.6
    tags = probe["format"].get("tags") or {}
    assert not ({"title", "location", "comment", "encoder"} & set(tags))


def test_ffmpeg_errors(tmp_path: Path) -> None:
    ff = FFmpeg()
    with pytest.raises(FFmpegError):
        ff.probe(tmp_path / "missing.mp4")
    missing = FFmpeg(ffmpeg="no-such-ffmpeg")
    assert not missing.available() and missing.version() is None


# --- загрузчик ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("ERROR: [youtube] x: Private video. Sign in", SourceRejected.login_required()),
        ("ERROR: Sign in to confirm your age", SourceRejected.login_required()),
        (
            "The uploader has not made this video available in your country",
            SourceRejected.geo_blocked(),
        ),
        ("ERROR: [youtube] x: Video unavailable", SourceRejected.not_found()),
        ("ERROR: Unsupported URL: https://example.com", SourceRejected.not_found()),
    ],
)
def test_map_download_error(message: str, expected: SourceRejected) -> None:
    assert str(map_download_error(message)) == str(expected)


def test_map_unknown_error_first_line() -> None:
    err = map_download_error("ERROR: что-то странное\nдетали")
    assert str(err) == "Ролик недоступен: что-то странное"


def test_source_key() -> None:
    assert source_key({"extractor_key": "Youtube", "id": "abc"}) == "youtube:abc"
    assert source_key({"extractor": "vimeo", "id": 42}) == "vimeo:42"


def test_check_probe_order_and_ok() -> None:
    s = Settings(_env_file=None)  # type: ignore[call-arg]
    check_probe({"duration": 2400}, s)
    check_probe({"duration": None}, s)
    with pytest.raises(SourceRejected, match="плейлист"):
        check_probe({"entries": [], "duration": 2400}, s)
    with pytest.raises(SourceRejected, match="эфир"):
        check_probe({"live_status": "post_live"}, s)


# --- LLM ---------------------------------------------------------------------------


class FakeOllamaClient:
    def __init__(self, answers: list[str], models: list[str] | None = None, fail: bool = False):
        self.answers = answers
        self.models = models if models is not None else ["qwen2.5:3b"]
        self.fail = fail
        self.calls: list[dict[str, Any]] = []

    def list(self) -> dict[str, Any]:
        if self.fail:
            raise ConnectionError("нет Ollama")
        return {"models": [{"model": m} for m in self.models]}

    def chat(self, **kw: Any) -> dict[str, Any]:
        self.calls.append(kw)
        if self.fail:
            raise ConnectionError("нет Ollama")
        return {"message": {"content": self.answers.pop(0)}}


GOOD = json.dumps({"score": 88, "reason": "Сильная история", "hook": True, "complete": True})


def test_llm_available_and_score() -> None:
    client = FakeOllamaClient([GOOD])
    llm = OllamaLLM("qwen2.5:3b", "http://127.0.0.1:11434", client=client)
    assert llm.available()
    verdict = llm.score("Текст фрагмента", Language.RU)
    assert verdict is not None and verdict.score == 88
    call = client.calls[0]
    assert call["options"] == {"temperature": 0, "num_ctx": 4096}
    assert call["format"]["required"] == ["score", "reason", "hook", "complete"]
    assert "русском" in call["messages"][1]["content"]


def test_llm_retry_once_then_none() -> None:
    client = FakeOllamaClient(["не json", GOOD])
    llm = OllamaLLM("qwen2.5:3b", "h", client=client)
    assert llm.score("x") is not None and len(client.calls) == 2
    bad = FakeOllamaClient(["{}", "мусор"])
    assert OllamaLLM("qwen2.5:3b", "h", client=bad).score("x") is None


def test_llm_unavailable() -> None:
    assert not OllamaLLM("qwen2.5:3b", "h", client=FakeOllamaClient([], fail=True)).available()
    assert OllamaLLM("qwen2.5:3b", "h", client=FakeOllamaClient([], fail=True)).score("x") is None
    assert not OllamaLLM("qwen2.5:7b", "h", client=FakeOllamaClient([])).available()
    latest = FakeOllamaClient([], models=["qwen2.5:3b-instruct"])
    assert OllamaLLM("qwen2.5:3b", "h", client=latest).available()


CAPTION = json.dumps(
    {"hook": "Главная ошибка", "caption": "Почему все бросают.", "hashtags": ["a", "b", "c"]},
    ensure_ascii=False,
)


def test_llm_caption_schema_language_and_retry() -> None:
    client = FakeOllamaClient(["не json", '{"hook": "x"}', CAPTION])
    llm = OllamaLLM("qwen2.5:3b", "h", client=client)
    assert llm.caption("Текст клипа", Language.EN) is None  # два плохих ответа подряд
    assert len(client.calls) == 2
    reply = llm.caption("Текст клипа", Language.RU)
    assert reply is not None and reply["hook"] == "Главная ошибка"
    call = client.calls[-1]
    assert call["format"]["required"] == ["hook", "caption", "hashtags"]
    assert call["options"]["temperature"] == 0.3
    assert "русском" in call["messages"][1]["content"]
    assert "английском" in client.calls[0]["messages"][1]["content"]


def test_llm_caption_unavailable() -> None:
    llm = OllamaLLM("qwen2.5:3b", "h", client=FakeOllamaClient([], fail=True))
    assert llm.caption("x") is None


# --- Whisper -----------------------------------------------------------------------


def test_device_selection() -> None:
    assert _device("cpu") == ("cpu", "int8")
    assert _device("cuda") == ("cuda", "float16")
    assert _device("auto")[0] in ("cpu", "cuda")


def test_transcriber_maps_segments_and_limits_language(tmp_path: Path) -> None:
    word = SimpleNamespace(start=0.5, end=0.9, word=" Привет", probability=0.97)
    seg = SimpleNamespace(start=0.4, end=1.2, text=" Привет всем.", words=[word])

    class Model:
        def __init__(self) -> None:
            self.langs: list[str | None] = []

        def transcribe(self, path: str, language: str | None = None, **kw: Any) -> Any:
            self.langs.append(language)
            detected = language or "uk"
            info = SimpleNamespace(language=detected, all_language_probs=[("uk", 0.6), ("ru", 0.3)])
            return iter([seg]), info

    tr = WhisperTranscriber("small", "cpu", tmp_path)
    model = Model()
    tr._model = model
    result = tr.transcribe(tmp_path / "a.wav")
    assert result.language == Language.RU
    assert result.segments[0].words[0].word == "Привет"
    assert model.langs[-1] == "ru"


# --- exiftool и лица ---------------------------------------------------------------


def test_exiftool_missing() -> None:
    tool = ExifTool(binary="no-such-exiftool")
    assert not tool.available()
    assert tool.read(Path("x.mp4")) is None


def test_face_model_checksum(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    blob = tmp_path / "model.onnx"
    blob.write_bytes(b"not a model")
    with pytest.raises(faces_mod.FaceModelError, match="контрольной"):
        faces_mod.ensure_model(tmp_path / "cache", url=blob.as_uri())
    assert not (tmp_path / "cache" / faces_mod.MODEL_NAME).exists()
    monkeypatch.setattr(faces_mod, "MODEL_SHA256", faces_mod._sha256(blob))
    path = faces_mod.ensure_model(tmp_path / "cache", url=blob.as_uri())
    assert path.read_bytes() == b"not a model"
    assert faces_mod.ensure_model(tmp_path / "cache", url="file:///nonexistent") == path
    assert faces_mod.YuNetFaces(tmp_path / "cache").cached()
    with pytest.raises(faces_mod.FaceModelError, match="скачать"):
        faces_mod.ensure_model(tmp_path / "other", url="file:///nonexistent")


# --- сигналы analyze ---------------------------------------------------------------


def test_loudness_z(tmp_path: Path) -> None:
    rate = 16000
    t = np.arange(rate * 4) / rate
    amp = np.where(t < 2, 1000, 20000)
    samples = (amp * np.sin(2 * np.pi * 440 * t)).astype(np.int16)
    path = tmp_path / "a.wav"
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(samples.tobytes())
    z = loudness_z(path)
    assert len(z) == 8
    assert all(v < 0 for v in z[:4]) and all(v > 0 for v in z[4:])
    silent = tmp_path / "s.wav"
    with wave.open(str(silent), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(np.zeros(rate, dtype=np.int16).tobytes())
    assert loudness_z(silent) == [0.0, 0.0]


def test_speech_ratio_merges_overlaps() -> None:
    tr = phrases_to_transcript([(0, 10, "раз два"), (5, 15, "три"), (50, 60, "четыре")])
    ratio = speech_ratio(tr, 100)
    assert 0.2 <= ratio <= 0.25
    assert speech_ratio(phrases_to_transcript([]), 100) == 0.0


def test_faster_whisper_decodes_audio_with_locked_av(
    landscape_video: SyntheticVideo, tmp_path: Path
) -> None:
    """Декодер faster-whisper совместим с версией av из uv.lock (без модели и сети).

    faster-whisper 1.2.1 вызывает ``av.open(metadata_errors=...)``, которого нет в av 17+;
    без ограничения ``av<17`` транскрипция падала на любой чистой установке.
    """
    from faster_whisper.audio import decode_audio

    wav = FFmpeg().extract_wav(landscape_video.path, tmp_path / "a.wav")
    samples = decode_audio(str(wav), sampling_rate=16000)
    assert abs(len(samples) / 16000 - landscape_video.duration_s) < 0.5


def test_tg_video_kbps_fits_target() -> None:
    from reelsclipper.adapters.ffmpeg import TG_MIN_VIDEO_KBPS, tg_video_kbps

    target = 48 * 1024 * 1024
    kbps = tg_video_kbps(60, target)
    assert kbps > TG_MIN_VIDEO_KBPS
    assert (kbps + 96) * 1000 / 8 * 60 < target  # размер ниже цели
    assert tg_video_kbps(3600, target) < TG_MIN_VIDEO_KBPS  # час не сжать: обложка со ссылкой
    assert tg_video_kbps(0, target) == 0
