"""T064: адаптеры анализа не ходят в сеть, кроме локального Ollama и разовой загрузки моделей.

FR-005 и конституция II: поиск моментов только локально. Сокеты подменяются сторожем,
который пропускает лишь адреса 127.0.0.1/::1 и записывает всё остальное как утечку.
"""

from __future__ import annotations

import ast
import hashlib
import socket
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from reelsclipper.adapters import faces as faces_mod
from reelsclipper.adapters.llm import OllamaLLM
from reelsclipper.adapters.transcriber import WhisperTranscriber
from reelsclipper.config import ConfigError, load_settings

SRC = Path(__file__).resolve().parents[2] / "src" / "reelsclipper"
LOOPBACK = {"127.0.0.1", "::1", "localhost"}
PROXY_VARS = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")


class NetworkGuard:
    def __init__(self) -> None:
        self.local: list[Any] = []
        self.leaks: list[Any] = []

    def check(self, address: Any) -> None:
        host = address[0] if isinstance(address, tuple) else address
        if host in LOOPBACK:
            self.local.append(address)
            raise ConnectionRefusedError("тест: локальный Ollama не запущен")
        self.leaks.append(address)
        raise PermissionError(f"тест: сеть запрещена ({address})")


@pytest.fixture
def guard(monkeypatch: pytest.MonkeyPatch) -> Iterator[NetworkGuard]:
    for var in PROXY_VARS:
        monkeypatch.delenv(var, raising=False)
    g = NetworkGuard()

    def connect(self: socket.socket, address: Any) -> None:
        g.check(address)

    def connect_ex(self: socket.socket, address: Any) -> int:
        g.check(address)
        return 1  # pragma: no cover

    def create_connection(address: Any, *args: Any, **kwargs: Any) -> socket.socket:
        g.check(address)
        raise AssertionError("unreachable")  # pragma: no cover

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket.socket, "connect_ex", connect_ex)
    monkeypatch.setattr(socket, "create_connection", create_connection)
    yield g


def test_ollama_talks_only_to_local_host(guard: NetworkGuard) -> None:
    llm = OllamaLLM("qwen2.5:3b", "http://127.0.0.1:11434")
    assert llm.available() is False
    assert llm.score("Короткий фрагмент речи для оценки.") is None
    assert guard.leaks == []
    assert guard.local, "клиент Ollama должен был постучаться в локальный адрес"


@pytest.mark.parametrize(
    "host", ["http://example.com:11434", "https://api.ollama.ai", "http://10.0.0.5:11434"]
)
def test_settings_reject_remote_ollama(host: str) -> None:
    with pytest.raises((ConfigError, ValueError)):
        load_settings(ollama_host=host)


def test_transcriber_works_offline_with_model_in_cache(
    guard: NetworkGuard, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Транскрипция идёт локальной моделью; загрузка допустима только в кэш download_root."""
    import sys

    created: list[dict[str, Any]] = []
    word = SimpleNamespace(start=0.1, end=0.5, word=" Привет", probability=0.9)
    segment = SimpleNamespace(start=0.1, end=0.5, text=" Привет", words=[word])

    class LocalModel:
        def __init__(self, name: str, **kwargs: Any) -> None:
            created.append({"name": name, **kwargs})

        def transcribe(self, path: str, **kwargs: Any) -> tuple[Any, Any]:
            return iter([segment]), SimpleNamespace(language="ru", all_language_probs=None)

    monkeypatch.setitem(sys.modules, "faster_whisper", SimpleNamespace(WhisperModel=LocalModel))
    root = tmp_path / "models" / "whisper"
    transcript = WhisperTranscriber("small", "cpu", root).transcribe(tmp_path / "a.wav")

    assert [w.word for s in transcript.segments for w in s.words] == ["Привет"]
    assert created == [
        {"name": "small", "device": "cpu", "compute_type": "int8", "download_root": str(root)}
    ]
    assert root.is_dir()
    assert guard.leaks == [] and guard.local == []


def test_face_model_downloaded_once_then_cached(
    guard: NetworkGuard, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload = b"fake-onnx-model"
    monkeypatch.setattr(faces_mod, "MODEL_SHA256", hashlib.sha256(payload).hexdigest())
    downloads: list[str] = []

    def fake_retrieve(url: str, dest: Path) -> None:
        downloads.append(url)
        Path(dest).write_bytes(payload)

    monkeypatch.setattr(faces_mod.urllib.request, "urlretrieve", fake_retrieve)
    first = faces_mod.ensure_model(tmp_path)
    second = faces_mod.ensure_model(tmp_path)

    assert first == second == tmp_path / faces_mod.MODEL_NAME
    assert downloads == [faces_mod.MODEL_URL]  # одна загрузка, дальше кэш
    assert faces_mod.YuNetFaces(tmp_path).cached()
    assert guard.leaks == []


def _imported_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names.add(node.module.split(".")[0])
    return names


CLOUD_CLIENTS = {"openai", "anthropic", "google", "cohere", "mistralai", "groq", "replicate"}
NETWORK_LIBS = {"requests", "httpx", "aiohttp", "urllib3", "socket", "http"}
# Сеть разрешена только загрузчику ролика, разовой загрузке модели лиц и официальному
# Instagram Graph API для публикации (фича 002, конституция, принцип V).
# Окно (фича 003): gui/single.py говорит только через локальный unix-сокет (один экземпляр).
# Фича 004: TMDB для постеров фильмов, только по выбору владельца и с его ключом.
# Фича 006: Telegram Bot API для кросспостинга, только с токеном бота владельца.
# #142: YouTube Data API v3 (Shorts), только с ключами и токеном владельца (конституция 3.1.0).
# #164: TikTok Content Posting API, только с ключами и токеном владельца (конституция 3.2.0).
NETWORK_ALLOWED = {
    "adapters/downloader.py",
    "adapters/faces.py",
    "adapters/instagram.py",
    "adapters/tmdb.py",
    "adapters/telegram.py",
    "adapters/youtube.py",
    "adapters/tiktok.py",
    "gui/single.py",
}


def test_no_cloud_ai_clients_in_source() -> None:
    for path in SRC.rglob("*.py"):
        used = _imported_modules(path) & CLOUD_CLIENTS
        assert not used, f"{path.relative_to(SRC)} импортирует облачный AI-клиент: {used}"


def test_network_libraries_only_in_allowed_modules() -> None:
    for path in SRC.rglob("*.py"):
        rel = path.relative_to(SRC).as_posix()
        if rel in NETWORK_ALLOWED:
            continue
        used = _imported_modules(path) & NETWORK_LIBS
        text = path.read_text(encoding="utf-8")
        assert not used, f"{rel} импортирует сетевую библиотеку: {used}"
        assert "urllib.request" not in text, f"{rel} использует urllib.request"
