"""Фоновые операции окна (data-model.md › WorkerRun, research.md R3)."""

from __future__ import annotations

import multiprocessing
import os
import time
from datetime import timedelta
from pathlib import Path

import pytest

from reelsclipper import worker
from reelsclipper.locks import try_lock
from reelsclipper.models import utcnow


def _spawn(data_dir: Path, op: worker.Op = "run", **args: object) -> worker.WorkerRun:
    return worker.spawn(
        data_dir,
        op,
        args or {"url": "https://youtu.be/x"},
        None if op == "run" else "J",
        spawner=lambda argv: os.getpid(),
    )


def test_spawn_writes_record_and_argv(tmp_path: Path) -> None:
    seen: list[list[str]] = []
    run = worker.spawn(
        tmp_path,
        "run",
        {"url": "https://youtu.be/x", "pick": True},
        spawner=lambda a: seen.append(a) or 4242,
    )
    assert run.status == "waiting" and run.pid == 4242 and run.heavy
    assert seen[0][1:4] == ["-m", "reelsclipper.worker", run.id]
    rec = worker.read(tmp_path, run.id)
    assert rec is not None and rec.id == run.id and rec.args["pick"] is True


@pytest.mark.parametrize(
    ("op", "args", "expected"),
    [
        ("run", {"url": "U", "pick": True, "new": True}, ["run", "U", "--pick", "--new"]),
        ("resume", {}, ["resume", "J"]),
        ("stage", {"stage": "render", "force": True}, ["stage", "render", "J", "--force"]),
        ("pick", {"select": [3, 1, 5]}, ["pick", "J", "--select", "3,1,5"]),
        ("pick", {"default": True}, ["pick", "J", "--default"]),
        ("prepare", {}, ["stage", "prepare", "J"]),
        ("caption", {"clip": 2}, ["stage", "prepare", "J", "--force"]),
        ("publish_now", {"pub": 7}, ["queue", "now", "7"]),
        ("tg_send", {"pub": 7}, ["tg", "send", "7"]),
        ("tg_send", {"pub": 7, "again": True}, ["tg", "send", "7", "--again"]),
    ],
)
def test_cli_args(op: str, args: dict[str, object], expected: list[str]) -> None:
    assert worker.cli_args(op, args, "J") == expected


def test_publish_now_is_light() -> None:
    run = worker.WorkerRun(id="x", op="publish_now", heavy="publish_now" not in worker.LIGHT_OPS)
    assert run.heavy is False


def test_execute_success_and_failure_messages(tmp_path: Path) -> None:
    run = _spawn(tmp_path)

    def ok(argv: list[str]) -> int:
        print("Продолжаю задачу 20261130-120000-abcdef с этапа «нарезка»")
        print("Готово за 1 мин. Клипы: /x/clips")
        return 0

    assert worker.execute(tmp_path, run.id, invoke=ok) == 0
    done = worker.read(tmp_path, run.id)
    assert done is not None
    assert done.status == "done" and done.exit_code == 0
    assert done.job_id == "20261130-120000-abcdef"
    assert done.message == "Готово за 1 мин. Клипы: /x/clips"

    run2 = _spawn(tmp_path)

    def bad(argv: list[str]) -> int:
        import sys

        sys.stderr.write("Ролик короче 5 минут\n")
        return 4

    assert worker.execute(tmp_path, run2.id, invoke=bad) == 4
    failed = worker.read(tmp_path, run2.id)
    assert failed is not None and failed.status == "failed"
    assert failed.message == "Ролик короче 5 минут"


def test_waiting_selection_is_not_an_error(tmp_path: Path) -> None:
    run = _spawn(tmp_path)
    worker.execute(tmp_path, run.id, invoke=lambda argv: 3)
    rec = worker.read(tmp_path, run.id)
    assert rec is not None and rec.status == "done"
    assert "выбора" in (rec.message or "")


def test_log_masks_token(tmp_path: Path) -> None:
    from reelsclipper.secrets import remember

    remember("IGAAsuperSecretToken123456")
    run = _spawn(tmp_path)

    def leak(argv: list[str]) -> int:
        print("token=IGAAsuperSecretToken123456")
        return 0

    worker.execute(tmp_path, run.id, invoke=leak)
    log = worker.log_path(tmp_path, run.id).read_text("utf-8")
    assert "IGAAsuperSecretToken123456" not in log
    remember(None)


def _hold_heavy(path: str, ready: object, release: object) -> None:
    with try_lock(Path(path)):
        ready.set()  # type: ignore[attr-defined]
        release.wait(20)  # type: ignore[attr-defined]


def test_heavy_worker_waits_for_lock_light_does_not(tmp_path: Path) -> None:
    ctx = multiprocessing.get_context("spawn")
    ready, release = ctx.Event(), ctx.Event()
    holder = ctx.Process(
        target=_hold_heavy, args=(str(worker.heavy_lock_path(tmp_path)), ready, release)
    )
    holder.start()
    assert ready.wait(20)
    try:
        light = worker.spawn(
            tmp_path, "publish_now", {"pub": 1}, "J", spawner=lambda a: os.getpid()
        )
        assert worker.execute(tmp_path, light.id, invoke=lambda argv: 0) == 0

        heavy = _spawn(tmp_path)
        started: list[float] = []
        import threading

        t = threading.Thread(
            target=worker.execute,
            args=(tmp_path, heavy.id),
            kwargs={"invoke": lambda argv: started.append(time.monotonic()) or 0},
        )
        t.start()
        time.sleep(0.6)
        rec = worker.read(tmp_path, heavy.id)
        assert rec is not None and rec.status == "waiting" and not started
    finally:
        release.set()
        holder.join(20)
    t.join(20)
    rec = worker.read(tmp_path, heavy.id)
    assert rec is not None and rec.status == "done" and started


def test_reap_marks_dead_and_cleans_old(tmp_path: Path) -> None:
    dead = worker.write(tmp_path, worker.WorkerRun(id="a", op="run", status="running", pid=999999))
    old = worker.write(
        tmp_path,
        worker.WorkerRun(id="b", op="run", status="done", finished_at=utcnow() - timedelta(days=8)),
    )
    worker.reap(tmp_path)
    rec = worker.read(tmp_path, dead.id)
    assert rec is not None and rec.status == "interrupted"
    assert worker.read(tmp_path, old.id) is None


def test_find_active_matches_same_publication(tmp_path: Path) -> None:
    run = worker.spawn(tmp_path, "publish_now", {"pub": 5}, "J", spawner=lambda a: os.getpid())
    found = worker.find_active(tmp_path, "publish_now", pub=5)
    assert found is not None and found.id == run.id
    assert worker.find_active(tmp_path, "publish_now", pub=6) is None


@pytest.mark.skipif(not hasattr(os, "killpg"), reason="нужны группы процессов POSIX")
def test_stop_kills_worker_group_and_marks_it(tmp_path: Path) -> None:
    import subprocess
    import sys

    proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True
    )
    run = worker.write(
        tmp_path, worker.WorkerRun(id="w", op="publish_now", status="running", pid=proc.pid)
    )
    try:
        assert worker.stop(tmp_path, run, wait_s=5)
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait()
    rec = worker.read(tmp_path, "w")
    assert rec is not None and rec.status == "interrupted" and rec.message == "Отменено"
