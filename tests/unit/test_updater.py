"""Автообновление из origin/main (этап 3, A6, issue #153): настоящий git во временных папках."""

from __future__ import annotations

import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from reelsclipper import updater
from reelsclipper.locks import try_lock
from reelsclipper.worker import heavy_lock_path

NOW = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)
ENV = {
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.com",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.com",
}


def git(cwd: Path, *args: str) -> str:
    import os

    out = subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
        env={**os.environ, **ENV},
    )
    return out.stdout.strip()


def commit(repo: Path, name: str, text: str = "x") -> None:
    (repo / name).write_text(text, encoding="utf-8")
    git(repo, "add", name)
    git(repo, "commit", "-q", "-m", f"добавил {name}")


@pytest.fixture
def repos(tmp_path: Path) -> tuple[Path, Path]:
    origin = tmp_path / "origin.git"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    seed = tmp_path / "seed"
    git(tmp_path, "clone", "-q", str(origin), str(seed))
    git(seed, "checkout", "-q", "-b", "main")
    commit(seed, "a.txt")
    git(seed, "push", "-q", "-u", "origin", "main")
    clone = tmp_path / "app"
    git(tmp_path, "clone", "-q", str(origin), str(clone))
    return seed, clone


class Runner:
    """Настоящий git, поддельный uv: запоминает вызовы и возвращает заданный код."""

    def __init__(self, uv_code: int = 0) -> None:
        self.uv_code = uv_code
        self.uv_calls: list[list[str]] = []

    def __call__(self, args: list[str], **kw: object) -> subprocess.CompletedProcess[str]:
        if args[0] == "git":
            import os

            return subprocess.run(args, **kw, env={**os.environ, **ENV})  # type: ignore[call-overload]
        self.uv_calls.append(args)
        return subprocess.CompletedProcess(
            args, self.uv_code, "", "sync failed" * (self.uv_code != 0)
        )


@pytest.fixture(autouse=True)
def fake_uv(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(updater.shutil, "which", lambda name: "/fake/uv")


def test_check_up_to_date_and_behind(repos: tuple[Path, Path]) -> None:
    seed, clone = repos
    assert updater.check(clone, NOW).state == "up_to_date"
    commit(seed, "b.txt")
    commit(seed, "c.txt")
    git(seed, "push", "-q")
    status = updater.check(clone, NOW)
    assert status.state == "behind" and status.behind == 2
    assert status.commits == ["добавил c.txt", "добавил b.txt"]
    assert status.checked_at == NOW.isoformat()


def test_check_unavailable_outside_git_or_without_network(
    tmp_path: Path, repos: tuple[Path, Path]
) -> None:
    plain = tmp_path / "plain"
    plain.mkdir()
    status = updater.check(plain, NOW)
    assert status.state == "unavailable" and status.reason

    _, clone = repos
    git(clone, "remote", "set-url", "origin", str(tmp_path / "gone.git"))
    assert updater.check(clone, NOW).state == "unavailable"


def test_check_without_git_binary(tmp_path: Path) -> None:
    def no_git(*a: object, **kw: object) -> subprocess.CompletedProcess[str]:
        raise FileNotFoundError("git")

    status = updater.check(tmp_path, NOW, no_git)
    assert status.state == "unavailable" and status.reason == "git не найден"


def _apply(clone: Path, tmp_path: Path, runner: Runner) -> tuple[updater.UpdateStatus, bool]:
    data = tmp_path / "data"
    return updater.apply(clone, data, data / "publish.lock", NOW, runner)


def test_apply_pulls_and_syncs(repos: tuple[Path, Path], tmp_path: Path) -> None:
    seed, clone = repos
    commit(seed, "b.txt")
    git(seed, "push", "-q")
    runner = Runner()
    status, updated = _apply(clone, tmp_path, runner)
    assert updated and status.state == "up_to_date"
    assert (clone / "b.txt").exists()
    assert runner.uv_calls == [["/fake/uv", "sync", "--locked"]]
    cached = updater.load_cache(tmp_path / "data")
    assert cached is not None and cached.state == "up_to_date"


def test_apply_nothing_to_do(repos: tuple[Path, Path], tmp_path: Path) -> None:
    _, clone = repos
    runner = Runner()
    _, updated = _apply(clone, tmp_path, runner)
    assert not updated and runner.uv_calls == []


def test_apply_refuses_dirty_tree_and_other_branch(
    repos: tuple[Path, Path], tmp_path: Path
) -> None:
    seed, clone = repos
    commit(seed, "b.txt")
    git(seed, "push", "-q")
    (clone / "a.txt").write_text("правка владельца", encoding="utf-8")
    with pytest.raises(updater.UpdateError, match="правки"):
        _apply(clone, tmp_path, Runner())
    assert not (clone / "b.txt").exists()  # ничего не подтянуто

    git(clone, "checkout", "-q", "--", "a.txt")
    git(clone, "checkout", "-q", "-b", "feature")
    with pytest.raises(updater.UpdateError, match="feature"):
        _apply(clone, tmp_path, Runner())


def test_apply_refuses_while_busy(repos: tuple[Path, Path], tmp_path: Path) -> None:
    seed, clone = repos
    commit(seed, "b.txt")
    git(seed, "push", "-q")
    data = tmp_path / "data"
    with try_lock(heavy_lock_path(data)) as got:
        assert got
        with pytest.raises(updater.UpdateError, match="тяжёлая работа") as caught:
            _apply(clone, tmp_path, Runner())
    assert caught.value.reasons
    with try_lock(data / "publish.lock") as got:
        assert got
        with pytest.raises(updater.UpdateError, match="публикации"):
            _apply(clone, tmp_path, Runner())
    assert not (clone / "b.txt").exists()


def test_apply_reports_uv_failure_and_missing_uv(
    repos: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed, clone = repos
    commit(seed, "b.txt")
    git(seed, "push", "-q")
    with pytest.raises(updater.UpdateError, match="uv sync не удался"):
        _apply(clone, tmp_path, Runner(uv_code=1))
    monkeypatch.setattr(updater.shutil, "which", lambda name: None)
    commit(seed, "c.txt")
    git(seed, "push", "-q")
    with pytest.raises(updater.UpdateError, match="uv не найден"):
        _apply(clone, tmp_path, Runner())


def test_apply_unavailable(tmp_path: Path) -> None:
    plain = tmp_path / "plain"
    plain.mkdir()
    with pytest.raises(updater.UpdateError, match="недоступно"):
        _apply(plain, tmp_path, Runner())


def test_cache_staleness_and_current(repos: tuple[Path, Path], tmp_path: Path) -> None:
    _, clone = repos
    data = tmp_path / "data"
    assert updater.is_stale(None, NOW)
    first = updater.current(clone, data, NOW)
    assert first.state == "up_to_date"
    # через час берётся сохранённое, без сети (origin уже недоступен)
    git(clone, "remote", "set-url", "origin", str(tmp_path / "gone.git"))
    again = updater.current(clone, data, NOW + timedelta(hours=1))
    assert again.state == "up_to_date"
    later = updater.current(clone, data, NOW + timedelta(hours=25))
    assert later.state == "unavailable"
    (data / updater.CACHE_NAME).write_text("не json", encoding="utf-8")
    assert updater.load_cache(data) is None


def test_apply_refuses_second_concurrent_update(repos: tuple[Path, Path], tmp_path: Path) -> None:
    seed, clone = repos
    commit(seed, "b.txt")
    git(seed, "push", "-q")
    with try_lock(tmp_path / "data" / "update.lock") as got:
        assert got
        with pytest.raises(updater.UpdateError, match="уже идёт"):
            _apply(clone, tmp_path, Runner())


def test_pull_failure_keeps_new_code_cached_when_sync_fails(
    repos: tuple[Path, Path], tmp_path: Path
) -> None:
    seed, clone = repos
    commit(seed, "b.txt")
    git(seed, "push", "-q")
    with pytest.raises(updater.UpdateError, match="uv sync"):
        _apply(clone, tmp_path, Runner(uv_code=1))
    cached = updater.load_cache(tmp_path / "data")
    assert cached is not None and cached.state == "up_to_date"  # код уже новый


def test_windows_app_refuses_dependency_update(
    repos: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed, clone = repos
    commit(seed, "uv.lock", "новые зависимости")
    git(seed, "push", "-q")
    data = tmp_path / "data"
    monkeypatch.setattr(updater.sys, "platform", "win32")
    with pytest.raises(updater.UpdateError, match="Закрой окно"):
        updater.apply(clone, data, data / "publish.lock", NOW, Runner(), in_app=True)
    assert not (clone / "uv.lock").exists()  # pull не делался
    runner = Runner()
    _, updated = updater.apply(clone, data, data / "publish.lock", NOW, runner)
    assert updated and (clone / "uv.lock").exists()


def test_project_root_is_package_checkout() -> None:
    root = updater.project_root()
    assert (root / "pyproject.toml").is_file() and (root / "src" / "reelsclipper").is_dir()
