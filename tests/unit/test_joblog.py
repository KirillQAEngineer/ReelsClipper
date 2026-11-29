from __future__ import annotations

import io
import logging
from pathlib import Path

from rich.console import Console

from reelsclipper.joblog import JobLog, read_events


def test_jsonl_records(tmp_path: Path) -> None:
    with JobLog(tmp_path / "job") as log:
        log.info("download.start", stage="download", url="https://youtu.be/x")
        log.warning("llm.unavailable", stage="select")
        try:
            raise ValueError("boom")
        except ValueError:
            log.log(logging.ERROR, "render.error", "render", exc_info=True, clip=3)
    events = read_events(tmp_path / "job" / "job.log")
    assert [e["event"] for e in events] == ["download.start", "llm.unavailable", "render.error"]
    first = events[0]
    assert first["level"] == "info"
    assert first["stage"] == "download"
    assert first["url"] == "https://youtu.be/x"
    assert first["ts"].endswith("Z")
    assert events[2]["clip"] == 3 and "boom" in events[2]["exc"]


def test_console_short_lines(tmp_path: Path) -> None:
    buf = io.StringIO()
    with JobLog(tmp_path, console=Console(file=buf, width=120)) as log:
        log.info("x", message="[1/6] Загрузка ........ готово")
        log.info("y")  # без message в терминал ничего
    assert buf.getvalue().strip() == "[1/6] Загрузка ........ готово"


def test_appends_across_instances(tmp_path: Path) -> None:
    with JobLog(tmp_path) as log:
        log.info("a")
    with JobLog(tmp_path) as log:
        log.info("b")
    assert [e["event"] for e in read_events(tmp_path / "job.log")] == ["a", "b"]


def test_read_missing_log(tmp_path: Path) -> None:
    assert read_events(tmp_path / "nope.log") == []
