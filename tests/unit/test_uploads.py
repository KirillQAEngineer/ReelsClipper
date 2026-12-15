"""Отказ своего ролика до обработки (фича 005, US5, T053, FR-041)."""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

import pytest

from reelsclipper import uploads
from reelsclipper.adapters.ffmpeg import FFmpeg, FFmpegError, StreamInfo
from reelsclipper.config import Settings


class FakeProbe:
    def __init__(self, info: StreamInfo | None) -> None:
        self.info = info

    def probe(self, path: Path) -> dict[str, Any]:
        return {"format": {"format_name": "mov,mp4,m4a,3gp,3g2,mj2"}}

    def stream_info(self, path: Path) -> StreamInfo:
        if self.info is None:
            raise FFmpegError("В файле нет видеопотока")
        return self.info


def _file(tmp_path: Path, data: bytes = b"\0" * 100, name: str = "clip.mov") -> Path:
    path = tmp_path / "src" / name
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(data)
    return path


def _reject(settings: Settings, ffmpeg: Any, path: Path) -> str:
    with pytest.raises(uploads.UploadError) as err:
        uploads.receive_file(settings, ffmpeg, path)
    assert err.value.code == uploads.EXIT_REJECTED
    # Отказ не оставляет файлов в «Загрузках».
    base = uploads.uploads_dir(settings)
    assert not base.exists() or not list(base.iterdir())
    return err.value.message


def test_not_video(settings: Settings, tmp_path: Path) -> None:
    path = _file(tmp_path, b"just some text, not a video at all\n" * 20, "notes.txt")
    assert "не видео" in _reject(settings, FFmpeg(), path)


def test_picture(settings: Settings, tmp_path: Path) -> None:
    import subprocess

    img = tmp_path / "src" / "frame.png"
    img.parent.mkdir(exist_ok=True)
    subprocess.run(
        [
            "ffmpeg",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=red:size=64x64",
            "-frames:v",
            "1",
            str(img),
        ],
        check=True,
    )
    assert "не видео" in _reject(settings, FFmpeg(), img)


def test_corrupted(settings: Settings, tmp_path: Path) -> None:
    path = _file(tmp_path, b"\x00\x00\x00\x18ftypmp42" + os.urandom(4000))
    assert "не видео или файл повреждён" in _reject(settings, FFmpeg(), path)


def test_no_size_or_duration(settings: Settings, tmp_path: Path) -> None:
    path = _file(tmp_path)
    assert "повреждён" in _reject(settings, FakeProbe(StreamInfo(1080, 1920, 30, 0.0, True)), path)


def test_too_short(settings: Settings, tmp_path: Path) -> None:
    msg = _reject(settings, FakeProbe(StreamInfo(1080, 1920, 30, 2.5, True)), _file(tmp_path))
    assert "короче 3 с" in msg


def test_too_long(settings: Settings, tmp_path: Path) -> None:
    msg = _reject(settings, FakeProbe(StreamInfo(1080, 1920, 30, 960.0, True)), _file(tmp_path))
    assert "длиннее 15 мин" in msg


def test_too_big(settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(uploads, "UPLOAD_MAX_BYTES", 50)
    ok = FakeProbe(StreamInfo(1080, 1920, 30, 10.0, True))
    assert "больше 4 ГБ" in _reject(settings, ok, _file(tmp_path))
    # Поток без объявленного размера обрывается на лимите, а не после записи всего файла.
    with pytest.raises(uploads.UploadError, match="больше 4 ГБ"):
        uploads.receive(settings, ok, iter([b"\0" * 40, b"\0" * 40]), "big.mp4")
    with pytest.raises(uploads.UploadError, match="больше 4 ГБ"):
        uploads.receive(settings, ok, iter([]), "big.mp4", declared_size=51)
    assert not list(uploads.uploads_dir(settings).iterdir())


def test_truncated_stream(settings: Settings) -> None:
    ok = FakeProbe(StreamInfo(1080, 1920, 30, 10.0, True))
    with pytest.raises(uploads.UploadError, match="не целиком"):
        uploads.receive(settings, ok, iter([b"\0" * 10]), "a.mp4", declared_size=20)


def test_accepted_and_warnings(settings: Settings, tmp_path: Path) -> None:
    up = uploads.receive_file(
        settings, FakeProbe(StreamInfo(1920, 1080, 30, 40.0, True)), _file(tmp_path)
    )
    assert up.name == "clip.mov" and up.duration_s == 40.0
    assert up.reframe
    assert uploads.WARN_REFRAME in up.warnings
    assert any("1080" in w for w in up.warnings)  # кадр 9:16 из 1080p уже 608 px
    assert uploads.get(settings, up.upload_id).upload_id == up.upload_id
    vertical = uploads.receive_file(
        settings, FakeProbe(StreamInfo(1080, 1920, 30, 40.0, False)), _file(tmp_path)
    )
    assert not vertical.reframe and vertical.warnings == []
    uploads.delete(settings, vertical.upload_id)
    with pytest.raises(uploads.UploadError) as err:
        uploads.get(settings, vertical.upload_id)
    assert err.value.status == 404


def test_name_without_path() -> None:
    assert uploads.clean_name("/Users/kirill/Movies/Отпуск 2026.mov") == "Отпуск 2026.mov"
    assert uploads.clean_name("C:\\Users\\k\\a.mp4") == "a.mp4"
    assert uploads.clean_name("") == "video"


def test_bad_upload_id(settings: Settings) -> None:
    with pytest.raises(uploads.UploadError) as err:
        uploads.get(settings, "../../etc/passwd")
    assert err.value.status == 404


def test_cleanup_old(settings: Settings, tmp_path: Path) -> None:
    ok = FakeProbe(StreamInfo(1080, 1920, 30, 10.0, True))
    old = uploads.receive_file(settings, ok, _file(tmp_path))
    fresh = uploads.receive_file(settings, ok, _file(tmp_path))
    past = time.time() - uploads.UPLOAD_TTL_S - 60
    for path in uploads.uploads_dir(settings).glob(f"{old.upload_id}.*"):
        os.utime(path, (past, past))
    assert uploads.cleanup(settings) == 2
    assert uploads.get(settings, fresh.upload_id)
    with pytest.raises(uploads.UploadError):
        uploads.get(settings, old.upload_id)


def test_upload_claimed_once(settings: Settings, tmp_path: Path) -> None:
    from reelsclipper.store import Store

    ok = FakeProbe(StreamInfo(1080, 1920, 30, 10.0, True))
    up = uploads.receive_file(settings, ok, _file(tmp_path))
    with Store(settings.db_path) as store:
        job = uploads.create_job(store, settings, up.upload_id, publish="now")
        with pytest.raises(uploads.UploadError) as err:
            uploads.create_job(store, settings, up.upload_id)
        assert err.value.status == 404
        assert [j.id for j in store.list_jobs()] == [job.id]
    assert (job.job_dir / uploads.RAW_FILE).exists()


def test_failed_move_returns_file(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from reelsclipper.store import Store

    ok = FakeProbe(StreamInfo(1080, 1920, 30, 10.0, True))
    up = uploads.receive_file(settings, ok, _file(tmp_path))

    def boom(*a: object, **kw: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(uploads.shutil, "move", boom)
    with Store(settings.db_path) as store:
        with pytest.raises(OSError):
            uploads.create_job(store, settings, up.upload_id)
        assert store.list_jobs() == []
    assert uploads.get(settings, up.upload_id).upload_id == up.upload_id


def test_exactly_fifteen_minutes_limit(settings: Settings, tmp_path: Path) -> None:
    msg = _reject(settings, FakeProbe(StreamInfo(1080, 1920, 30, 900.3, True)), _file(tmp_path))
    assert "длиннее 15 мин" in msg


# --- пакет из папки (#135) ----------------------------------------------------------------


def test_add_folder_batch(settings: Settings, tmp_path: Path) -> None:
    from reelsclipper.store import Store

    folder = tmp_path / "pack"
    folder.mkdir()
    (folder / "a.mp4").write_bytes(b"\0" * 100)
    (folder / "b.mov").write_bytes(b"\0" * 120)
    (folder / "notes.txt").write_text("текст")
    (folder / ".hidden.mp4").write_bytes(b"\0" * 10)
    (folder / "sub").mkdir()
    (folder / "bad.mkv").write_bytes(b"\0" * 50)
    good = FakeProbe(StreamInfo(1080, 1920, 30, 20.0, True))

    class Picky(FakeProbe):
        def stream_info(self, path: Path) -> StreamInfo:
            if path.name.startswith("bad") or path.stat().st_size == 50:
                raise FFmpegError("нет видеопотока")
            return good.info  # type: ignore[return-value]

    with Store(settings.db_path) as store:
        items = uploads.add_folder(store, settings, Picky(None), folder, publish="queue")
        by_name = {i.name: i for i in items}
        assert sorted(by_name) == ["a.mp4", "b.mov", "bad.mkv", "notes.txt"]
        assert by_name["a.mp4"].job_id and by_name["b.mov"].job_id
        assert by_name["notes.txt"].reason == "Это не видео"
        assert by_name["bad.mkv"].reason and "видео" in by_name["bad.mkv"].reason
        job = store.get_job(by_name["a.mp4"].job_id or "")
        opts = uploads.load_options(job)
        assert opts is not None and opts.publish == "queue"


def test_add_folder_missing_folder(settings: Settings, tmp_path: Path) -> None:
    from reelsclipper.store import Store

    with Store(settings.db_path) as store, pytest.raises(uploads.UploadError):
        uploads.add_folder(store, settings, FakeProbe(None), tmp_path / "nope")


def test_add_folder_skips_duplicates_and_cleans_up(settings: Settings, tmp_path: Path) -> None:
    from reelsclipper.store import Store

    folder = tmp_path / "pack"
    folder.mkdir()
    (folder / "a.mp4").write_bytes(b"A" * 100)
    (folder / "copy.mp4").write_bytes(b"A" * 100)  # тот же файл под другим именем
    (folder / "b.mp4").write_bytes(b"B" * 100)
    ok = FakeProbe(StreamInfo(1080, 1920, 30, 20.0, True))
    with Store(settings.db_path) as store:
        first = uploads.add_folder(store, settings, ok, folder)
        made = {i.name: i for i in first}
        assert made["a.mp4"].job_id and made["b.mp4"].job_id
        assert made["copy.mp4"].reason and "Дубль" in made["copy.mp4"].reason
        again = uploads.add_folder(store, settings, ok, folder)  # повторный запуск
        assert all(i.job_id is None and "Дубль" in (i.reason or "") for i in again)
        assert len(store.list_jobs()) == 2
    left = list(uploads.uploads_dir(settings).glob("*"))
    assert not [p for p in left if p.suffix in (".video", ".part")]


def test_add_folder_unknown_account_and_empty(settings: Settings, tmp_path: Path) -> None:
    from reelsclipper.store import Store

    folder = tmp_path / "pack"
    folder.mkdir()
    ok = FakeProbe(StreamInfo(1080, 1920, 30, 20.0, True))
    with Store(settings.db_path) as store:
        assert uploads.add_folder(store, settings, ok, folder) == []
        (folder / "a.mp4").write_bytes(b"A" * 10)
        with pytest.raises(uploads.UploadError, match="Нет аккаунта"):
            uploads.add_folder(store, settings, ok, folder, account_id=99)
        assert not list(uploads.uploads_dir(settings).glob("*.video"))


def test_add_folder_limit_and_unreadable(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from reelsclipper.store import Store

    monkeypatch.setattr(uploads, "FOLDER_MAX", 2)
    folder = tmp_path / "pack"
    folder.mkdir()
    for n in range(3):
        (folder / f"v{n}.mp4").write_bytes(bytes([n + 1]) * 100)
    ok = FakeProbe(StreamInfo(1080, 1920, 30, 20.0, True))
    real = uploads.receive_file

    def flaky(settings: Settings, ffmpeg: Any, path: Path) -> Any:
        if path.name == "v0.mp4":
            raise OSError("диск полон")
        return real(settings, ffmpeg, path)

    monkeypatch.setattr(uploads, "receive_file", flaky)
    with Store(settings.db_path) as store:
        items = {i.name: i for i in uploads.add_folder(store, settings, ok, folder)}
    assert "диск полон" in (items["v0.mp4"].reason or "")
    assert items["v1.mp4"].job_id
    assert "Больше 2" in (items["v2.mp4"].reason or "")
