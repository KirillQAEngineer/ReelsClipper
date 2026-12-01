"""Фильм задачи и постеры (фича 004, US8, T048)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from reelsclipper import films
from reelsclipper.adapters.tmdb import MovieHit, MovieInfo, PosterRef, TmdbError
from reelsclipper.config import Settings
from reelsclipper.models import ContentType, FilmInfo
from reelsclipper.store import Store


@pytest.mark.parametrize(
    ("title", "query", "year"),
    [
        ("Матрица (1999) — лучшая сцена HD", "Матрица", 1999),
        ("Фильм «Брат» 1997 | отрывок", "Брат", 1997),
        ("Interstellar: docking scene 1080p", "Interstellar", None),
        ("Однажды в Голливуде [4K] 2019", "Однажды в Голливуде", 2019),
        ("", "", None),
    ],
)
def test_query_from_title(title: str, query: str, year: int | None) -> None:
    assert films.query_from_title(title) == (query, year)


def test_film_info_rules() -> None:
    f = FilmInfo(source="manual", title="  Брат  2 ", year=2000, genres=["криминал", "боевик", ""])
    assert f.title == "Брат 2" and f.genres == ["криминал", "боевик"]
    assert f.meta_line == "Криминал / Боевик · 2000"
    assert FilmInfo(source="manual", title="X").meta_line == ""
    with pytest.raises(ValueError):
        FilmInfo(source="manual", title="X", year=1700)


class FakeTmdb:
    def __init__(self, fail: bool = False) -> None:
        self.calls: list[tuple[str, Any]] = []
        self.fail = fail

    def search(self, query: str, year: int | None = None) -> list[MovieHit]:
        self.calls.append(("search", (query, year)))
        if self.fail:
            raise TmdbError("Ключ TMDB не подошёл", auth=True)
        if year:
            return []
        return [MovieHit(603, "Матрица", "The Matrix", 1999, None)]

    def movie(self, tmdb_id: int) -> MovieInfo:
        genres = ["боевик", "фантастика"]
        return MovieInfo(tmdb_id, "Матрица", "The Matrix", 1999, genres, "Про Нео")

    def textless_posters(self, tmdb_id: int) -> list[PosterRef]:
        return [PosterRef("/a.jpg", 780, 1170, 6.0), PosterRef("/b.jpg", 780, 1170, 5.0)]

    def download(self, ref: PosterRef, dest: Path) -> Path:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"\xff\xd8" + ref.path.encode())
        return dest

    def close(self) -> None:
        self.calls.append(("close", None))


@pytest.fixture
def job(settings: Settings, tmp_path: Path) -> Any:
    with Store(settings.db_path) as s:
        j = s.create_job("https://youtu.be/x", settings.jobs_dir, content_type="film")
        assert j.content_type == ContentType.FILM
        assert s.get_job(j.id).content_type == ContentType.FILM
    (j.job_dir / "source").mkdir(parents=True)
    (j.job_dir / "source" / "info.json").write_text(
        json.dumps({"title": "Матрица 1999 сцена"}), "utf-8"
    )
    return j


def test_search_confirm_and_posters(settings: Settings, job: Any, monkeypatch: Any) -> None:
    monkeypatch.setattr(films, "get_tmdb_key", lambda s: None)
    with pytest.raises(films.FilmsError) as no_key:
        films.search(settings, job)
    assert no_key.value.status == 412
    monkeypatch.setattr(films, "get_tmdb_key", lambda s: "k" * 32)
    fake = FakeTmdb()
    res = films.search(settings, job, client_factory=lambda k: fake)
    assert res["query"] == "Матрица" and res["results"][0]["tmdb_id"] == 603
    assert fake.calls[:2] == [("search", ("Матрица", 1999)), ("search", ("Матрица", None))]

    film = films.confirm_tmdb(settings, job, 603, client_factory=lambda k: fake)
    assert film.genres == ["боевик", "фантастика"] and films.load_film(job) == film
    assert film.overview == "Про Нео" and film.genre_line == "Боевик, фантастика"
    posters = films.fetch_posters(settings, job, client_factory=lambda k: fake)
    assert [p.file for p in posters] == ["publish/posters/tmdb_0.jpg", "publish/posters/tmdb_1.jpg"]
    again = films.fetch_posters(settings, job, client_factory=lambda k: FakeTmdb(fail=True))
    assert again == posters  # второй раз не качаются
    assert films.chosen_poster(job) is None
    films.choose(job, 1)
    chosen = films.chosen_poster(job)
    assert chosen is not None and chosen[0].name == "tmdb_1.jpg"
    with pytest.raises(films.FilmsError):
        films.choose(job, 9)

    bad = FakeTmdb(fail=True)
    with pytest.raises(films.FilmsError) as auth:
        films.search(settings, job, "x", client_factory=lambda k: bad)
    assert auth.value.status == 412


def test_manual_and_own_file(job: Any, tmp_path: Path) -> None:
    import cv2

    with pytest.raises(films.FilmsError):
        films.choose(job, 0)
    film = films.confirm_manual(job, "Брат", 1997, ["криминал"], "Данила   в Питере")
    assert film.source == "manual" and film.overview == "Данила в Питере"
    with pytest.raises(films.FilmsError) as empty:
        films.confirm_manual(job, "   ")
    assert empty.value.field == "title"

    small = tmp_path / "small.png"
    cv2.imwrite(str(small), np.zeros((300, 200, 3), np.uint8))
    with pytest.raises(films.FilmsError, match="узкая"):
        films.add_own(job, small)
    txt = tmp_path / "x.txt"
    txt.write_text("x")
    with pytest.raises(films.FilmsError):
        films.add_own(job, txt)
    broken = tmp_path / "broken.jpg"
    broken.write_bytes(b"nope")
    with pytest.raises(films.FilmsError, match="не похож"):
        films.add_own(job, broken)
    good = tmp_path / "good.png"
    cv2.imwrite(str(good), np.full((1200, 800, 3), 90, np.uint8))
    opt = films.add_own(job, good)
    assert opt.source == "own" and opt.width == 800 and (job.job_dir / opt.file).exists()
    films.choose(job, opt.k)
    chosen = films.chosen_poster(job)
    assert chosen is not None and chosen[1].title == "Брат"
