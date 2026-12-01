"""Запуск ``reelsclipper publish --due`` планировщиком ОС каждые 5 минут (research.md R8).

Постоянного процесса нет: macOS LaunchAgent, Linux systemd user timer или Windows
Планировщик заданий запускают короткий проход и сами догоняют интервал после сна.
Запуск идёт из папки, где сделан ``install``: там лежит ``.env`` с настройками.
Здесь только сборка файлов и команд; выполнение подменяется в тестах.
"""

from __future__ import annotations

import json
import os
import plistlib
import shutil
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

LABEL = "com.reelsclipper.publish"
UNIT = "reelsclipper-publish"
TASK = "ReelsClipper Publish"
INTERVAL_S = 300

Runner = Callable[[Sequence[str]], int]


class SchedulerError(RuntimeError):
    """Установить или снять запуск не вышло; текст понятен владельцу."""


@dataclass(frozen=True)
class Plan:
    """Что положить на диск и какие команды выполнить для установки и удаления."""

    kind: str  # launchd | systemd | schtasks
    files: dict[Path, str] = field(default_factory=dict)
    install: list[list[str]] = field(default_factory=list)
    uninstall: list[list[str]] = field(default_factory=list)


def platform_kind(platform: str = sys.platform) -> str:
    if platform == "darwin":
        return "launchd"
    if platform.startswith("win"):
        return "schtasks"
    return "systemd"


def command() -> list[str]:
    """Абсолютный путь к текущему ``reelsclipper`` (или запуск модуля тем же Python)."""
    # Без resolve(): .venv/bin/python это симлинк на базовый Python из uv, где пакета нет
    # (приёмка 003: launchd падал с «No module named reelsclipper»).
    python = Path(sys.executable).absolute()
    script = python.parent / ("reelsclipper.exe" if sys.platform == "win32" else "reelsclipper")
    if script.exists():
        return [str(script), "publish", "--due"]
    exe = shutil.which("reelsclipper")
    if exe:
        return [str(Path(exe).absolute()), "publish", "--due"]
    return [str(python), "-m", "reelsclipper", "publish", "--due"]


def _launchd(cmd: list[str], workdir: Path, data_dir: Path, home: Path, uid: int) -> Plan:
    path = home / "Library" / "LaunchAgents" / f"{LABEL}.plist"
    body = plistlib.dumps(
        {
            "Label": LABEL,
            "ProgramArguments": cmd,
            "WorkingDirectory": str(workdir),
            "StartInterval": INTERVAL_S,
            "RunAtLoad": True,
            "ProcessType": "Background",
            "LowPriorityIO": True,
            "Nice": 10,
            "StandardOutPath": str(data_dir / "scheduler.out.log"),
            "StandardErrorPath": str(data_dir / "scheduler.err.log"),
            "EnvironmentVariables": {"PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"},
        }
    ).decode("utf-8")
    domain = f"gui/{uid}"
    return Plan(
        kind="launchd",
        files={path: body},
        install=[
            ["launchctl", "bootout", domain, str(path)],
            ["launchctl", "bootstrap", domain, str(path)],
        ],
        uninstall=[["launchctl", "bootout", domain, str(path)]],
    )


def _quote(arg: str) -> str:
    return f'"{arg}"' if any(c in arg for c in ' \t"') else arg


def _systemd(cmd: list[str], workdir: Path, home: Path) -> Plan:
    base = home / ".config" / "systemd" / "user"
    service = (
        "[Unit]\n"
        "Description=ReelsClipper: публикация Reels по расписанию\n\n"
        "[Service]\n"
        "Type=oneshot\n"
        f"WorkingDirectory={workdir}\n"
        f"ExecStart={' '.join(_quote(a) for a in cmd)}\n"
        "Nice=10\n"
        "IOSchedulingClass=idle\n"
    )
    timer = (
        "[Unit]\n"
        "Description=ReelsClipper: проход публикации каждые 5 минут\n\n"
        "[Timer]\n"
        "OnBootSec=2min\n"
        "OnUnitActiveSec=5min\n"
        "Persistent=true\n\n"
        "[Install]\n"
        "WantedBy=timers.target\n"
    )
    return Plan(
        kind="systemd",
        files={base / f"{UNIT}.service": service, base / f"{UNIT}.timer": timer},
        install=[
            ["systemctl", "--user", "daemon-reload"],
            ["systemctl", "--user", "enable", "--now", f"{UNIT}.timer"],
        ],
        uninstall=[["systemctl", "--user", "disable", "--now", f"{UNIT}.timer"]],
    )


def _schtasks(cmd: list[str], workdir: Path) -> Plan:
    inner = " ".join(_quote(a) for a in cmd)
    run = f'cmd /c cd /d "{workdir}" && {inner}'
    return Plan(
        kind="schtasks",
        install=[
            ["schtasks", "/Create", "/F", "/SC", "MINUTE", "/MO", "5", "/TN", TASK, "/TR", run]
        ],
        uninstall=[["schtasks", "/Delete", "/F", "/TN", TASK]],
    )


def render(
    kind: str,
    *,
    cmd: list[str],
    workdir: Path,
    data_dir: Path,
    home: Path | None = None,
    uid: int | None = None,
) -> Plan:
    home = home or Path.home()
    if kind == "launchd":
        return _launchd(cmd, workdir, data_dir, home, os.getuid() if uid is None else uid)
    if kind == "systemd":
        return _systemd(cmd, workdir, home)
    if kind == "schtasks":
        return _schtasks(cmd, workdir)
    raise SchedulerError(f"Неизвестный планировщик: {kind}")


def dry_run_text(plan: Plan) -> str:
    parts: list[str] = []
    for path, body in plan.files.items():
        parts += [f"# {path}", body.rstrip(), ""]
    parts += ["# команды:"] + [" ".join(_quote(a) for a in c) for c in plan.install]
    return "\n".join(parts) + "\n"


def _default_runner(args: Sequence[str]) -> int:
    try:
        return subprocess.run(list(args), capture_output=True, timeout=60).returncode
    except (OSError, subprocess.TimeoutExpired):
        return 127


def install(plan: Plan, runner: Runner = _default_runner) -> None:
    for path, body in plan.files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    for i, args in enumerate(plan.install):
        code = runner(args)
        # launchctl bootout перед bootstrap падает, если агент ещё не загружен: это нормально.
        if code != 0 and not (plan.kind == "launchd" and i == 0):
            raise SchedulerError(f"Не удалось выполнить: {' '.join(args)} (код {code})")


def uninstall(plan: Plan, runner: Runner = _default_runner) -> None:
    for args in plan.uninstall:
        runner(args)
    for path in plan.files:
        path.unlink(missing_ok=True)


def installed(plan: Plan, runner: Runner = _default_runner) -> bool:
    if plan.kind == "schtasks":
        return runner(["schtasks", "/Query", "/TN", TASK]) == 0
    return all(path.exists() for path in plan.files)


STAMP = "publish.last"


def touch_stamp(data_dir: Path, now: datetime) -> None:
    """Отметка прохода: тихий проход в ``publish.log`` не пишет, а статусу нужно время."""
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        (data_dir / STAMP).write_text(now.isoformat(), encoding="utf-8")
    except OSError:
        pass


def last_pass(data_dir: Path, log_name: str = "publish.log") -> datetime | None:
    """Время последнего прохода: отметка, иначе последняя запись ``publish.log``."""
    stamp = data_dir / STAMP
    try:
        return datetime.fromisoformat(stamp.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        pass
    publish_log = data_dir / log_name
    if not publish_log.exists():
        return None
    try:
        with publish_log.open("rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - 8192))
            lines = f.read().decode("utf-8", "ignore").splitlines()
    except OSError:
        return None
    for line in reversed(lines):
        try:
            ts = json.loads(line).get("ts")
        except (ValueError, AttributeError):
            continue
        if isinstance(ts, str):
            try:
                return datetime.fromisoformat(ts.replace("Z", "+00:00"))
            except ValueError:
                continue
    return None
