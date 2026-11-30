"""Воркеры окна выполняют те же команды, что CLI (FR-002, SC-006)."""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path

import pytest

from reelsclipper import cli, worker
from reelsclipper.config import load_settings
from reelsclipper.models import JobStatus, PublicationStatus
from reelsclipper.stages import Adapters
from reelsclipper.store import Store
from tests.conftest import SyntheticVideo
from tests.fakes import FakeInstagram
from tests.harness import make_adapters
from tests.publish_helpers import GOOD_PROBE, NOW, SECRET_TOKEN, connect, prepared_job

URL = "https://youtu.be/fakeVideo42"


def _spawn(data_dir: Path, op: worker.Op, args: dict[str, object], job: str | None) -> str:
    return worker.spawn(data_dir, op, args, job, spawner=lambda argv: os.getpid()).id


def test_run_worker_makes_same_clips_as_cli(
    cli_env: dict[str, str],
    use_adapters: Callable[[Adapters], None],
    video_factory: Callable[..., SyntheticVideo],
) -> None:
    use_adapters(make_adapters(video_factory(duration_s=60.0, fps=24)))
    settings = load_settings()
    wid = _spawn(settings.data_dir, "run", {"url": URL}, None)
    assert worker.execute(settings.data_dir, wid) == 0
    rec = worker.read(settings.data_dir, wid)
    assert rec is not None and rec.status == "done" and rec.job_id
    assert rec.message and rec.message.startswith("Готово за ")
    with Store(settings.db_path) as s:
        job = s.get_job(rec.job_id)
    assert job.status == JobStatus.DONE
    assert len(list((job.job_dir / "clips").glob("clip_*.mp4"))) == 5
    log = worker.log_path(settings.data_dir, wid).read_text("utf-8")
    assert log.startswith(f"$ reelsclipper run {URL}")


def test_publish_now_worker_publishes_once(
    cli_env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    ig = FakeInstagram()

    class _Probe:
        def probe(self, path: object) -> dict[str, object]:
            return GOOD_PROBE

    monkeypatch.setattr(cli, "make_instagram", lambda settings, token, user_id=None: ig)
    monkeypatch.setattr(cli, "make_adapters", lambda settings: Adapters(ffmpeg=_Probe()))
    monkeypatch.setattr(cli, "_now", lambda: NOW)
    import keyring

    keyring.set_password("reelsclipper", "instagram", SECRET_TOKEN)
    settings = load_settings()
    with Store(settings.db_path) as s:
        job = prepared_job(s, settings)
        connect(s, NOW)
        from reelsclipper import services

        pub = services.queue_add(s, settings, job, NOW)[0]
    first = _spawn(settings.data_dir, "publish_now", {"pub": pub.id}, job.id)
    second = _spawn(settings.data_dir, "publish_now", {"pub": pub.id}, job.id)
    assert worker.execute(settings.data_dir, first) == 0
    assert worker.execute(settings.data_dir, second) == 2  # уже вышла
    assert ig.published_count == 1
    with Store(settings.db_path) as s:
        assert s.get_publication(pub.id).status == PublicationStatus.PUBLISHED
    rec = worker.read(settings.data_dir, second)
    assert rec is not None and "уже вышла" in (rec.message or "")
