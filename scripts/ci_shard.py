"""Делит файлы тестов на N шардов CI с примерно равным временем (жадный LPT).

Время файлов берётся из ``scripts/ci_durations.json``; новый файл без записи считается
быстрым (1 с): он не теряется и попадает в самый лёгкий шард. Файл
целиком идёт в один шард: сессионные фикстуры (например, полный прогон в
``test_report_schema.py``) не пересчитываются в нескольких джобах.

Пример: ``python scripts/ci_shard.py 4 0`` печатает файлы первого из четырёх шардов.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DURATIONS = ROOT / "scripts" / "ci_durations.json"
DEFAULT_S = 1.0


def test_files() -> list[str]:
    return sorted(p.relative_to(ROOT).as_posix() for p in (ROOT / "tests").rglob("test_*.py"))


def shards(files: list[str], known: dict[str, float], n: int) -> list[list[str]]:
    weight = {f: known.get(f, DEFAULT_S) for f in files}
    buckets: list[tuple[float, list[str]]] = [(0.0, []) for _ in range(n)]
    for f in sorted(files, key=lambda f: (-weight[f], f)):
        i = min(range(n), key=lambda k: (buckets[k][0], k))
        total, items = buckets[i]
        buckets[i] = (total + weight[f], [*items, f])
    return [sorted(items) for _, items in buckets]


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("использование: ci_shard.py <число шардов> <номер с нуля>", file=sys.stderr)
        return 2
    n, idx = int(argv[0]), int(argv[1])
    if not 0 <= idx < n:
        print(f"номер шарда {idx} вне диапазона 0..{n - 1}", file=sys.stderr)
        return 2
    known: dict[str, float] = json.loads(DURATIONS.read_text(encoding="utf-8"))["files"]
    print(" ".join(shards(test_files(), known, n)[idx]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
