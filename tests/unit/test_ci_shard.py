"""Деление тестов на шарды CI: ни один файл не теряется и не запускается дважды."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

SCRIPT = Path(__file__).parents[2] / "scripts" / "ci_shard.py"


@pytest.fixture(scope="module")
def ci_shard() -> ModuleType:
    spec = importlib.util.spec_from_file_location("ci_shard", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["ci_shard"] = module
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("n", [1, 2, 4, 7])
def test_every_file_in_exactly_one_shard(ci_shard: ModuleType, n: int) -> None:
    files = ci_shard.test_files()
    parts = ci_shard.shards(files, {}, n)
    flat = [f for part in parts for f in part]
    assert len(parts) == n
    assert sorted(flat) == sorted(files)
    assert len(flat) == len(set(flat))
    assert "tests/unit/test_ci_shard.py" in flat


def test_heavy_files_spread_and_unknown_files_kept(ci_shard: ModuleType) -> None:
    known = {"a.py": 100.0, "b.py": 90.0, "c.py": 10.0}
    parts = ci_shard.shards(["a.py", "b.py", "c.py", "new.py"], known, 2)
    assert parts == [["a.py", "new.py"], ["b.py", "c.py"]]


def test_cli(ci_shard: ModuleType, capsys: pytest.CaptureFixture[str]) -> None:
    assert ci_shard.main(["4", "4"]) == 2
    assert ci_shard.main(["2"]) == 2
    printed = []
    for i in range(3):
        assert ci_shard.main(["3", str(i)]) == 0
        printed += capsys.readouterr().out.split()
    assert sorted(printed) == ci_shard.test_files()
