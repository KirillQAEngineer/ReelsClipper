"""CLI ``banners`` и ``banner`` (фича 005, US6, contracts/cli.md › Баннеры).

Прожиг на настоящем видео проверяет ``tests/integration/test_banners_render.py``; здесь
``edits.set_banners`` подменён, чтобы проверить разбор аргументов, вывод и коды выхода.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from reelsclipper import edits
from reelsclipper.cli import app
from reelsclipper.config import load_settings
from reelsclipper.models import PublicationStatus
from reelsclipper.stages import atomic_write_json
from reelsclipper.stages.render import edit_path
from reelsclipper.store import Store
from tests.publish_helpers import NOW, trimmable_job
from tests.unit.test_banners_geometry import _png


@pytest.fixture
def saved(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    def fake_set(store, settings, adapters, job, index, placements, *, progress=None):  # type: ignore[no-untyped-def]
        warnings = edits.check_banners(job, settings, index, placements)
        calls.append({"index": index, "banners": placements})
        if progress:
            progress(f"Клип {index}: баннеры, субтитры и заголовок")
        from reelsclipper.models import ClipEdit

        auto = edits.auto_segment(job, settings, index)
        atomic_write_json(
            edit_path(job, index),
            ClipEdit(index=index, start_s=auto.start_s, end_s=auto.end_s, banners=placements),
        )
        return warnings

    monkeypatch.setattr(edits, "set_banners", fake_set)
    monkeypatch.setattr("reelsclipper.cli.make_adapters", lambda settings: None)
    return calls


def _job() -> Any:
    settings = load_settings()
    with Store(settings.db_path) as s:
        return trimmable_job(s, settings)


def test_library_add_list_delete(
    cli_env: dict[str, str], runner: CliRunner, tmp_path: Path
) -> None:
    png = tmp_path / "promo.png"
    png.write_bytes(_png(30, 10))
    res = runner.invoke(app, ["banners", "add-image", "Промо", str(png)])
    assert res.exit_code == 0 and "Добавлен баннер 1: Промо" in res.output
    txt = runner.invoke(
        app,
        [
            "banners",
            "add-text",
            "Скидка",
            "−20% по коду KINO",
            "--bg",
            "#000000",
            "--bg-opacity",
            "60",
            "--size",
            "l",
        ],
    )
    assert txt.exit_code == 0, txt.output
    listed = runner.invoke(app, ["banners", "list", "--json"])
    items = json.loads(listed.output)
    assert [b["name"] for b in items] == ["Промо", "Скидка"]
    assert items[1]["style"]["size"] == "L" and items[0]["kind"] == "image"
    assert "текст «−20% по коду KINO»" in runner.invoke(app, ["banners"]).output

    jpg = tmp_path / "x.jpg"
    jpg.write_bytes(b"\xff\xd8jpeg" * 10)
    assert runner.invoke(app, ["banners", "add-image", "J", str(jpg)]).exit_code == 2
    assert runner.invoke(app, ["banners", "add-text", "скидка", "x"]).exit_code == 2
    bad = runner.invoke(app, ["banners", "add-text", "C", "x", "--color", "red"])
    assert bad.exit_code == 2
    assert runner.invoke(app, ["banners", "delete", "Промо"]).exit_code == 0
    assert runner.invoke(app, ["banners", "delete", "Промо"]).exit_code == 2


def test_put_list_remove(
    cli_env: dict[str, str], runner: CliRunner, saved: list[dict[str, Any]], tmp_path: Path
) -> None:
    job = _job()
    runner.invoke(app, ["banners", "add-text", "Скидка", "−20%"])
    put = runner.invoke(
        app,
        [
            "banner",
            "put",
            job.id,
            "2",
            "скидка",
            "--x",
            "0.8",
            "--y",
            "0.85",
            "--width",
            "0.3",
            "--from",
            "1",
            "--to",
            "3",
        ],
    )
    assert put.exit_code == 0, put.output
    p = saved[-1]["banners"][0]
    assert (p.x, p.y, p.width, p.start_s, p.end_s) == (0.8, 0.85, 0.3, 1.0, 3.0)
    assert "Готово: на Reel 2 баннеров 1" in put.output
    whole = runner.invoke(app, ["banner", "put", job.id, "2", "1", "--y", "0.6"])
    assert whole.exit_code == 0 and len(saved[-1]["banners"]) == 2
    assert "Внимание: Баннер 2 закрывает субтитры" in whole.output

    listed = runner.invoke(app, ["banner", "list", job.id, "2"])
    assert "1. Скидка: x 0.8, y 0.85, ширина 0.3, с 1 по 3 с" in listed.output
    assert "2. Скидка: x 0.5, y 0.6, ширина 0.4, весь ролик" in listed.output
    rm = runner.invoke(app, ["banner", "remove", job.id, "2", "1"])
    assert rm.exit_code == 0 and len(saved[-1]["banners"]) == 1
    assert runner.invoke(app, ["banner", "remove", job.id, "2", "7"]).exit_code == 2

    assert runner.invoke(app, ["banner", "put", job.id, "2", "1", "--from", "1"]).exit_code == 2
    late = runner.invoke(app, ["banner", "put", job.id, "2", "1", "--from", "1", "--to", "9"])
    assert late.exit_code == 2 and "длится" in late.output
    assert runner.invoke(app, ["banner", "put", job.id, "2", "Нет"]).exit_code == 2


def test_published_reel_is_locked(
    cli_env: dict[str, str], runner: CliRunner, saved: list[dict[str, Any]]
) -> None:
    job = _job()
    runner.invoke(app, ["banners", "add-text", "Т", "Текст"])
    settings = load_settings()
    with Store(settings.db_path) as s:
        (pub,) = s.add_publications(job.id, [(1, NOW)])
        s.update_publication(
            pub.id, status=PublicationStatus.PUBLISHED, media_id="m", published_at=NOW
        )
    res = runner.invoke(app, ["banner", "put", job.id, "1", "Т"])
    assert res.exit_code == 4 and "опубликован" in res.output
    assert saved == []
