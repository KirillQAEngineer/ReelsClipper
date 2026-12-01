"""Клиент TMDB на httpx.MockTransport (фича 004, R12, T046)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest

from reelsclipper.adapters.tmdb import TmdbClient, TmdbError, is_v4

V3 = "0123456789abcdef0123456789abcdef"
V4 = "eyJhbGciOiJIUzI1NiJ9.eyJhdWQiOiIwMTIzNDU2Nzg5YWJjZGVmIn0.c2lnbmF0dXJlLXNpZ25hdHVyZQ"

SEARCH = {
    "results": [
        {
            "id": 603,
            "title": "Матрица",
            "original_title": "The Matrix",
            "release_date": "1999-03-31",
            "poster_path": "/m.jpg",
        },
        {"id": 604, "title": "Матрица: Перезагрузка", "release_date": "", "poster_path": None},
        {"title": "без id"},
    ]
}
MOVIE = {
    "id": 603,
    "title": "Матрица",
    "original_title": "The Matrix",
    "release_date": "1999-03-31",
    "genres": [{"name": "боевик"}, {"name": "фантастика"}, {"name": "x"}, {"name": "y"}],
    "overview": "Хакер Нео узнаёт правду о мире.",
}
IMAGES = {
    "posters": [
        {
            "file_path": "/a.jpg",
            "iso_639_1": None,
            "width": 2000,
            "height": 3000,
            "vote_average": 5,
        },
        {"file_path": "/en.jpg", "iso_639_1": "en", "width": 2000, "height": 3000},
        {
            "file_path": "/b.jpg",
            "iso_639_1": None,
            "width": 1000,
            "height": 1500,
            "vote_average": 6,
        },
    ]
}


def _client(key: str, seen: list[httpx.Request], status: int = 200) -> TmdbClient:
    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        if status != 200:
            return httpx.Response(status, json={"status_message": f"bad {key}"})
        path = req.url.path
        body: Any
        if path.endswith("/search/movie"):
            body = SEARCH
        elif path.endswith("/images"):
            body = IMAGES
        elif path.startswith("/t/p/"):
            return httpx.Response(200, content=b"\xff\xd8poster")
        else:
            body = MOVIE
        return httpx.Response(200, json=body)

    return TmdbClient(key, transport=httpx.MockTransport(handler))


def test_key_kinds() -> None:
    assert is_v4(V4) and not is_v4(V3)
    seen: list[httpx.Request] = []
    _client(V3, seen).check()
    assert seen[-1].url.params["api_key"] == V3 and "authorization" not in seen[-1].headers
    _client(V4, seen).check()
    assert seen[-1].headers["authorization"] == f"Bearer {V4}"
    assert "api_key" not in seen[-1].url.params


def test_search_movie_and_textless_posters(tmp_path: Path) -> None:
    seen: list[httpx.Request] = []
    c = _client(V3, seen)
    hits = c.search("Матрица", 1999)
    assert seen[-1].url.params["year"] == "1999" and seen[-1].url.params["language"] == "ru-RU"
    assert [h.tmdb_id for h in hits] == [603, 604]
    assert hits[0].year == 1999 and hits[0].thumb and hits[0].thumb.endswith("/w185/m.jpg")
    assert hits[1].year is None and hits[1].thumb is None
    info = c.movie(603)
    assert info.title == "Матрица" and info.year == 1999 and len(info.genres) == 3
    assert info.overview == "Хакер Нео узнаёт правду о мире."
    posters = c.textless_posters(603)
    assert seen[-1].url.params["include_image_language"] == "null"
    assert [p.path for p in posters] == ["/b.jpg", "/a.jpg"]  # без надписей, по оценке
    out = c.download(posters[0], tmp_path / "p" / "tmdb_1.jpg")
    assert out.read_bytes().startswith(b"\xff\xd8") and "/w780/b.jpg" in str(seen[-1].url)


def test_errors_are_one_phrase_and_masked() -> None:
    with pytest.raises(TmdbError) as auth:
        _client(V3, [], status=401).check()
    assert auth.value.auth and V3 not in str(auth.value)
    with pytest.raises(TmdbError, match="ошибкой 500"):
        _client(V3, [], status=500).movie(1)

    def boom(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"no route {req.url}")

    c = TmdbClient(V3, transport=httpx.MockTransport(boom))
    with pytest.raises(TmdbError) as net:
        c.search("x")
    assert "TMDB недоступен" in str(net.value) and V3 not in str(net.value)
