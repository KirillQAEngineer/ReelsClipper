"""Карусели и фото-сторис (этап 3, B3, issue #154).

Пост это 2–10 пунктов (фото и видео вперемешку) для карусели или одно фото для сторис.
Instagram принимает файл с ПК только как видео (resumable upload), а фото лишь по публичной
ссылке, поэтому фото превращается в короткое видео (5 с в карусели, 3 с в сторис): всё
остаётся на ПК без стороннего хостинга. Все пункты приводятся к одному формату (карусель 4:5,
сторис 9:16) с размытым фоном вместо полос, метаданные сбрасываются.

Здесь добавление, слот, подготовка файлов и повтор. Саму публикацию делает ``Publisher``.
"""

from __future__ import annotations

import random
import re
import secrets
import shutil
import time
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from reelsclipper.config import Settings
from reelsclipper.core.schedule import iter_slots
from reelsclipper.core.template import TemplateError, expand_spintax
from reelsclipper.models import IgAccount, Post, PostKind, PostStatus
from reelsclipper.spintax import sample_choosers
from reelsclipper.store import Store

PHOTO_EXT = frozenset({".jpg", ".jpeg", ".png", ".webp", ".bmp"})
VIDEO_EXT = frozenset({".mp4", ".mov", ".m4v", ".webm", ".mkv"})
MIN_ITEMS, MAX_ITEMS = 2, 10
CAROUSEL_PHOTO_S = 5.0
STORY_PHOTO_S = 3.0
VIDEO_MIN_S, VIDEO_MAX_S = 3.0, 60.0
CAROUSEL_SIZE = (1080, 1350)  # 4:5
STORY_SIZE = (1080, 1920)  # 9:16
MAX_CAPTION = 2200
MAX_FILE_BYTES = 100 * 1024 * 1024


class PostError(RuntimeError):
    """Пост нельзя создать или изменить; текст понятен владельцу."""

    def __init__(self, message: str, code: int = 2) -> None:
        super().__init__(message)
        self.message = message
        self.code = code


def post_dir(settings: Settings, post_id: int) -> Path:
    return settings.data_dir / "posts" / str(post_id)


def item_kind(path: Path) -> str:
    ext = path.suffix.lower()
    if ext in PHOTO_EXT:
        return "photo"
    if ext in VIDEO_EXT:
        return "video"
    raise PostError(f"{path.name}: нужен файл фото (jpg, png, webp) или видео (mp4, mov)")


def expand_caption(settings: Settings, caption: str, rng: random.Random | None = None) -> str:
    """Спинтакс ``{a|b}`` раскрывается один раз при добавлении; постоянные хэштеги дописываются."""
    text = caption.strip()
    try:
        chooser = sample_choosers(1, rng)[0]
        text = expand_spintax(text, chooser, "caption").strip()
    except TemplateError as exc:
        raise PostError(f"Описание: {exc}") from None
    if settings.hashtags and "#" not in text:
        tags = " ".join(f"#{t}" for t in settings.hashtags)
        text = f"{text}\n\n{tags}".strip()
    if len(text) > MAX_CAPTION:
        raise PostError(f"Описание длиннее {MAX_CAPTION} символов")
    return text


def plan_slot(
    store: Store, settings: Settings, account_id: int | None, kind: PostKind, now: datetime
) -> datetime:
    """Ближайший свободный слот расписания аккаунта для постов этого вида.

    Карусели идут отдельным потоком: не больше ``carousels_per_day`` в местный день, слоты
    Reels не занимаются и не сдвигаются. Фото-сторис ограничены только занятостью слота.
    """
    taken = store.post_slots(account_id, kind)
    tz = settings.tz
    limit = settings.carousels_per_day if kind == PostKind.CAROUSEL else 1000
    per_day = Counter(t.astimezone(tz).date() for t in taken)
    busy = set(taken)
    for slot in iter_slots(now, settings.slot_rules, tz):
        if slot in busy or per_day[slot.astimezone(tz).date()] >= limit:
            continue
        return slot
    raise PostError("Нет свободных слотов расписания: добавь слоты в «Настройках»")


def _check_files(
    files: Sequence[Path], kind: PostKind, probe: Callable[[Path], dict[str, Any]]
) -> list[tuple[str, str, float | None]]:
    if kind == PostKind.CAROUSEL and not MIN_ITEMS <= len(files) <= MAX_ITEMS:
        raise PostError(f"В карусели от {MIN_ITEMS} до {MAX_ITEMS} файлов, выбрано {len(files)}")
    if kind == PostKind.PHOTO_STORY and len(files) != 1:
        raise PostError("Фото-сторис это одно фото")
    items: list[tuple[str, str, float | None]] = []
    for i, path in enumerate(files):
        if not path.is_file():
            raise PostError(f"{path}: файла нет")
        if path.stat().st_size > MAX_FILE_BYTES:
            raise PostError(f"{path.name}: больше 100 МБ")
        kind_ = item_kind(path)
        if kind == PostKind.PHOTO_STORY and kind_ != "photo":
            raise PostError("Фото-сторис это фото; видео в сторис ставится как «Свой ролик»")
        duration: float | None = None
        if kind_ == "video":
            try:
                duration = float(probe(path).get("format", {}).get("duration") or 0)
            except Exception as exc:
                raise PostError(f"{path.name}: видео не читается ({exc})") from None
            if not VIDEO_MIN_S <= duration <= VIDEO_MAX_S:
                raise PostError(
                    f"{path.name}: видео {duration:.0f} с, в карусели нужно от "
                    f"{VIDEO_MIN_S:.0f} до {VIDEO_MAX_S:.0f} с"
                )
        items.append((f"item_{i}{path.suffix.lower()}", kind_, duration))
    return items


def add_post(
    store: Store,
    settings: Settings,
    probe: Callable[[Path], dict[str, Any]],
    *,
    account: IgAccount,
    kind: PostKind,
    files: Sequence[Path],
    caption: str,
    now: datetime,
    at: datetime | None = None,
    rng: random.Random | None = None,
) -> Post:
    """Проверяет файлы, раскрывает описание, выбирает слот, копирует файлы в папку поста."""
    items = _check_files(files, kind, probe)
    text = "" if kind == PostKind.PHOTO_STORY else expand_caption(settings, caption, rng)
    slot = at or plan_slot(store, settings, account.id, kind, now)
    post = store.add_post(account.id, kind, text, slot, items)
    target = post_dir(settings, post.id)
    try:
        target.mkdir(parents=True, exist_ok=True)
        for src, (name, _, _) in zip(files, items, strict=True):
            shutil.copyfile(src, target / name)
    except OSError as exc:
        store.delete_post(post.id)
        shutil.rmtree(target, ignore_errors=True)
        raise PostError(f"Не удалось скопировать файлы: {exc}") from None
    return post


def prepared_path(settings: Settings, post: Post, position: int) -> Path:
    return post_dir(settings, post.id) / f"prep_{position}.mp4"


def prepare(settings: Settings, post: Post, ffmpeg: Any) -> list[Path]:
    """Приводит пункты к формату поста; готовые файлы не пересчитываются."""
    width, height = CAROUSEL_SIZE if post.kind == PostKind.CAROUSEL else STORY_SIZE
    out: list[Path] = []
    for item in post.items:
        dest = prepared_path(settings, post, item.position)
        src = post_dir(settings, post.id) / item.file
        if not src.exists():
            raise PostError(f"Нет файла пункта {item.position + 1}: {item.file}")
        if not dest.exists():
            tmp = dest.with_suffix(".part.mp4")
            try:
                if item.kind == "photo":
                    seconds = CAROUSEL_PHOTO_S if post.kind == PostKind.CAROUSEL else STORY_PHOTO_S
                    ffmpeg.fit_media(src, tmp, width=width, height=height, photo_seconds=seconds)
                else:
                    ffmpeg.fit_media(src, tmp, width=width, height=height, max_seconds=VIDEO_MAX_S)
                tmp.replace(dest)
            finally:
                tmp.unlink(missing_ok=True)
        out.append(dest)
    return out


def retry(store: Store, settings: Settings, post_id: int, now: datetime) -> Post:
    """Упавший пост ставится заново на ближайший слот (автоповторов нет)."""
    post = store.get_post(post_id)
    if post.status != PostStatus.FAILED:
        raise PostError("Повторить можно только пост со статусом «ошибка»", 5)
    store.clear_post_containers(post_id)
    slot = plan_slot(store, settings, post.account_id, post.kind, now)
    return store.update_post(
        post_id, status=PostStatus.QUEUED, slot_at=slot, container_id=None, error=None, attempts=0
    )


def publish_now(store: Store, post_id: int, now: datetime) -> Post:
    post = store.get_post(post_id)
    if post.status != PostStatus.QUEUED:
        raise PostError("Сразу можно выложить только пост в очереди", 5)
    return store.update_post(post_id, slot_at=now)


def remove(store: Store, settings: Settings, post_id: int) -> None:
    post = store.get_post(post_id)
    if post.status in (PostStatus.UPLOADING, PostStatus.PUBLISHING):
        raise PostError("Пост сейчас публикуется", 5)
    store.delete_post(post_id)
    shutil.rmtree(post_dir(settings, post_id), ignore_errors=True)


# --- файлы из окна: временная папка, пока пост не создан ------------------------------

STAGE_ID = re.compile(r"[0-9a-f]{32}")
STAGE_TTL_S = 24 * 3600


def staging_dir(settings: Settings) -> Path:
    return settings.data_dir / "post_uploads"


def stage(
    settings: Settings, chunks: Iterable[bytes], name: str, declared_size: int | None
) -> dict[str, str]:
    """Принимает файл потоком во временную папку; не фото и не видео отклоняется."""
    kind = item_kind(Path(name.replace("\\", "/").rsplit("/", 1)[-1]))
    if declared_size is not None and declared_size > MAX_FILE_BYTES:
        raise PostError(f"{name}: больше 100 МБ")
    base = staging_dir(settings)
    base.mkdir(parents=True, exist_ok=True)
    file_id = secrets.token_hex(16)
    ext = Path(name).suffix.lower()
    dest = base / f"{file_id}{ext}"
    part = dest.with_suffix(".part")
    size = 0
    try:
        with part.open("wb") as fh:
            for chunk in chunks:
                size += len(chunk)
                if size > MAX_FILE_BYTES:
                    raise PostError(f"{name}: больше 100 МБ")
                fh.write(chunk)
        if declared_size is not None and size != declared_size:
            raise PostError("Загрузка оборвалась: файл пришёл не целиком", 1)
        part.replace(dest)
    except BaseException:
        part.unlink(missing_ok=True)
        dest.unlink(missing_ok=True)
        raise
    return {"file_id": file_id, "name": Path(name).name, "kind": kind}


def staged_path(settings: Settings, file_id: str) -> Path:
    if not STAGE_ID.fullmatch(file_id):
        raise PostError("Файл не найден: загрузи его заново", 2)
    found = sorted(staging_dir(settings).glob(f"{file_id}.*"))
    if not found:
        raise PostError("Файл не найден: загрузи его заново", 2)
    return found[0]


def discard_staged(settings: Settings, file_ids: Iterable[str]) -> None:
    for file_id in file_ids:
        if STAGE_ID.fullmatch(file_id):
            for path in staging_dir(settings).glob(f"{file_id}.*"):
                path.unlink(missing_ok=True)


def cleanup_staging(settings: Settings, now: float | None = None) -> int:
    """Удаляет загрузки старше суток, которые так и не стали постом."""
    cutoff = (now if now is not None else time.time()) - STAGE_TTL_S
    removed = 0
    for path in staging_dir(settings).glob("*"):
        if path.is_file() and path.stat().st_mtime < cutoff:
            path.unlink(missing_ok=True)
            removed += 1
    return removed


def view(settings: Settings, post: Post, username: str | None) -> dict[str, Any]:
    local = post.slot_at.astimezone(settings.tz)
    return {
        "id": post.id,
        "kind": post.kind.value,
        "account": username,
        "account_id": post.account_id,
        "caption": post.caption,
        "status": post.status.value,
        "when_local": f"{local:%d.%m %H:%M}",
        "slot_at": post.slot_at.isoformat(),
        "error": post.error,
        "permalink": post.permalink,
        "items": [
            {"position": i.position, "kind": i.kind, "duration": i.duration} for i in post.items
        ],
    }
