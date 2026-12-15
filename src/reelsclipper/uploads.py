"""Свой ролик (фича 005, US5, research.md R10): приём файла, проверка, задача ``kind=upload``.

Файл принимается потоком в ``data_dir/uploads/<id>.video`` и сразу проверяется ffprobe:
видео ли это, читается ли, укладывается ли в лимиты Reels (3 с – 15 мин, ≤ 4 ГБ на входе).
Создание задачи переносит файл в ``<job>/source/upload.video`` и пишет
``source/upload.json`` с галочками и способом публикации; дальше задача идёт по тому же
конвейеру, что и нарезка по ссылке. Путь файла на ПК в логах и задаче не хранится: только
имя файла.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import time
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from reelsclipper.config import Settings
from reelsclipper.models import (
    CLIP_WIDTH,
    REEL_MAX_S,
    REEL_MIN_S,
    ContentType,
    Job,
    JobKind,
    JobMode,
    UtcDatetime,
    utcnow,
)
from reelsclipper.stages import atomic_write_json, read_json
from reelsclipper.store import Store

UPLOAD_MAX_BYTES = 4 * 1024**3
UPLOAD_TTL_S = 24 * 3600
CHUNK = 1024 * 1024
UPLOAD_ID_RE = re.compile(r"^[0-9a-f]{32}$")
OPTIONS_FILE = "source/upload.json"
RAW_FILE = "source/upload.video"
LABEL = "Свой ролик"
NOT_VIDEO_FORMATS = frozenset({"tty", "image2", "gif", "apng", "webp", "mp3", "wav", "flac"})
EXIT_REJECTED = 4

WARN_SMALL = "Кадр 9:16 всего {w} px по ширине: Reel растянется до 1080, возможна потеря качества"
WARN_REFRAME = "Ролик не 9:16: будет приведён к 9:16 с удержанием главного объекта"
WARN_NO_AUDIO = "В ролике нет звука: субтитров не будет"

Publish = Literal["none", "now", "queue", "at"]


class UploadError(ValueError):
    """Отказ с одной фразой для владельца; ``status`` для API, ``code`` для CLI."""

    def __init__(self, message: str, status: int = 422, code: int = EXIT_REJECTED) -> None:
        super().__init__(message)
        self.message, self.status, self.code = message, status, code


class Upload(BaseModel):
    """Принятый файл до создания задачи (``data_dir/uploads/<id>.json``)."""

    upload_id: str
    name: str
    size: int
    duration_s: float
    width: int
    height: int
    has_audio: bool
    created_at: UtcDatetime = Field(default_factory=utcnow)

    @property
    def reframe(self) -> bool:
        return not (abs(self.width / self.height - 9 / 16) <= 9 / 16 * 0.02)

    @property
    def warnings(self) -> list[str]:
        out = []
        if self.reframe:
            out.append(WARN_REFRAME)
        if self.width < CLIP_WIDTH and not self.reframe:
            out.append(WARN_SMALL.format(w=self.width))
        elif self.reframe and self.height * 9 / 16 < CLIP_WIDTH:
            out.append(WARN_SMALL.format(w=round(self.height * 9 / 16)))
        return out

    def view(self) -> dict[str, Any]:
        """Ответ ``POST /api/uploads`` (contracts/gui-api.md)."""
        return {
            "upload_id": self.upload_id,
            "name": self.name,
            "duration_s": round(self.duration_s, 3),
            "width": self.width,
            "height": self.height,
            "has_audio": self.has_audio,
            "reframe": self.reframe,
            "warnings": self.warnings,
        }


class UploadOptions(BaseModel):
    """``<job>/source/upload.json``: галочки и способ публикации (data-model.md › Job.kind)."""

    name: str
    subtitles: bool = False
    hook: bool = False
    account_id: int | None = Field(default=None, ge=1)
    publish: Publish = "none"
    at: UtcDatetime | None = None
    warnings: list[str] = Field(default_factory=list)
    # Отпечаток файла (размер и начало) для пропуска дублей в пакете из папки (#135).
    fingerprint: str | None = None


def uploads_dir(settings: Settings) -> Path:
    return settings.data_dir / "uploads"


def _paths(settings: Settings, upload_id: str) -> tuple[Path, Path]:
    if not UPLOAD_ID_RE.fullmatch(upload_id):
        raise UploadError("Загрузка не найдена", 404, 2)
    base = uploads_dir(settings)
    return base / f"{upload_id}.video", base / f"{upload_id}.json"


def clean_name(raw: str) -> str:
    """Только имя файла, без папок: путь на ПК не попадает в задачу и логи."""
    name = raw.replace("\\", "/").rsplit("/", 1)[-1].strip()
    name = "".join(ch for ch in name if ch.isprintable())
    return name[:120] or "video"


def check_file(ffmpeg: Any, path: Path, name: str, size: int) -> Upload:
    """Проверка до долгой обработки (FR-041): видео, читается, длина и размер в лимитах."""
    if size > UPLOAD_MAX_BYTES:
        raise UploadError("Файл больше 4 ГБ: сожми ролик или обрежь его")
    if size == 0:
        raise UploadError("Файл пустой")
    try:
        fmt = str(((ffmpeg.probe(path).get("format") or {}).get("format_name")) or "")
        info = ffmpeg.stream_info(path)
    except Exception:  # ffprobe не понял файл: не видео или повреждён
        raise UploadError(
            "Это не видео или файл повреждён: ffprobe не смог его прочитать"
        ) from None
    if fmt in NOT_VIDEO_FORMATS or fmt.endswith("_pipe"):
        # ffprobe читает текст как tty, а картинку как image2: это не ролик.
        raise UploadError("Это не видео: выбери файл ролика (mp4, mov, mkv)")
    if info.duration_s <= 0 or info.width <= 0 or info.height <= 0:
        raise UploadError("Файл повреждён: не удалось узнать длину или размер кадра")
    if info.duration_s < REEL_MIN_S:
        raise UploadError(f"Ролик короче {REEL_MIN_S:g} с: Instagram такой Reel не примет")
    if info.duration_s > REEL_MAX_S:
        raise UploadError(
            f"Ролик длиннее 15 мин ({info.duration_s / 60:.0f} мин): Instagram такой Reel не примет"
        )
    return Upload(
        upload_id="0" * 32,
        name=name,
        size=size,
        duration_s=info.duration_s,
        width=info.width,
        height=info.height,
        has_audio=info.has_audio,
    )


def receive(
    settings: Settings,
    ffmpeg: Any,
    chunks: Iterable[bytes],
    name: str,
    declared_size: int | None = None,
) -> Upload:
    """Принимает файл потоком; при отказе файл удаляется, ничего не остаётся."""
    if declared_size is not None and declared_size > UPLOAD_MAX_BYTES:
        raise UploadError("Файл больше 4 ГБ: сожми ролик или обрежь его")
    base = uploads_dir(settings)
    base.mkdir(parents=True, exist_ok=True)
    upload_id = secrets.token_hex(16)
    video, meta = _paths(settings, upload_id)
    part = video.with_suffix(".part")
    size = 0
    try:
        with open(part, "wb") as fh:
            for chunk in chunks:
                size += len(chunk)
                if size > UPLOAD_MAX_BYTES:
                    raise UploadError("Файл больше 4 ГБ: сожми ролик или обрежь его")
                fh.write(chunk)
        if declared_size is not None and size != declared_size:
            raise UploadError("Загрузка оборвалась: файл пришёл не целиком", 400, 1)
        os.replace(part, video)
        found = check_file(ffmpeg, video, clean_name(name), size)
    except BaseException:
        part.unlink(missing_ok=True)
        video.unlink(missing_ok=True)
        raise
    upload = found.model_copy(update={"upload_id": upload_id})
    atomic_write_json(meta, upload)
    return upload


def receive_file(settings: Settings, ffmpeg: Any, path: Path) -> Upload:
    """CLI: файл с диска. Проверка до копирования, чтобы не копировать заведомый отказ."""
    if not path.is_file():
        raise UploadError(f"Файл не найден: {path.name}", 422, 2)
    size = path.stat().st_size
    check_file(ffmpeg, path, clean_name(path.name), size)

    def read() -> Iterable[bytes]:
        with open(path, "rb") as fh:
            while block := fh.read(CHUNK):
                yield block

    return receive(settings, ffmpeg, read(), path.name, size)


def get(settings: Settings, upload_id: str) -> Upload:
    video, meta = _paths(settings, upload_id)
    if not (video.exists() and meta.exists()):
        raise UploadError("Загрузка не найдена или уже использована", 404, 2)
    return Upload.model_validate(read_json(meta))


def delete(settings: Settings, upload_id: str) -> None:
    for path in _paths(settings, upload_id):
        path.unlink(missing_ok=True)


def cleanup(settings: Settings, now: float | None = None) -> int:
    """Загрузки старше суток без задачи удаляются (окно при старте, CLI ``upload``)."""
    base = uploads_dir(settings)
    if not base.is_dir():
        return 0
    limit = (now if now is not None else time.time()) - UPLOAD_TTL_S
    removed = 0
    for path in base.iterdir():
        try:
            if path.is_file() and path.stat().st_mtime < limit:
                path.unlink()
                removed += 1
        except OSError:
            continue
    return removed


def create_job(
    store: Store,
    settings: Settings,
    upload_id: str,
    *,
    subtitles: bool = False,
    hook: bool = False,
    content_type: ContentType | str = ContentType.OTHER,
    account_id: int | None = None,
    template_id: int | None = None,
    publish: Publish = "none",
    at: datetime | None = None,
    fingerprint: str | None = None,
) -> Job:
    """Задача с одним Reel (FR-040); файл переносится в папку задачи."""
    upload = get(settings, upload_id)
    if publish == "at" and at is None:
        raise UploadError("Для публикации в точное время нужна дата и время", 400, 2)
    account_key: str | None = None
    if account_id is not None:
        account = store.get_account(account_id)
        if account is None:
            raise UploadError(f"Нет аккаунта {account_id}", 400, 2)
        account_key = account.account_key
    warnings = upload.warnings
    if subtitles and not upload.has_audio:
        warnings.append(WARN_NO_AUDIO)
    video, meta = _paths(settings, upload_id)
    # Захват загрузки переименованием: второй запрос с тем же id получит 404, а не пустую
    # задачу; при сбое файл возвращается в «Загрузки».
    claimed = video.with_suffix(".claimed")
    try:
        os.replace(video, claimed)
    except FileNotFoundError:
        raise UploadError("Загрузка не найдена или уже использована", 404, 2) from None
    try:
        job = store.create_job(
            f"file://{upload.name}",
            settings.jobs_dir,
            JobMode.AUTO,
            source_key=f"upload:{upload_id}",
            template_id=template_id,
            content_type=ContentType(content_type).value,
            kind=JobKind.UPLOAD,
            account_key=account_key,
        )
    except BaseException:
        os.replace(claimed, video)
        raise
    try:
        raw = job.job_dir / RAW_FILE
        raw.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(claimed, raw)
    except BaseException:
        store.delete_job(job.id)
        if claimed.exists():
            os.replace(claimed, video)
        shutil.rmtree(job.job_dir, ignore_errors=True)
        raise
    meta.unlink(missing_ok=True)
    options = UploadOptions(
        name=upload.name,
        subtitles=subtitles,
        hook=hook,
        account_id=account_id,
        publish=publish,
        at=at if publish == "at" else None,
        warnings=warnings,
        fingerprint=fingerprint,
    )
    atomic_write_json(job.job_dir / OPTIONS_FILE, options)
    return job


VIDEO_SUFFIXES = frozenset({".mp4", ".mov", ".m4v", ".mkv", ".webm", ".avi"})
FOLDER_MAX = 100
FINGERPRINT_HEAD = 1024 * 1024


def file_fingerprint(path: Path) -> str:
    """Размер и хэш первого мегабайта: хватает, чтобы узнать тот же файл без чтения 4 ГБ."""
    with open(path, "rb") as fh:
        head = fh.read(FINGERPRINT_HEAD)
    return f"{path.stat().st_size}:{hashlib.sha1(head).hexdigest()}"


def known_fingerprints(store: Store) -> dict[str, str]:
    """Отпечатки уже созданных задач «Свой ролик»: отпечаток -> id задачи."""
    found: dict[str, str] = {}
    for job in store.list_jobs():
        opts = load_options(job)
        if opts is not None and opts.fingerprint:
            found[opts.fingerprint] = job.id
    return found


class FolderItem(BaseModel):
    """Один файл пакета: задача создана (``job_id``) или пропущен (``reason``)."""

    name: str
    job_id: str | None = None
    reason: str | None = None


def add_folder(
    store: Store,
    settings: Settings,
    ffmpeg: Any,
    folder: Path,
    *,
    subtitles: bool = False,
    hook: bool = False,
    content_type: ContentType | str = ContentType.OTHER,
    account_id: int | None = None,
    template_id: int | None = None,
    publish: Publish = "queue",
) -> list[FolderItem]:
    """Пакет «Свой ролик» из папки (#135): по задаче на видеофайл, общие настройки.

    Вложенные папки и скрытые файлы не читаются. Не видео, битые файлы и дубли (тот же
    файл уже есть задачей, в этом пакете или раньше) пропускаются с причиной, остальные
    это не останавливает. Задачи только создаются: обрабатывает их воркер или CLI по одной.
    """
    if not folder.is_dir():
        raise UploadError(f"Папка не найдена: {folder.name}", 422, 2)
    if account_id is not None and store.get_account(account_id) is None:
        raise UploadError(f"Нет аккаунта {account_id}", 400, 2)
    items: list[FolderItem] = []
    known = known_fingerprints(store)
    files = sorted(
        (p for p in folder.iterdir() if p.is_file() and not p.name.startswith(".")),
        key=lambda p: p.name.lower(),
    )
    taken = 0
    for path in files:
        name = clean_name(path.name)
        if path.suffix.lower() not in VIDEO_SUFFIXES:
            items.append(FolderItem(name=name, reason="Это не видео"))
            continue
        if taken >= FOLDER_MAX:
            items.append(FolderItem(name=name, reason=f"Больше {FOLDER_MAX} файлов за раз"))
            continue
        taken += 1
        upload_id: str | None = None
        try:
            fp = file_fingerprint(path)
            if fp in known:
                items.append(FolderItem(name=name, reason=f"Дубль: уже есть задача {known[fp]}"))
                continue
            upload_id = receive_file(settings, ffmpeg, path).upload_id
            job = create_job(
                store,
                settings,
                upload_id,
                subtitles=subtitles,
                hook=hook,
                content_type=content_type,
                account_id=account_id,
                template_id=template_id,
                publish=publish,
                fingerprint=fp,
            )
        except (UploadError, OSError) as exc:
            if upload_id is not None:
                delete(settings, upload_id)
            reason = exc.message if isinstance(exc, UploadError) else f"Файл не прочитать: {exc}"
            items.append(FolderItem(name=name, reason=reason))
            continue
        known[fp] = job.id
        items.append(FolderItem(name=name, job_id=job.id))
    return items


def load_options(job: Job) -> UploadOptions | None:
    """Галочки своего ролика; ``None`` у нарезки по ссылке."""
    if job.kind != JobKind.UPLOAD:
        return None
    path = job.job_dir / OPTIONS_FILE
    if not path.exists():
        return UploadOptions(name=job.url.removeprefix("file://"))
    return UploadOptions.model_validate(json.loads(path.read_text(encoding="utf-8")))
