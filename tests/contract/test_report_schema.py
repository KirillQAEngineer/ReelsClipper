"""report.json и candidates.json настоящего прогона валидны по JSON-схемам контракта (T023).

Прогон с боевыми порогами (ролик 5 мин, клипы 30–60 с), один раз на сессию.
Пресет x264 ``ultrafast``: схема отчёта от скорости кодирования не зависит, а ``medium``
тратил на вшивание субтитров около двух минут CI.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import jsonschema
import pytest

from reelsclipper.config import Settings
from reelsclipper.models import Job, JobStatus
from reelsclipper.store import Store
from tests.conftest import SyntheticVideo
from tests.harness import Harness, Notifications, make_adapters

# Все три теста делят один дорогой прогон: при pytest-xdist держим их на одном процессе.
pytestmark = pytest.mark.xdist_group("full_run")

CONTRACTS = Path(__file__).parents[2] / "docs" / "specs" / "001-link-to-clips" / "contracts"


def _schema(name: str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((CONTRACTS / name).read_text(encoding="utf-8"))
    return data


@pytest.fixture(scope="session")
def full_job(
    tmp_path_factory: pytest.TempPathFactory, video_factory: Callable[..., SyntheticVideo]
) -> Iterator[Job]:
    root = tmp_path_factory.mktemp("full")
    video = video_factory(duration_s=300.0, fps=24, width=320, height=180)
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        jobs_dir=root / "jobs",
        data_dir=root / "data",
        notify=False,
        llm_model="fake-llm",
        reel_preset="ultrafast",
    )
    with Store(settings.db_path) as store:
        h = Harness(settings, store, make_adapters(video), Notifications(), [])
        job = h.pipeline().run(h.new_job())
        yield job


def test_full_run_done(full_job: Job) -> None:
    assert full_job.status == JobStatus.DONE


def test_report_matches_schema(full_job: Job) -> None:
    report = json.loads((full_job.job_dir / "report.json").read_text(encoding="utf-8"))
    jsonschema.validate(
        report,
        _schema("report.schema.json"),
        format_checker=jsonschema.Draft202012Validator.FORMAT_CHECKER,
    )
    assert report["n_clips"] == 5
    assert all(30 <= c["duration_s"] <= 60 for c in report["clips"])


def test_candidates_match_schema(full_job: Job) -> None:
    data = json.loads((full_job.job_dir / "candidates.json").read_text(encoding="utf-8"))
    jsonschema.validate(data, _schema("candidates.schema.json"))
    assert len(data["candidates"]) == 8  # K = ceil(1.5 * 5)
    assert sum(c["selected"] for c in data["candidates"]) == 5
