"""Фоновые операции окна приложения (фича 003, research.md R3, data-model.md › WorkerRun).

Окно запускает ``python -m reelsclipper.worker <id>`` отдельным процессом в новой сессии:
процесс переживает закрытие окна, работает с пониженным приоритетом и ждёт общую
блокировку ``heavy.lock``, чтобы тяжёлая работа шла по одной. Сама операция это та же
команда CLI, выполненная в этом процессе, поэтому результат совпадает с терминалом.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import secrets
import subprocess
import sys
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Literal, TextIO

from pydantic import BaseModel, Field

from reelsclipper.locks import wait_lock
from reelsclipper.models import UtcDatetime, utcnow
from reelsclipper.secrets import mask

Op = Literal[
    "run",
    "resume",
    "stage",
    "pick",
    "prepare",
    "caption",
    "publish_now",
    "also",
    "tg_send",
    "yt_send",
    "tt_send",
    "template",
    "trim",
    "banners",
    "upload",
    "chat",
]
Status = Literal["waiting", "running", "done", "failed", "interrupted"]
ACTIVE: tuple[Status, ...] = ("waiting", "running")
LIGHT_OPS: tuple[str, ...] = ("publish_now", "tg_send", "yt_send", "tt_send")
KEEP_DONE = timedelta(days=7)
EXIT_WAITING = 3

LABELS = {
    "run": "Нарезка",
    "template": "Применение шаблона",
    "resume": "Продолжение",
    "stage": "Этап",
    "pick": "Нарезка выбранных",
    "prepare": "Подготовка к публикации",
    "caption": "Пересборка клипа",
    "publish_now": "Публикация",
    "also": "Reel для другого аккаунта",
    "tg_send": "Отправка в Telegram",
    "yt_send": "Отправка на YouTube",
    "tt_send": "Отправка в TikTok",
    "trim": "Обрезка Reel",
    "banners": "Баннеры Reel",
    "upload": "Свой ролик",
    "chat": "Ответ помощника",
}


class WorkerRun(BaseModel):
    id: str
    op: Op
    job_id: str | None = None
    args: dict[str, Any] = Field(default_factory=dict)
    heavy: bool = True
    status: Status = "waiting"
    pid: int | None = None
    created_at: UtcDatetime = Field(default_factory=utcnow)
    started_at: UtcDatetime | None = None
    finished_at: UtcDatetime | None = None
    exit_code: int | None = None
    message: str | None = None


def workers_dir(data_dir: Path) -> Path:
    return data_dir / "workers"


def record_path(data_dir: Path, worker_id: str) -> Path:
    return workers_dir(data_dir) / f"{worker_id}.json"


def log_path(data_dir: Path, worker_id: str) -> Path:
    return workers_dir(data_dir) / f"{worker_id}.log"


def heavy_lock_path(data_dir: Path) -> Path:
    return data_dir / "heavy.lock"


def new_id(now: datetime | None = None) -> str:
    return f"{(now or datetime.now()):%Y%m%d-%H%M%S}-{secrets.token_hex(3)}"


def write(data_dir: Path, run: WorkerRun) -> WorkerRun:
    path = record_path(data_dir, run.id)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(run.model_dump_json(indent=2), encoding="utf-8")
    os.replace(tmp, path)
    return run


def read(data_dir: Path, worker_id: str) -> WorkerRun | None:
    try:
        return WorkerRun.model_validate_json(record_path(data_dir, worker_id).read_text("utf-8"))
    except (OSError, ValueError):
        return None


def update(data_dir: Path, worker_id: str, **fields: Any) -> WorkerRun | None:
    run = read(data_dir, worker_id)
    if run is None:
        return None
    return write(data_dir, run.model_copy(update=fields))


def pid_alive(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    # Зомби (процесс завершился, но родитель не забрал код) считается мёртвым.
    try:
        waited, _ = os.waitpid(pid, os.WNOHANG)
    except (ChildProcessError, OSError):
        return True
    return waited == 0


def list_runs(data_dir: Path) -> list[WorkerRun]:
    """Все записи, новые первыми."""
    d = workers_dir(data_dir)
    if not d.exists():
        return []
    runs = []
    for path in d.glob("*.json"):
        run = read(data_dir, path.stem)
        if run is not None:
            runs.append(run)
    return sorted(runs, key=lambda r: r.created_at, reverse=True)


def reap(data_dir: Path, now: datetime | None = None) -> list[WorkerRun]:
    """Мёртвые ``waiting``/``running`` → ``interrupted``; старые ``done`` удаляются."""
    now = now or utcnow()
    changed = []
    for run in list_runs(data_dir):
        if run.status in ACTIVE and not pid_alive(run.pid):
            changed.append(
                write(
                    data_dir,
                    run.model_copy(
                        update={
                            "status": "interrupted",
                            "finished_at": now,
                            "message": "Прервано: процесс завершился",
                        }
                    ),
                )
            )
        elif run.status == "done" and run.finished_at and now - run.finished_at > KEEP_DONE:
            record_path(data_dir, run.id).unlink(missing_ok=True)
            log_path(data_dir, run.id).unlink(missing_ok=True)
    return changed


def forget(data_dir: Path, worker_id: str) -> None:
    """Убирает запись воркера и его лог (кнопка «Убрать» у упавшего запуска)."""
    record_path(data_dir, worker_id).unlink(missing_ok=True)
    log_path(data_dir, worker_id).unlink(missing_ok=True)


def cli_args(op: str, args: dict[str, Any], job_id: str | None) -> list[str]:
    """Команда CLI для операции (contracts/cli.md)."""
    if op == "run":
        out = ["run", str(args["url"])]
        if args.get("pick"):
            out.append("--pick")
        if args.get("new"):
            out.append("--new")
        if args.get("template") is not None:
            out += ["--template", str(int(args["template"]))]
        if args.get("content") == "film":
            out += ["--content", "film"]
        return out
    if op == "chat":
        return ["chat", "ask", "--text", str(args["question"])]
    if job_id is None:
        raise ValueError(f"операции {op} нужна задача")
    if op == "resume":
        return ["resume", job_id]
    if op == "upload":
        # Свой ролик: обработка и публикация по выбору при загрузке (source/upload.json).
        return ["upload", "--job", job_id]
    if op == "stage":
        out = ["stage", str(args["stage"]), job_id]
        if args.get("force"):
            out.append("--force")
        return out
    if op == "pick":
        if args.get("default"):
            return ["pick", job_id, "--default"]
        return ["pick", job_id, "--select", ",".join(str(int(i)) for i in args["select"])]
    if op == "prepare":
        return ["stage", "prepare", job_id] + (["--force"] if args.get("force") else [])
    if op == "caption":
        # Текст уже сохранён окном; этап prepare перекодирует только изменённый клип.
        return ["stage", "prepare", job_id, "--force"]
    if op == "template":
        out = ["templates", "apply", job_id]
        if args.get("template") is not None:
            out += ["--template", str(int(args["template"]))]
        return out
    if op == "publish_now":
        return ["queue", "now", str(int(args["pub"]))]
    if op == "also":
        return ["queue", "also", str(int(args["pub"])), str(int(args["account"]))]
    if op == "tg_send":
        out = ["tg", "send", str(int(args["pub"]))]
        return [*out, "--again"] if args.get("again") else out
    if op == "yt_send":
        out = ["yt", "send", str(int(args["pub"]))]
        return [*out, "--again"] if args.get("again") else out
    if op == "tt_send":
        out = ["tt", "send", str(int(args["pub"]))]
        return [*out, "--again"] if args.get("again") else out
    if op == "trim":
        out = ["trim", job_id, str(int(args["clip"]))]
        if args.get("reset"):
            return [*out, "--reset"]
        out += ["--start", f"{float(args['start_s']):.3f}", "--end", f"{float(args['end_s']):.3f}"]
        if args.get("snap") is False:
            out.append("--exact")
        return out
    if op == "banners":
        data = json.dumps(args.get("banners") or [], ensure_ascii=False, separators=(",", ":"))
        return ["banner", "set", job_id, str(int(args["clip"])), "--data", data]
    raise ValueError(f"неизвестная операция: {op}")


# --- запуск из окна -------------------------------------------------------------------


Spawner = Callable[[list[str]], int]


def _default_spawner(argv: list[str]) -> int:
    proc = subprocess.Popen(
        argv,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        close_fds=True,
    )
    return proc.pid


def spawn(
    data_dir: Path,
    op: Op,
    args: dict[str, Any] | None = None,
    job_id: str | None = None,
    spawner: Spawner | None = None,
) -> WorkerRun:
    """Записывает WorkerRun и запускает процесс воркера."""
    args = dict(args or {})
    run = WorkerRun(
        id=new_id(), op=op, job_id=job_id, args=args, heavy=op not in LIGHT_OPS, status="waiting"
    )
    cli_args(op, args, job_id or ("-" if op != "run" else None))  # проверка аргументов
    write(data_dir, run)
    argv = [sys.executable, "-m", "reelsclipper.worker", run.id, "--data-dir", str(data_dir)]
    pid = (spawner or _default_spawner)(argv)
    return write(data_dir, run.model_copy(update={"pid": pid}))


def find_active(data_dir: Path, op: str, **match: Any) -> WorkerRun | None:
    """Живой воркер той же операции с теми же аргументами (защита от двойного нажатия)."""
    for run in list_runs(data_dir):
        if run.op != op or run.status not in ACTIVE or not pid_alive(run.pid):
            continue
        if all(
            run.args.get(k) == v or (k == "job_id" and run.job_id == v) for k, v in match.items()
        ):
            return run
    return None


def stop(data_dir: Path, run: WorkerRun, wait_s: float = 5.0) -> bool:
    """Останавливает воркер (его группу процессов) и помечает его отменённым."""
    import signal

    if not pid_alive(run.pid):
        return True
    assert run.pid is not None
    try:
        if hasattr(os, "killpg"):
            os.killpg(run.pid, signal.SIGTERM)
        else:  # pragma: no cover - Windows
            os.kill(run.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        pass
    deadline = time.monotonic() + wait_s
    while pid_alive(run.pid) and time.monotonic() < deadline:
        time.sleep(0.1)
    stopped = not pid_alive(run.pid)
    if stopped:
        update(data_dir, run.id, status="interrupted", message="Отменено", finished_at=utcnow())
    return stopped


# --- процесс воркера ------------------------------------------------------------------


class _MaskingWriter(io.TextIOBase):
    """Пишет в лог воркера, вырезая токены (FR-012)."""

    def __init__(self, target: TextIO) -> None:
        self._target = target
        self.lines: list[str] = []

    def write(self, s: str) -> int:
        clean = mask(s)
        self._target.write(clean)
        self._target.flush()
        self.lines.extend(x.strip() for x in clean.splitlines() if x.strip())
        del self.lines[:-20]
        return len(s)

    def flush(self) -> None:
        self._target.flush()


def _job_from_output(lines: list[str]) -> str | None:
    import re

    for line in lines:
        m = re.search(r"\b(\d{8}-\d{6}-[0-9a-f]{6})\b", line)
        if m:
            return m.group(1)
    return None


def execute(
    data_dir: Path, worker_id: str, invoke: Callable[[list[str]], int] | None = None
) -> int:
    """Тело процесса воркера: приоритет, блокировка, команда CLI, итог в записи."""
    run = read(data_dir, worker_id)
    if run is None:
        return 2
    with contextlib.suppress(OSError, AttributeError):
        os.nice(10)
    run = write(data_dir, run.model_copy(update={"pid": os.getpid()}))
    lock = wait_lock(heavy_lock_path(data_dir)) if run.heavy else contextlib.nullcontext()
    log_file = log_path(data_dir, worker_id).open("a", encoding="utf-8")
    writer = _MaskingWriter(log_file)
    code = 1
    try:
        with lock:
            write(data_dir, run.model_copy(update={"status": "running", "started_at": utcnow()}))
            argv = cli_args(run.op, run.args, run.job_id)
            writer.write("$ reelsclipper " + " ".join(argv) + "\n")
            with contextlib.redirect_stdout(writer), contextlib.redirect_stderr(writer):
                code = (invoke or invoke_cli)(argv)
    except BaseException as exc:  # процесс должен записать итог при любой ошибке
        writer.write(f"{type(exc).__name__}: {exc}\n")
        code = 130 if isinstance(exc, KeyboardInterrupt) else 1
    finally:
        log_file.close()
    lines = writer.lines
    job_id = run.job_id or _job_from_output(lines)
    if code == 0:
        status: Status = "done"
        message = lines[-1] if lines else "Готово"
    elif code == EXIT_WAITING:
        status, message = "done", "Задача ждёт выбора моментов"
    else:
        status = "failed"
        message = lines[-1] if lines else f"Ошибка (код {code})"
    update(
        data_dir,
        worker_id,
        status=status,
        exit_code=code,
        job_id=job_id,
        message=message[:300],
        finished_at=utcnow(),
    )
    return code


def invoke_cli(argv: list[str]) -> int:
    """Команда ``reelsclipper`` в этом процессе; код выхода как в терминале."""
    import click

    from reelsclipper.cli import app

    try:
        result = app(argv, prog_name="reelsclipper", standalone_mode=False)
    except click.exceptions.Exit as exc:
        return int(exc.exit_code)
    except click.ClickException as exc:
        exc.show()
        return int(exc.exit_code)
    except click.exceptions.Abort:
        return 130
    except SystemExit as exc:
        return int(exc.code or 0) if not isinstance(exc.code, str) else 1
    return int(result) if isinstance(result, int) else 0


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) != 3 or argv[1] != "--data-dir":
        sys.stderr.write("использование: python -m reelsclipper.worker <id> --data-dir <папка>\n")
        return 2
    return execute(Path(argv[2]), argv[0])


if __name__ == "__main__":
    raise SystemExit(main())
