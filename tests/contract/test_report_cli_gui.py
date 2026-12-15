"""Отчёт в окне и в CLI (этап 3, A7, #156)."""

from __future__ import annotations

import zipfile
from pathlib import Path

from typer.testing import CliRunner

from reelsclipper.cli import app as cli_app
from reelsclipper.config import Settings
from reelsclipper.gui.server import GuiContext, make_app
from tests.cli_fixtures import cli_env as cli_env
from tests.gui_client import TOKEN, call
from tests.publish_helpers import NOW


def test_gui_report_button(settings: Settings, tmp_path: Path) -> None:
    shown: list[Path] = []
    ctx = GuiContext(
        token=TOKEN,
        settings_loader=lambda: settings,
        now=lambda: NOW,
        workdir=tmp_path,
        revealer=shown.append,
    )
    app = make_app(ctx)
    res = call(app, "POST", "/api/report")
    assert res.status == 200 and res.json["name"].startswith("report-")
    assert shown == [Path(res.json["path"])] and shown[0].is_file()
    assert zipfile.is_zipfile(shown[0])
    assert call(app, "POST", "/api/report", token="wrong").status == 403


def test_cli_report(cli_env: dict[str, str], tmp_path: Path) -> None:
    res = CliRunner().invoke(cli_app, ["report", "--out", str(tmp_path / "r")])
    assert res.exit_code == 0, res.output
    (zip_path,) = (tmp_path / "r").glob("report-*.zip")
    assert str(zip_path) in res.output.replace("\n", "")
    assert "вырезаны" in res.output
