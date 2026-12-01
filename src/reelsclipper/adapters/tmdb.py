"""Клиент TMDB: поиск фильма, данные на русском, постеры без надписей (фича 004, R12).

Единственное сетевое обращение фичи 004, только для задач «Фильм» и только с ключом
владельца. Подходит v3 «API Key» (параметр ``api_key``) и v4 «API Read Access Token»
(заголовок ``Authorization: Bearer``). Ключ вырезается из текста ошибок (``secrets.mask``).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from reelsclipper.secrets import mask, remember

API = "https://api.themoviedb.org/3"
IMAGES = "https://image.tmdb.org/t/p"
POSTER_SIZE = "w780"
THUMB_SIZE = "w185"
LANGUAGE = "ru-RU"
MAX_RESULTS = 8
MAX_POSTERS = 6
TIMEOUT_S = 20.0


class TmdbError(RuntimeError):
    """Ошибка TMDB одной фразой; ``auth``: ключ не подошёл."""

    def __init__(self, message: str, *, auth: bool = False) -> None:
        super().__init__(mask(message))
        self.auth = auth


@dataclass(frozen=True)
class MovieHit:
    tmdb_id: int
    title: str
    original_title: str | None
    year: int | None
    thumb: str | None


@dataclass(frozen=True)
class MovieInfo:
    tmdb_id: int
    title: str
    original_title: str | None
    year: int | None
    genres: list[str] = field(default_factory=list)
    overview: str = ""


@dataclass(frozen=True)
class PosterRef:
    path: str
    width: int
    height: int
    vote: float


def _year(date: str | None) -> int | None:
    if date and len(date) >= 4 and date[:4].isdigit():
        y = int(date[:4])
        return y if 1888 <= y <= 2100 else None
    return None


def is_v4(key: str) -> bool:
    """Read Access Token v4 это JWT (три части через точку), ключ v3 это 32 hex."""
    return key.count(".") == 2 and len(key) > 40


class TmdbClient:
    def __init__(
        self, key: str, *, transport: httpx.BaseTransport | None = None, timeout: float = TIMEOUT_S
    ) -> None:
        remember(key)
        self.key = key
        headers = {"Accept": "application/json"}
        if is_v4(key):
            headers["Authorization"] = f"Bearer {key}"
        self._http = httpx.Client(headers=headers, transport=transport, timeout=timeout)

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> TmdbClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _get(self, path: str, **params: Any) -> dict[str, Any]:
        if not is_v4(self.key):
            params["api_key"] = self.key
        try:
            resp = self._http.get(f"{API}{path}", params=params)
        except httpx.HTTPError as exc:
            raise TmdbError(f"TMDB недоступен: {exc}") from None
        if resp.status_code == 401:
            raise TmdbError("Ключ TMDB не подошёл: проверь его в настройках TMDB", auth=True)
        if resp.status_code == 404:
            raise TmdbError("Фильм в TMDB не найден")
        if resp.status_code >= 400:
            raise TmdbError(f"TMDB ответил ошибкой {resp.status_code}")
        try:
            data = resp.json()
        except ValueError:
            raise TmdbError("TMDB вернул непонятный ответ") from None
        if not isinstance(data, dict):
            raise TmdbError("TMDB вернул непонятный ответ")
        return data

    def check(self) -> None:
        """Проверка ключа одним лёгким запросом."""
        self._get("/configuration")

    def search(self, query: str, year: int | None = None) -> list[MovieHit]:
        params: dict[str, Any] = {"query": query, "language": LANGUAGE, "include_adult": "false"}
        if year:
            params["year"] = year
        data = self._get("/search/movie", **params)
        hits = []
        for row in (data.get("results") or [])[:MAX_RESULTS]:
            if not isinstance(row, dict) or not row.get("id"):
                continue
            poster = row.get("poster_path")
            hits.append(
                MovieHit(
                    tmdb_id=int(row["id"]),
                    title=str(row.get("title") or row.get("original_title") or ""),
                    original_title=row.get("original_title"),
                    year=_year(row.get("release_date")),
                    thumb=f"{IMAGES}/{THUMB_SIZE}{poster}" if poster else None,
                )
            )
        return hits

    def movie(self, tmdb_id: int) -> MovieInfo:
        data = self._get(f"/movie/{tmdb_id}", language=LANGUAGE)
        genres = [str(g.get("name")) for g in data.get("genres") or [] if g.get("name")]
        return MovieInfo(
            tmdb_id=int(data.get("id") or tmdb_id),
            title=str(data.get("title") or data.get("original_title") or ""),
            original_title=data.get("original_title"),
            year=_year(data.get("release_date")),
            genres=genres[:3],
            overview=str(data.get("overview") or ""),
        )

    def textless_posters(self, tmdb_id: int) -> list[PosterRef]:
        """Постеры без языка (``iso_639_1 = null``): у TMDB это постеры без надписей."""
        data = self._get(f"/movie/{tmdb_id}/images", include_image_language="null")
        refs = [
            PosterRef(
                path=str(p["file_path"]),
                width=int(p.get("width") or 0),
                height=int(p.get("height") or 0),
                vote=float(p.get("vote_average") or 0),
            )
            for p in data.get("posters") or []
            if isinstance(p, dict) and p.get("file_path") and p.get("iso_639_1") is None
        ]
        refs.sort(key=lambda r: (-r.vote, -r.width))
        return refs[:MAX_POSTERS]

    def download(self, ref: PosterRef, dest: Path) -> Path:
        url = f"{IMAGES}/{POSTER_SIZE}{ref.path}"
        try:
            resp = self._http.get(url)
        except httpx.HTTPError as exc:
            raise TmdbError(f"Постер не скачался: {exc}") from None
        if resp.status_code != 200 or not resp.content:
            raise TmdbError(f"Постер не скачался: ответ {resp.status_code}")
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(dest.suffix + ".tmp")
        tmp.write_bytes(resp.content)
        tmp.replace(dest)
        return dest
