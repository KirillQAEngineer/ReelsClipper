"""Контракт команд ``templates`` и ``run --template`` (фича 004, contracts/cli.md)."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest
from typer.testing import CliRunner

from reelsclipper.cli import app
from reelsclipper.config import load_settings
from reelsclipper.stages import Adapters, read_json
from reelsclipper.stages.prepare import load_assets
from reelsclipper.store import Store
from tests.conftest import SyntheticVideo
from tests.fakes import FakeCaptionLLM
from tests.harness import make_adapters

URL = "https://youtu.be/fakeVideo42"


def ok(runner: CliRunner, *args: str) -> str:
    res = runner.invoke(app, list(args))
    assert res.exit_code == 0, res.output
    return res.stdout


def test_crud_flow(cli_env: dict[str, str], runner: CliRunner, tmp_path: Path) -> None:
    out = ok(runner, "templates", "list")
    assert "Аккаунт не подключён" in out and "* " in out and "Стандартный" in out

    out = ok(
        runner,
        "templates",
        "new",
        "Подкаст",
        "--caption",
        "{text}\\n\\nПодпишись\\n\\n{hashtags}",
        "--hashtags",
        "#подкаст бизнес",
        "--color",
        "#FFE600",
        "--position",
        "above_subs",
    )
    assert "Сохранён шаблон «Подкаст»" in out and "v1" in out
    data = json.loads(ok(runner, "templates", "show", "Подкаст", "--json"))
    assert data["caption_formula"] == "{text}\n\nПодпишись\n\n{hashtags}"
    assert data["hashtags"] == ["подкаст", "бизнес"]
    assert data["cover"]["text_color"] == "#FFE600"
    assert data["cover"]["position"] == "above_subs"

    out = ok(runner, "templates", "edit", "Подкаст", "--hook", "")
    assert "v2" in out
    assert json.loads(ok(runner, "templates", "show", "Подкаст", "--json"))["hook_formula"] == ""

    ok(runner, "templates", "copy", "Подкаст", "Подкаст 2")
    ok(runner, "templates", "rename", "Подкаст 2", "Короткий")
    assert "Основной шаблон: «Подкаст»" in ok(runner, "templates", "default", "Подкаст")
    res = runner.invoke(app, ["templates", "delete", "Подкаст"])
    assert res.exit_code == 2 and "Основной шаблон удалить нельзя" in res.stderr
    ok(runner, "templates", "delete", "Короткий")
    out = ok(runner, "templates", "list")
    assert "Короткий" not in out and "* " in out

    body = tmp_path / "t.json"
    body.write_text(json.dumps({"caption_formula": "{text}", "cover": {"size": "XL"}}), "utf-8")
    ok(runner, "templates", "new", "Из файла", "--file", str(body))
    assert (
        json.loads(ok(runner, "templates", "show", "Из файла", "--json"))["cover"]["size"] == "XL"
    )


@pytest.mark.parametrize(
    ("args", "needle"),
    [
        (["--caption", "{txt}"], "Неизвестное место подстановки {txt}"),
        (["--color", "жёлтый"], "cover.text_color"),
        (["--hook", "{hook} {hook}"], "{hook} в заголовке можно один раз"),
    ],
)
def test_bad_template_exit_2(
    cli_env: dict[str, str], runner: CliRunner, args: list[str], needle: str
) -> None:
    res = runner.invoke(app, ["templates", "new", "Плохой", *args])
    assert res.exit_code == 2
    assert needle in res.stderr


def test_duplicate_name(cli_env: dict[str, str], runner: CliRunner) -> None:
    res = runner.invoke(app, ["templates", "new", "Стандартный"])
    assert res.exit_code == 2 and "уже есть" in res.stderr


def test_warnings_go_to_stderr(cli_env: dict[str, str], runner: CliRunner) -> None:
    res = runner.invoke(app, ["templates", "new", "Без текста", "--caption", "Только своё"])
    assert res.exit_code == 0
    assert "Нет {text}" in res.stderr


@pytest.fixture
def adapters(
    use_adapters: Callable[[Adapters], None], video_factory: Callable[..., SyntheticVideo]
) -> Adapters:
    a = make_adapters(video_factory(duration_s=40.0, fps=24), llm=FakeCaptionLLM())
    use_adapters(a)
    return a


def test_run_with_template_and_apply(
    cli_env: dict[str, str], adapters: Adapters, runner: CliRunner
) -> None:
    ok(runner, "templates", "new", "CTA", "--caption", "{text}\\n\\nПодпишись")
    ok(runner, "run", URL, "--template", "CTA")
    with Store(load_settings().db_path) as store:
        job = store.last_job()
        assert job is not None
        assert read_json(job.job_dir / "publish" / "template.json")["name"] == "CTA"
        assert all(a.caption.endswith("Подпишись") for a in load_assets(job))

    out = ok(runner, "templates", "apply", "last", "--template", "Стандартный")
    assert "Шаблон «Стандартный» применён" in out and "пересобрано видео 0" in out
    with Store(load_settings().db_path) as store:
        job = store.last_job()
        assert job is not None
        assert all("Подпишись" not in a.caption for a in load_assets(job))

    res = runner.invoke(app, ["run", URL, "--new", "--template", "Нет такого"])
    assert res.exit_code == 2 and "Шаблон не найден" in res.stderr


def test_preview_on_sample(cli_env: dict[str, str], runner: CliRunner, tmp_path: Path) -> None:
    import shutil

    if shutil.which("ffmpeg") is None:
        pytest.skip("ffmpeg не установлен")
    out_file = tmp_path / "cover.jpg"
    out = ok(runner, "templates", "preview", "Стандартный", "--out", str(out_file))
    assert "Описание:" in out and "Символов" in out and str(out_file) in out
    assert out_file.read_bytes()[:2] == b"\xff\xd8"
    res = runner.invoke(app, ["templates", "preview", "Стандартный", "--clip", "1"])
    assert res.exit_code == 2
