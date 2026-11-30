"""Замер нагрузки окна в простое (T039, SC-004 фичи 003).

Запуск без установки psutil в проект:

    uv run --with psutil python scripts/measure_idle.py            # ищет процесс окна
    uv run --with psutil python scripts/measure_idle.py --pid 1234 --seconds 60

Суммирует процесс окна (``reelsclipper gui``) и его дочерние процессы, включая WebKit,
если они дочерние. Печатает средний и пиковый CPU и память.
"""

from __future__ import annotations

import argparse
import sys
import time

import psutil


def find_gui() -> psutil.Process | None:
    for proc in psutil.process_iter(["cmdline"]):
        cmd = " ".join(proc.info["cmdline"] or [])
        if "reelsclipper" in cmd and " gui" in cmd:
            return proc
    return None


def tree(root: psutil.Process) -> list[psutil.Process]:
    try:
        return [root, *root.children(recursive=True)]
    except psutil.NoSuchProcess:
        return []


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--pid", type=int)
    ap.add_argument("--seconds", type=int, default=60)
    args = ap.parse_args()
    root = psutil.Process(args.pid) if args.pid else find_gui()
    if root is None:
        print("Окно ReelsClipper не найдено, укажи --pid", file=sys.stderr)
        return 2
    procs = tree(root)
    for p in procs:
        p.cpu_percent(None)
    cpu: list[float] = []
    rss: list[float] = []
    for _ in range(args.seconds):
        time.sleep(1)
        total_cpu = 0.0
        total_rss = 0
        for p in tree(root):
            try:
                total_cpu += p.cpu_percent(None)
                total_rss += p.memory_info().rss
            except psutil.NoSuchProcess:
                continue
        cpu.append(total_cpu)
        rss.append(total_rss / 2**20)
    print(f"Процессов: {len(tree(root))}, замер {args.seconds} с")
    print(f"CPU: среднее {sum(cpu) / len(cpu):.1f} %, пик {max(cpu):.1f} %")
    print(f"Память: среднее {sum(rss) / len(rss):.0f} МБ, пик {max(rss):.0f} МБ")
    return 0


if __name__ == "__main__":
    sys.exit(main())
