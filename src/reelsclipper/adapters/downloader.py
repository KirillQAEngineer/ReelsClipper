"""Загрузка ролика через yt-dlp (research.md R1, FR-002, FR-003)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from reelsclipper.errors import SourceRejected

FORMAT = "bv*[height>=720]+ba/bv*+ba/b"

_LOGIN = ("private video", "sign in", "age", "members-only", "login", "confirm you")
_GEO = ("not available in your country", "geo", "your country", "region")
_GONE = (
    "video unavailable",
    "removed",
    "does not exist",
    "not found",
    "404",
    "unsupported url",
    "is not a valid url",
    "no video formats",
)


def map_download_error(message: str) -> SourceRejected:
    """Текст ошибки yt-dlp → одна понятная фраза (contracts/cli.md «Тексты отказа»)."""
    low = message.lower()
    if any(k in low for k in _GEO):
        return SourceRejected.geo_blocked()
    if any(k in low for k in _LOGIN):
        return SourceRejected.login_required()
    if any(k in low for k in _GONE):
        return SourceRejected.not_found()
    first = message.strip().splitlines()[0] if message.strip() else "неизвестная ошибка"
    first = first.removeprefix("ERROR: ")
    return SourceRejected(f"Ролик недоступен: {first}")


def source_key(info: dict[str, Any]) -> str:
    extractor = str(info.get("extractor_key") or info.get("extractor") or "unknown").lower()
    return f"{extractor}:{info.get('id')}"


class YtDlpDownloader:
    def __init__(self) -> None:
        import yt_dlp

        self._yt_dlp = yt_dlp

    def _opts(self, **extra: Any) -> dict[str, Any]:
        return {"quiet": True, "no_warnings": True, "noprogress": True, "noplaylist": True} | extra

    def probe(self, url: str) -> dict[str, Any]:
        try:
            with self._yt_dlp.YoutubeDL(self._opts()) as ydl:
                info = ydl.extract_info(url, download=False)
                data: dict[str, Any] = ydl.sanitize_info(info)
        except self._yt_dlp.utils.DownloadError as exc:
            raise map_download_error(str(exc)) from exc
        return data

    def download(self, url: str, dest: Path) -> dict[str, Any]:
        dest.parent.mkdir(parents=True, exist_ok=True)
        opts = self._opts(
            format=FORMAT,
            outtmpl=str(dest.with_suffix(".%(ext)s")),
            merge_output_format="mp4",
            continuedl=True,
            postprocessors=[{"key": "FFmpegVideoRemuxer", "preferedformat": "mp4"}],
        )
        try:
            with self._yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=True)
                data: dict[str, Any] = ydl.sanitize_info(info)
        except self._yt_dlp.utils.DownloadError as exc:
            raise map_download_error(str(exc)) from exc
        if not dest.exists():
            raise SourceRejected("Ролик недоступен: файл после загрузки не найден")
        return data
