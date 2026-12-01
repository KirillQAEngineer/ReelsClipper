"""Библиотека баннеров (фича 005, US6, research.md R6).

Картинки копируются в ``data_dir/banners/<sha256>.png`` (одинаковые файлы хранятся один
раз), записи лежат в таблице ``banners``. На Reel ставится копия параметров
(``BannerPlacement``), поэтому удаление из библиотеки не меняет собранные Reels (FR-052):
файл картинки удаляется, только если на него больше не ссылаются ни библиотека, ни правки
задач.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from reelsclipper.config import Settings
from reelsclipper.core.banners import BannerError, check_png
from reelsclipper.models import Banner, BannerKind, BannerPlacement, BannerStyle
from reelsclipper.stages import atomic_write_bytes
from reelsclipper.store import BannerConflict, BannerNotFound, Store

IMAGE_DIR = "banners"


class LibraryError(Exception):
    """Ошибка библиотеки: ``status`` для окна, ``code`` для CLI."""

    def __init__(self, message: str, status: int = 422, code: int = 2) -> None:
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code


def _first_error(exc: ValidationError) -> str:
    err = exc.errors()[0]
    where = ".".join(str(x) for x in err.get("loc", ()))
    msg = str(err.get("msg", "неверное значение")).removeprefix("Value error, ")
    return f"{where}: {msg}" if where else msg


def image_dir(settings: Settings) -> Path:
    return settings.data_dir / IMAGE_DIR


def add_image(store: Store, settings: Settings, name: str, data: bytes) -> Banner:
    try:
        check_png(data)
    except BannerError as exc:
        raise LibraryError(str(exc)) from None
    digest = hashlib.sha256(data).hexdigest()
    rel = f"{IMAGE_DIR}/{digest}.png"
    dest = settings.data_dir / rel
    if not dest.exists():
        dest.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_bytes(dest, data)
    try:
        banner = Banner(name=name, kind=BannerKind.IMAGE, image=rel)
        return store.add_banner(banner)
    except ValidationError as exc:
        _drop_unused(store, settings, rel)
        raise LibraryError(_first_error(exc)) from None
    except BannerConflict as exc:
        _drop_unused(store, settings, rel)
        raise LibraryError(str(exc)) from None


def add_text(store: Store, name: str, text: str, style: dict[str, Any] | None = None) -> Banner:
    try:
        banner = Banner(
            name=name,
            kind=BannerKind.TEXT,
            text=text,
            style=BannerStyle.model_validate(style or {}),
        )
        return store.add_banner(banner)
    except ValidationError as exc:
        raise LibraryError(_first_error(exc)) from None
    except BannerConflict as exc:
        raise LibraryError(str(exc)) from None


def find(store: Store, ref: str | int) -> Banner:
    try:
        return store.find_banner(str(ref))
    except BannerNotFound as exc:
        raise LibraryError(str(exc), 404, 2) from None


def _image_in_edits(store: Store, image: str) -> bool:
    for job in store.list_jobs(limit=1_000_000):
        folder = job.job_dir / "publish" / "edits"
        if not folder.is_dir():
            continue
        for p in folder.glob("clip_*.json"):
            try:
                if image in p.read_text(encoding="utf-8"):
                    return True
            except OSError:
                continue
    return False


def _drop_unused(store: Store, settings: Settings, image: str) -> bool:
    if store.banner_image_used(image) or _image_in_edits(store, image):
        return False
    (settings.data_dir / image).unlink(missing_ok=True)
    return True


def delete(store: Store, settings: Settings, ref: str | int) -> Banner:
    """Удаляет баннер из библиотеки; Reels с ним не меняются (FR-052)."""
    banner = store.delete_banner(find(store, ref).id or 0)
    if banner.image:
        _drop_unused(store, settings, banner.image)
    return banner


def placement(banner: Banner, **geometry: Any) -> BannerPlacement:
    """Копия баннера из библиотеки на Reel с местом и отрезком."""
    body = {
        "banner_id": banner.id,
        "kind": banner.kind,
        "image": banner.image,
        "text": banner.text,
        "style": banner.style,
    }
    body.update({k: v for k, v in geometry.items() if v is not None})
    try:
        return BannerPlacement.model_validate(body)
    except ValidationError as exc:
        raise LibraryError(_first_error(exc)) from None


def view(banner: Banner) -> dict[str, Any]:
    out = banner.model_dump(mode="json", exclude={"created_at"})
    out["image_url"] = f"/banner-image/{banner.id}" if banner.image else None
    return out


__all__ = [
    "LibraryError",
    "add_image",
    "add_text",
    "delete",
    "find",
    "image_dir",
    "placement",
    "view",
]
