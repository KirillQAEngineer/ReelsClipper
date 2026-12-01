"""Фильм задачи и постеры для обложки (фича 004, US8, research.md R12).

Общая логика CLI и окна: предложить фильм по названию ролика, подтвердить его (из TMDB
или вручную), скачать постеры без надписей, добавить свой файл, выбрать постер. Этап
``prepare`` берёт выбранный постер через :func:`chosen_poster`.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any

from reelsclipper.config import Settings
from reelsclipper.models import ContentType, FilmInfo, Job, PosterOption
from reelsclipper.secrets import get_tmdb_key
from reelsclipper.stages import atomic_write_json, read_json

MIN_OWN_WIDTH = 600
OWN_SUFFIXES = (".jpg", ".jpeg", ".png", ".webp")
_NOISE = re.compile(
    r"\b(фильм|сцена|отрывок|момент|трейлер|смотреть|онлайн|полностью|лучшие|моменты|"
    r"full|movie|scene|clip|trailer|official|hd|4k|1080p|720p|2160p|uhd|rus|eng)\b",
    re.IGNORECASE,
)
_BRACKETS = re.compile(r"[\(\[\{].*?[\)\]\}]")
_QUOTED = re.compile(r"[«\"“](.+?)[»\"”]")
_YEAR = re.compile(r"\b(19[0-9]{2}|20[0-9]{2})\b")


class FilmsError(Exception):
    """Ошибка одной фразой; ``status`` для окна (412 нет ключа, 422 неверные данные)."""

    def __init__(self, message: str, field: str | None = None, status: int = 422) -> None:
        super().__init__(message)
        self.message = message
        self.field = field
        self.status = status


ClientFactory = Callable[[str], Any]


def _default_client(key: str) -> Any:
    from reelsclipper.adapters.tmdb import TmdbClient

    return TmdbClient(key)


# --- пути ---------------------------------------------------------------------------


def film_path(job: Job) -> Path:
    return job.job_dir / "publish" / "film.json"


def posters_dir(job: Job) -> Path:
    return job.job_dir / "publish" / "posters"


def posters_index(job: Job) -> Path:
    return posters_dir(job) / "index.json"


def load_film(job: Job) -> FilmInfo | None:
    path = film_path(job)
    if not path.exists():
        return None
    try:
        return FilmInfo.model_validate(read_json(path))
    except (OSError, ValueError):
        return None


def load_posters(job: Job) -> list[PosterOption]:
    path = posters_index(job)
    if not path.exists():
        return []
    try:
        rows = read_json(path)
    except (OSError, ValueError):
        return []
    out = [PosterOption.model_validate(r) for r in rows if isinstance(r, dict)]
    return [p for p in out if (job.job_dir / p.file).exists()]


def _save_posters(job: Job, posters: list[PosterOption]) -> None:
    posters_dir(job).mkdir(parents=True, exist_ok=True)
    atomic_write_json(posters_index(job), [p.model_dump(mode="json") for p in posters])


def _save_film(job: Job, film: FilmInfo) -> FilmInfo:
    film_path(job).parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(film_path(job), film)
    return film


# --- запрос и поиск -------------------------------------------------------------------


def query_from_title(title: str) -> tuple[str, int | None]:
    """Название ролика → (запрос к TMDB, год). Служебные слова и скобки убираются."""
    year_match = _YEAR.findall(title)
    year = int(year_match[-1]) if year_match else None
    quoted = _QUOTED.search(title)
    text = quoted.group(1) if quoted else _BRACKETS.sub(" ", title)
    text = _YEAR.sub(" ", text)
    text = re.split(r"\s[|—–/]\s|\s-\s|:\s", text)[0]
    text = _NOISE.sub(" ", text)
    text = re.sub(r"[^\w\s'’.-]", " ", text)
    text = " ".join(text.split()).strip(" .-")
    return text, year


def source_title(job: Job) -> str:
    path = job.job_dir / "source" / "info.json"
    try:
        info = read_json(path)
    except (OSError, ValueError):
        return ""
    return str(info.get("title") or "") if isinstance(info, dict) else ""


def tmdb_key(settings: Settings) -> str:
    key = get_tmdb_key(settings)
    if not key:
        raise FilmsError(
            "Ключ TMDB не задан: добавь его в «Настройках» или командой reelsclipper film key",
            "tmdb",
            412,
        )
    return key


def _tmdb_call(fn: Callable[[], Any]) -> Any:
    from reelsclipper.adapters.tmdb import TmdbError

    try:
        return fn()
    except TmdbError as exc:
        raise FilmsError(str(exc), "tmdb", 412 if exc.auth else 502) from None


def search(
    settings: Settings,
    job: Job,
    query: str | None = None,
    client_factory: ClientFactory = _default_client,
) -> dict[str, Any]:
    """Совпадения TMDB; без ``query`` запрос из названия исходного ролика."""
    year = None
    if not query or not query.strip():
        query, year = query_from_title(source_title(job))
    if not query:
        return {"query": "", "results": []}
    client = client_factory(tmdb_key(settings))
    try:
        hits = _tmdb_call(lambda: client.search(query, year))
        if not hits and year:
            hits = _tmdb_call(lambda: client.search(query))
    finally:
        client.close()
    return {
        "query": query,
        "results": [
            {
                "tmdb_id": h.tmdb_id,
                "title": h.title,
                "original_title": h.original_title,
                "year": h.year,
                "thumb": h.thumb,
            }
            for h in hits
        ],
    }


def confirm_tmdb(
    settings: Settings, job: Job, tmdb_id: int, client_factory: ClientFactory = _default_client
) -> FilmInfo:
    client = client_factory(tmdb_key(settings))
    try:
        info = _tmdb_call(lambda: client.movie(tmdb_id))
    finally:
        client.close()
    old = load_film(job)
    if old is None or old.tmdb_id != info.tmdb_id:
        _save_posters(job, [p for p in load_posters(job) if p.source == "own"])
    film = FilmInfo(
        source="tmdb",
        tmdb_id=info.tmdb_id,
        title=info.title or "Без названия",
        original_title=info.original_title,
        year=info.year,
        genres=info.genres,
        overview=info.overview,
        poster=old.poster if old is not None and old.tmdb_id == info.tmdb_id else None,
    )
    return _save_film(job, film)


def confirm_manual(
    job: Job,
    title: str,
    year: int | None = None,
    genres: list[str] | None = None,
    overview: str = "",
) -> FilmInfo:
    from pydantic import ValidationError

    old = load_film(job)
    try:
        film = FilmInfo(
            source="manual",
            title=title,
            year=year,
            genres=genres or [],
            overview=overview,
            poster=old.poster if old is not None else None,
        )
    except ValidationError as exc:
        err = exc.errors()[0]
        loc = str((err.get("loc") or ("title",))[0])
        raise FilmsError(str(err.get("msg")).removeprefix("Value error, "), loc) from None
    if old is not None and old.source == "tmdb":
        _save_posters(job, [p for p in load_posters(job) if p.source == "own"])
        film = film.model_copy(update={"poster": None})
    return _save_film(job, film)


# --- постеры --------------------------------------------------------------------------


def _next_k(posters: list[PosterOption]) -> int:
    return max((p.k for p in posters), default=-1) + 1


def fetch_posters(
    settings: Settings, job: Job, client_factory: ClientFactory = _default_client
) -> list[PosterOption]:
    """Постеры без надписей из TMDB (до 6) плюс свои файлы. Скачиваются один раз."""
    film = load_film(job)
    posters = load_posters(job)
    if film is None or film.source != "tmdb" or film.tmdb_id is None:
        return posters
    if any(p.source == "tmdb" for p in posters):
        return posters
    client = client_factory(tmdb_key(settings))
    try:
        refs = _tmdb_call(lambda: client.textless_posters(film.tmdb_id or 0))
        for ref in refs:
            k = _next_k(posters)
            dest = posters_dir(job) / f"tmdb_{k}.jpg"
            _tmdb_call(partial(client.download, ref, dest))
            posters.append(
                PosterOption(
                    k=k,
                    file=dest.relative_to(job.job_dir).as_posix(),
                    source="tmdb",
                    width=ref.width,
                    height=ref.height,
                    vote=ref.vote,
                )
            )
    finally:
        client.close()
    _save_posters(job, posters)
    return posters


def add_own(job: Job, src: Path) -> PosterOption:
    """Свой постер: JPEG/PNG/WebP шириной от 600 px, сохраняется как JPEG."""
    import cv2

    if src.suffix.lower() not in OWN_SUFFIXES:
        raise FilmsError("Нужна картинка JPEG, PNG или WebP", "file")
    image = cv2.imread(str(src), cv2.IMREAD_COLOR)
    if image is None:
        raise FilmsError("Файл не похож на картинку", "file")
    h, w = image.shape[:2]
    if w < MIN_OWN_WIDTH:
        raise FilmsError(f"Картинка узкая: {w} px, нужно от {MIN_OWN_WIDTH}", "file")
    posters = load_posters(job)
    k = _next_k(posters)
    dest = posters_dir(job) / f"own_{k}.jpg"
    dest.parent.mkdir(parents=True, exist_ok=True)
    if not cv2.imwrite(str(dest), image, [cv2.IMWRITE_JPEG_QUALITY, 92]):
        raise FilmsError("Не удалось сохранить картинку", "file")
    option = PosterOption(
        k=k, file=dest.relative_to(job.job_dir).as_posix(), source="own", width=w, height=h
    )
    _save_posters(job, [*posters, option])
    return option


def choose(job: Job, k: int | None) -> FilmInfo:
    film = load_film(job)
    if film is None:
        raise FilmsError("Сначала подтверди фильм", "film")
    if k is not None and not any(p.k == k for p in load_posters(job)):
        raise FilmsError(f"Нет постера {k}", "k")
    return _save_film(job, film.model_copy(update={"poster": k}))


def chosen_poster(job: Job) -> tuple[Path, FilmInfo] | None:
    """Постер для обложки Reels задачи «Фильм», если фильм подтверждён и постер выбран."""
    if job.content_type != ContentType.FILM:
        return None
    film = load_film(job)
    if film is None or film.poster is None:
        return None
    for p in load_posters(job):
        if p.k == film.poster:
            return job.job_dir / p.file, film
    return None


def poster_cover(job: Job, ffmpeg: Any, option: PosterOption) -> Path | None:
    """Готовая обложка из постера с названием, жанром и годом (для выбора в окне)."""
    import hashlib

    from reelsclipper.assets import FONT_FAMILY
    from reelsclipper.core.subtitles import build_film_ass
    from reelsclipper.stages.prepare import _workdir

    film = load_film(job)
    if film is None:
        return None
    ass = build_film_ass(film.title, film.meta_line, FONT_FAMILY)
    digest = hashlib.sha256(f"{option.file}\0{ass}".encode()).hexdigest()[:10]
    dest = posters_dir(job) / f"cover_{option.k}_{digest}.jpg"
    if dest.exists():
        return dest
    for old in posters_dir(job).glob(f"cover_{option.k}_*.jpg"):
        old.unlink(missing_ok=True)
    work = _workdir(job)
    name = f"poster_{option.k}.ass"
    (work / name).write_text(ass, encoding="utf-8")
    ffmpeg.render_poster_cover(job.job_dir / option.file, name, work, dest)
    return dest if dest.exists() else None
