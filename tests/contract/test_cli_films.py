"""Контракт команд ``film`` и ``run --content`` (фича 004, US8, contracts/cli.md)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import cv2
import numpy as np
import pytest
from typer.testing import CliRunner

from reelsclipper import films, secrets
from reelsclipper.adapters import tmdb
from reelsclipper.cli import app
from reelsclipper.config import load_settings
from reelsclipper.store import Store

KEY = "0123456789abcdef0123456789abcdef"


def _job(content: str = "other") -> Any:
    settings = load_settings()
    with Store(settings.db_path) as s:
        return s.create_job("https://youtu.be/film1", settings.jobs_dir, content_type=content)


def test_key_is_checked_hidden_and_removable(
    cli_env: dict[str, str], runner: CliRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    checked: list[str] = []

    class Client:
        def __init__(self, key: str) -> None:
            self.key = key

        def __enter__(self) -> Any:
            return self

        def __exit__(self, *a: object) -> None:
            pass

        def check(self) -> None:
            checked.append(self.key)
            if self.key != KEY:
                raise tmdb.TmdbError("Ключ TMDB не подошёл", auth=True)

    monkeypatch.setattr(tmdb, "TmdbClient", Client)
    bad = runner.invoke(app, ["film", "key"], input="wrong-key-123\n")
    assert bad.exit_code == 2 and secrets.get_tmdb_key() is None
    ok = runner.invoke(app, ["film", "key"], input=KEY + "\n")
    assert ok.exit_code == 0, ok.output
    assert KEY not in ok.output and secrets.get_tmdb_key() == KEY
    assert runner.invoke(app, ["film", "key", "--remove"]).exit_code == 0
    assert secrets.get_tmdb_key() is None


def test_search_without_key_and_manual_film_with_own_poster(
    cli_env: dict[str, str], runner: CliRunner, tmp_path: Path
) -> None:
    job = _job()
    res = runner.invoke(app, ["film", "search", job.id, "--query", "Брат"])
    assert res.exit_code == 2 and "Ключ TMDB не задан" in res.output
    assert runner.invoke(app, ["film", "set", job.id]).exit_code == 2
    out = runner.invoke(
        app,
        ["film", "set", job.id, "--title", "Брат", "--year", "1997", "--genres", "криминал,драма"],
    )
    assert out.exit_code == 0 and "Криминал / Драма · 1997" in out.output
    settings = load_settings()
    with Store(settings.db_path) as s:
        assert s.get_job(job.id).content_type.value == "film"  # стала фильмом
    poster = tmp_path / "p.png"
    cv2.imwrite(str(poster), np.full((900, 600, 3), 100, np.uint8))
    chosen = runner.invoke(app, ["film", "poster", job.id, "--file", str(poster)])
    assert chosen.exit_code == 0 and "соберутся при подготовке" in chosen.output
    listing = runner.invoke(app, ["film", "posters", job.id])
    assert listing.exit_code == 0 and " * 0  свой  600×900" in listing.output
    assert films.load_film(job) is not None and films.load_film(job).poster == 0  # type: ignore[union-attr]


def test_run_rejects_unknown_content(cli_env: dict[str, str], runner: CliRunner) -> None:
    res = runner.invoke(app, ["run", "https://youtu.be/x", "--content", "series"])
    assert res.exit_code == 2
