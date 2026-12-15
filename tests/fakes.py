"""Фейки внешних инструментов: сети, моделей Whisper и Ollama в тестах нет."""

from __future__ import annotations

import hashlib
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from keyring.backend import KeyringBackend
from keyring.errors import KeyringError

from reelsclipper.errors import IgError, SourceRejected
from reelsclipper.models import Language, LLMVerdict, Segment, Transcript, Word


@dataclass
class FakeDownloader:
    """Копирует локальный файл вместо загрузки и отдаёт ``info.json`` как yt-dlp."""

    source_file: Path
    info: dict[str, Any] = field(default_factory=dict)
    reject: SourceRejected | None = None
    fail_on_download: Exception | None = None
    probes: int = 0
    downloads: int = 0

    def __post_init__(self) -> None:
        defaults: dict[str, Any] = {
            "id": "fakeVideo42",
            "extractor_key": "Youtube",
            "extractor": "youtube",
            "title": "Секретное название исходника",
            "uploader": "Канал Автора Исходника",
            "channel": "Канал Автора Исходника",
            "webpage_url": "https://www.youtube.com/watch?v=fakeVideo42",
            "duration": 0.0,
            "is_live": False,
            "live_status": "not_live",
        }
        self.info = defaults | self.info

    @property
    def source_key(self) -> str:
        return f"{self.info['extractor']}:{self.info['id']}"

    def probe(self, url: str) -> dict[str, Any]:
        self.probes += 1
        if self.reject is not None:
            raise self.reject
        return dict(self.info, original_url=url)

    def download(self, url: str, dest: Path) -> dict[str, Any]:
        self.downloads += 1
        if self.fail_on_download is not None:
            raise self.fail_on_download
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(self.source_file, dest)
        return dict(self.info, original_url=url)


def phrases_to_transcript(
    phrases: list[tuple[float, float, str]], language: Language | None = Language.RU
) -> Transcript:
    """Фразы ``(start, end, text)`` → Transcript со словами, равномерно по времени фразы."""
    segments = []
    for start, end, text in phrases:
        tokens = text.split()
        step = (end - start) / max(len(tokens), 1)
        words = [
            Word(
                start=start + i * step,
                end=start + (i + 1) * step - min(0.05, step / 4),
                word=tok,
                prob=0.9,
            )
            for i, tok in enumerate(tokens)
        ]
        segments.append(Segment(start=start, end=end, text=text, words=words))
    return Transcript(language=language, segments=segments)


@dataclass
class FakeTranscriber:
    phrases: list[tuple[float, float, str]] = field(default_factory=list)
    language: Language | None = Language.RU
    calls: int = 0

    def transcribe(self, wav: Path, language: Language | None = None) -> Transcript:
        self.calls += 1
        return phrases_to_transcript(self.phrases, language or self.language)


@dataclass
class FakeLLM:
    """Детерминированная «LLM»: оценка из хэша текста; ``available=False`` = Ollama нет."""

    model: str = "fake-llm"
    is_available: bool = True
    calls: int = 0

    def available(self) -> bool:
        return self.is_available

    def score(self, text: str, language: Language | None = None) -> LLMVerdict | None:
        if not self.is_available:
            return None
        self.calls += 1
        digest = hashlib.sha256(text.encode("utf-8")).digest()
        return LLMVerdict(
            score=40 + digest[0] % 60,
            reason="Законченная мысль с сильной концовкой",
            hook="?" in text or "!" in text,
            complete=text.rstrip().endswith((".", "!", "?")),
        )


# --- Фича 002 ----------------------------------------------------------------------


@dataclass
class FakeCaptionLLM(FakeLLM):
    """``FakeLLM`` с генерацией описания: ``caption_reply`` отдаётся как разобранный JSON.

    ``caption_reply=None`` значит пустой ответ (модель не справилась).
    """

    caption_reply: dict[str, Any] | None = field(
        default_factory=lambda: {
            "hook": "Главная ошибка новичков",
            "caption": "Почему большинство бросает уже в первый месяц и как этого избежать.",
            "hashtags": ["спорт", "мотивация", "советы"],
        }
    )
    caption_calls: int = 0

    def caption(self, text: str, language: Language | None = None) -> dict[str, Any] | None:
        if not self.is_available:
            return None
        self.caption_calls += 1
        return dict(self.caption_reply) if self.caption_reply is not None else None


# Точки, в которых FakeInstagram может «упасть» (research.md R9, SC-003).
IG_FAIL_POINTS = (
    "create",  # до создания контейнера
    "after_create",  # контейнер создан, ответ потерян
    "upload",  # во время загрузки файла
    "status",  # при опросе статуса
    "publish",  # до media_publish
    "after_publish",  # Reel опубликован, ответ потерян
)


@dataclass
class FakeInstagram:
    """Фейковый Graph API: журнал вызовов, контейнеры, медиа и внедрение сбоев.

    ``fail[point] = исключение`` срабатывает один раз в точке из ``IG_FAIL_POINTS``.
    ``processing_polls`` раз подряд контейнер отвечает ``IN_PROGRESS``.
    """

    user_id: str = "17841400000000000"
    username: str = "kirill_reels"
    account_type: str = "MEDIA_CREATOR"
    quota_used: int = 0
    quota_total: int = 100
    processing_polls: int = 0
    fail: dict[str, Exception] = field(default_factory=dict)
    auth_error: Exception | None = None
    calls: list[tuple[str, Any]] = field(default_factory=list)
    containers: dict[str, dict[str, Any]] = field(default_factory=dict)
    media: list[dict[str, Any]] = field(default_factory=list)
    stories: list[str] = field(default_factory=list)
    refreshed: int = 0
    stats: dict[str, dict[str, int | None]] = field(default_factory=dict)
    channels: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    hashtags: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    conversations: list[dict[str, Any]] = field(default_factory=list)
    sent_dms: list[tuple[str, str]] = field(default_factory=list)
    expires_in: int | None = None  # срок ключа Facebook Login: 0 бессрочный, None неизвестно

    def _maybe_fail(self, point: str) -> None:
        exc = self.fail.pop(point, None)
        if exc is not None:
            raise exc

    def _auth(self) -> None:
        if self.auth_error is not None:
            raise self.auth_error

    def me(self) -> dict[str, Any]:
        self._auth()
        self._maybe_fail("me")
        self.calls.append(("me", None))
        return {
            "user_id": self.user_id,
            "username": self.username,
            "account_type": self.account_type,
        }

    def token_expires_in(self) -> int | None:
        return self.expires_in

    def refresh_token(self) -> tuple[str, int]:
        self._auth()
        self.refreshed += 1
        self.calls.append(("refresh", None))
        return (f"IGAArefreshed{self.refreshed}", 60 * 24 * 3600)

    def publishing_limit(self) -> tuple[int, int]:
        self._auth()
        self.calls.append(("limit", None))
        return (self.quota_used, self.quota_total)

    def create_reel_container(self, caption: str, thumb_offset_ms: int) -> str:
        self._auth()
        self._maybe_fail("create")
        cid = f"c{len(self.containers) + 1}"
        self.containers[cid] = {
            "caption": caption,
            "thumb_offset_ms": thumb_offset_ms,
            "status": "IN_PROGRESS",
            "uploaded": False,
            "polls": 0,
        }
        self.calls.append(("create", cid))
        self._maybe_fail("after_create")
        return cid

    def create_story_container(self) -> str:
        self._auth()
        self._maybe_fail("story_create")
        cid = f"s{len(self.containers) + 1}"
        self.containers[cid] = {
            "kind": "story",
            "status": "IN_PROGRESS",
            "uploaded": False,
            "polls": 0,
        }
        self.calls.append(("story_create", cid))
        return cid

    def create_carousel_item_container(self) -> str:
        self._auth()
        self._maybe_fail("item_create")
        cid = f"i{len(self.containers) + 1}"
        self.containers[cid] = {
            "kind": "item",
            "status": "IN_PROGRESS",
            "uploaded": False,
            "polls": 0,
        }
        self.calls.append(("item_create", cid))
        return cid

    def create_carousel_container(self, children: list[str], caption: str) -> str:
        self._auth()
        self._maybe_fail("carousel_create")
        cid = f"k{len(self.containers) + 1}"
        self.containers[cid] = {
            "kind": "carousel",
            "children": list(children),
            "caption": caption,
            "status": "IN_PROGRESS",
            "uploaded": True,
            "polls": 0,
        }
        self.calls.append(("carousel_create", cid))
        return cid

    def upload(self, container_id: str, path: Path) -> None:
        self._auth()
        self._maybe_fail("upload")
        if not path.exists():
            raise FileNotFoundError(path)
        self.containers[container_id]["uploaded"] = True
        self.containers[container_id]["size"] = path.stat().st_size
        self.calls.append(("upload", container_id))

    def container_status(self, container_id: str) -> tuple[str, str]:
        self._auth()
        self._maybe_fail("status")
        c = self.containers[container_id]
        self.calls.append(("status", container_id))
        if c["status"] == "IN_PROGRESS" and c["uploaded"]:
            c["polls"] += 1
            if c["polls"] > self.processing_polls:
                c["status"] = "FINISHED"
        return (c["status"], "")

    def publish(self, container_id: str) -> str:
        self._auth()
        self._maybe_fail("publish")
        c = self.containers[container_id]
        if c["status"] != "FINISHED":
            raise AssertionError(f"publish контейнера в статусе {c['status']}")
        if c.get("kind") == "carousel":
            self._maybe_fail("carousel_publish")
            media_id = f"17{len(self.media) + 1:015d}"
            c["status"] = "PUBLISHED"
            c["media_id"] = media_id
            self.media.append(
                {
                    "id": media_id,
                    "caption": c["caption"],
                    "permalink": f"https://www.instagram.com/p/K{len(self.media) + 1}/",
                    "timestamp": "2026-12-01T15:00:00+0000",
                    "children": c["children"],
                }
            )
            self.calls.append(("carousel_publish", container_id))
            self._maybe_fail("carousel_after_publish")  # пост вышел, ответ потерян
            return media_id
        if c.get("kind") == "story":
            self._maybe_fail("story_publish")
            c["status"] = "PUBLISHED"
            self.stories.append(container_id)
            self.calls.append(("story_publish", container_id))
            return f"19{len(self.stories):015d}"
        media_id = f"18{len(self.media) + 1:015d}"
        c["status"] = "PUBLISHED"
        c["media_id"] = media_id
        self.media.append(
            {
                "id": media_id,
                "caption": c["caption"],
                "permalink": f"https://www.instagram.com/reel/R{len(self.media) + 1}/",
                "timestamp": "2026-12-01T15:00:00+0000",
            }
        )
        self.quota_used += 1
        self.calls.append(("publish", container_id))
        self._maybe_fail("after_publish")
        return media_id

    def permalink(self, media_id: str) -> str:
        self._auth()
        return next(m["permalink"] for m in self.media if m["id"] == media_id)

    def recent_media(self, limit: int = 25) -> list[dict[str, Any]]:
        self._auth()
        self.calls.append(("recent", limit))
        return list(reversed(self.media))[:limit]

    def business_discovery(self, username: str, limit: int = 50) -> list[dict[str, Any]]:
        self._auth()
        self._maybe_fail("discovery")
        self.calls.append(("discovery", username))
        if username not in self.channels:
            raise IgError("Unable to find the requested user", 110)
        return list(self.channels[username])[:limit]

    def hashtag_media(self, tag: str, kind: str = "top", limit: int = 25) -> list[dict[str, Any]]:
        self._auth()
        self._maybe_fail("hashtag")
        self.calls.append(("hashtag", (tag, kind)))
        return list(self.hashtags.get(tag, []))[:limit]

    def dm_conversations(self, limit: int = 20) -> list[dict[str, Any]]:
        self._auth()
        self._maybe_fail("dm_list")
        self.calls.append(("dm_list", None))
        return list(self.conversations)[:limit]

    def send_dm(self, recipient_id: str, text: str) -> str:
        self._auth()
        self._maybe_fail("dm_send")
        self.calls.append(("dm_send", (recipient_id, text)))
        self.sent_dms.append((recipient_id, text))
        return f"mid{len(self.sent_dms)}"

    def media_stats(self, media_id: str) -> dict[str, int | None]:
        self._auth()
        self._maybe_fail("stats")
        self.calls.append(("stats", media_id))
        return dict(self.stats.get(media_id, {"likes": 0, "comments": 0, "views": None}))

    @property
    def published_count(self) -> int:
        return sum(1 for name, _ in self.calls if name == "publish")


class MemoryKeyring(KeyringBackend):
    """Хранилище секретов в памяти: тесты не трогают настоящий Keychain."""

    priority = 1  # type: ignore[assignment]

    def __init__(self, available: bool = True) -> None:
        super().__init__()
        self.available = available
        self.data: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, username: str) -> str | None:
        if not self.available:
            raise KeyringError("хранилища нет")
        return self.data.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        if not self.available:
            raise KeyringError("хранилища нет")
        self.data[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        self.data.pop((service, username), None)


@dataclass
class FakeYouTube:
    """Фейковый клиент YouTube: журнал загрузок и сбой по требованию."""

    uploads: list[dict[str, Any]] = field(default_factory=list)
    fail: BaseException | None = None
    next_id: int = 0

    def close(self) -> None:
        pass

    def __enter__(self) -> FakeYouTube:
        return self

    def __exit__(self, *exc: object) -> None:
        pass

    def channel(self) -> Any:
        from reelsclipper.adapters.youtube import Channel

        return Channel("UC1", "Мой канал")

    def start_upload(self, path: Path, **meta: Any) -> str:
        if self.fail is not None:
            raise self.fail
        self.uploads.append({"path": path, **meta})
        return f"https://up.example/{len(self.uploads)}"

    def send(self, session: str, path: Path, progress: Any = None) -> str:
        if self.fail is not None:
            raise self.fail
        self.next_id += 1
        self.uploads[-1]["video_id"] = f"VID{self.next_id}"
        return f"VID{self.next_id}"


@dataclass
class FakeTikTok:
    """Фейковый клиент TikTok: журнал загрузок и сбой по требованию."""

    uploads: list[dict[str, Any]] = field(default_factory=list)
    fail: BaseException | None = None
    privacy_options: tuple[str, ...] = ("SELF_ONLY",)
    max_duration_s: int = 600
    next_id: int = 0

    def creator(self) -> Any:
        from reelsclipper.adapters.tiktok import Creator

        return Creator("me", "Я", self.privacy_options, self.max_duration_s, False, False, False)

    def init(self, path: Path, **meta: Any) -> tuple[str, str]:
        if self.fail is not None:
            raise self.fail
        self.next_id += 1
        self.uploads.append({"path": path, "publish_id": f"v_pub~{self.next_id}", **meta})
        return f"v_pub~{self.next_id}", f"https://up.example/{self.next_id}"

    def send(self, upload_url: str, path: Path, progress: Any = None) -> None:
        self.uploads[-1]["sent"] = True

    def wait_done(self, publish_id: str, **kwargs: Any) -> str:
        return "SEND_TO_USER_INBOX"


@dataclass
class FakeTelegram:
    """Фейковый клиент Telegram: журнал отправок и сбой по требованию."""

    sent: list[dict[str, Any]] = field(default_factory=list)
    fail: BaseException | None = None
    next_id: int = 100
    chats: list[Any] = field(default_factory=list)

    def private_chats(self) -> list[Any]:
        return list(self.chats)

    def close(self) -> None:
        pass

    def __enter__(self) -> FakeTelegram:
        return self

    def __exit__(self, *exc: object) -> None:
        pass

    def send_video(self, chat_id: str, video: Any, caption: str, thumb: Any = None) -> int:
        if self.fail is not None:
            raise self.fail
        self.next_id += 1
        self.sent.append(
            {
                "chat_id": chat_id,
                "video": video,
                "caption": caption,
                "thumb": thumb,
                "id": self.next_id,
            }
        )
        return self.next_id

    def send_photo(self, chat_id: str, photo: Any, caption: str) -> int:
        if self.fail is not None:
            raise self.fail
        self.next_id += 1
        self.sent.append(
            {"chat_id": chat_id, "photo": photo, "caption": caption, "id": self.next_id}
        )
        return self.next_id

    def send_text(self, chat_id: str, text: str) -> int:
        if self.fail is not None:
            raise self.fail
        self.next_id += 1
        self.sent.append({"chat_id": chat_id, "text": text, "id": self.next_id})
        return self.next_id
