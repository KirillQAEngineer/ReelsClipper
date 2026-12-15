"""Отчёт без секретов (этап 3, A7, #156): в архиве нет ни одного подставного секрета."""

from __future__ import annotations

import json
import zipfile
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import SecretStr

from reelsclipper import report_bundle
from reelsclipper.config import Settings
from reelsclipper.models import IgAccount, IgAccountType
from reelsclipper.store import Store

NOW = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)
SECRETS = [
    "EAAGm0PX4ZCpsBOabcdefghijklmnop123456",
    "IGAAabcdefghijklmnopqrstuvwxyz0123456789",
    "ya29.a0AfH6SMBabcdefghijklmnop12345",
    "GOCSPX-secretvalue1234567890",
    "1//0gRefreshTokenValueabcdefghij12345",
    "123456789:AAEhBOweik6ad9r_QXMENQjcrGbqCr4K-Xyz0",
    "Bearer abcdef1234567890SECRET",
    "999000111",  # chat id канала
    "555222333",  # chat id владельца
]


def _setup(settings: Settings) -> Store:
    store = Store(settings.db_path)
    account = store.upsert_account(
        IgAccount(
            ig_user_id="17841400000000001",
            username="kino_lavina",
            account_type=IgAccountType.BUSINESS,
            token_issued_at=NOW,
            token_expires_at=datetime(2027, 2, 1, tzinfo=UTC),
        )
    )
    assert account.id is not None
    store.set_account_telegram(account.id, "999000111", "Канал", NOW)
    store.pref_set("owner_chat_id", "555222333")
    return store


def _all_text(zip_path: Path) -> str:
    with zipfile.ZipFile(zip_path) as z:
        return "\n".join(z.read(n).decode("utf-8") for n in z.namelist())


def test_report_contains_state_but_no_secrets(settings: Settings, tmp_path: Path) -> None:
    settings = settings.model_copy(
        update={"ig_access_token": SecretStr("IGAAfromenvfile000000000")}
    )
    store = _setup(settings)
    leak = "\n".join(
        [
            f'{{"msg": "start", "token": "{SECRETS[0]}"}}',
            f"upload failed access_token={SECRETS[1]}&x=1",
            f"yt {SECRETS[2]} / {SECRETS[3]} / {SECRETS[4]}",
            f"https://api.telegram.org/bot{SECRETS[5]}/sendMessage chat={SECRETS[7]}",
            f"Authorization: {SECRETS[6]}",
            f"owner chat {SECRETS[8]} file {Path.home()}/Movies/x.mp4",
            "ключ из .env IGAAfromenvfile000000000",
        ]
    )
    settings.publish_log.parent.mkdir(parents=True, exist_ok=True)
    settings.publish_log.write_text(leak, encoding="utf-8")
    store.close()

    path = report_bundle.build(settings, NOW, tmp_path / "out", tmp_path)
    assert path.parent == tmp_path / "out" and path.suffix == ".zip"
    text = _all_text(path)
    for secret in [*SECRETS, "IGAAfromenvfile000000000"]:
        assert secret.removeprefix("Bearer ") not in text, secret
    assert str(Path.home()) not in text
    with zipfile.ZipFile(path) as z:
        names = set(z.namelist())
        assert {"info.json", "settings.json", "accounts.json", "queue.json"} <= names
        assert "logs/publish.log" in names
        info = json.loads(z.read("info.json"))
        accounts = json.loads(z.read("accounts.json"))
    assert info["schema_version"] >= 13 and info["app_version"]
    assert accounts[0]["username"] == "kino_lavina" and accounts[0]["telegram_linked"] is True
    assert "ig_user_id" not in accounts[0] and "tg_chat_id" not in accounts[0]


def test_report_works_without_database(settings: Settings, tmp_path: Path) -> None:
    assert not settings.db_path.exists()
    path = report_bundle.build(settings, NOW, tmp_path, tmp_path)
    with zipfile.ZipFile(path) as z:
        assert "accounts.json" not in z.namelist() and "info.json" in z.namelist()


def test_log_tail_is_limited_and_starts_on_line_boundary(
    settings: Settings, tmp_path: Path
) -> None:
    settings.publish_log.parent.mkdir(parents=True, exist_ok=True)
    lines = [f"строка {i:06d}" for i in range(40_000)]
    settings.publish_log.write_text("\n".join(lines), encoding="utf-8")
    path = report_bundle.build(settings, NOW, tmp_path, tmp_path)
    with zipfile.ZipFile(path) as z:
        tail = z.read("logs/publish.log").decode("utf-8")
    assert len(tail.encode("utf-8")) <= report_bundle.TAIL_BYTES
    assert tail.splitlines()[-1] == "строка 039999"
    assert tail.splitlines()[0].startswith("строка ")  # первая строка не оборвана


@pytest.mark.parametrize(
    "text",
    ["обычный текст без секретов", f"{Path.home()}/a", "client_secret=abcdef123456"],
)
def test_redact_is_idempotent(text: str) -> None:
    once = report_bundle.redact(text)
    assert report_bundle.redact(once) == once


def test_redact_repr_dict_and_bare_bot_token() -> None:
    text = "{'access_token': 'ya29.a0AfH6SMBabcdefghijklmnop12345', 'chat_id': 555222333}"
    out = report_bundle.redact(text)
    assert "ya29" not in out and "555222333" not in out
    assert "bot token 123456789:AAEhBOweik6ad9r_QXMENQjcrGbqCr4K-Xyz0 failed" not in (
        report_bundle.redact("bot token 123456789:AAEhBOweik6ad9r_QXMENQjcrGbqCr4K-Xyz0 failed")
    )


def test_redact_hides_known_value_without_prefix() -> None:
    assert "plainsecretvalue" not in report_bundle.redact(
        "x plainsecretvalue y", {"plainsecretvalue"}
    )


def test_redact_windows_home_path_escaped_in_json(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(report_bundle.Path, "home", staticmethod(lambda: Path("C:\\Users\\ivan")))
    out = report_bundle.redact('{"p": "C:\\\\Users\\\\ivan\\\\x.log"}')
    assert "ivan" not in out


def test_keyring_tokens_are_hidden(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    from reelsclipper import secrets

    monkeypatch.setattr(secrets, "get_token", lambda *a, **k: "opaquetokenvalue99")
    monkeypatch.setattr(secrets, "get_tg_token", lambda *a, **k: None)
    monkeypatch.setattr(secrets, "get_tmdb_key", lambda *a, **k: None)
    monkeypatch.setattr(
        secrets, "get_yt_credentials", lambda *a, **k: ("cid", "csecretvalue", "rtok")
    )
    assert "opaquetokenvalue99" in report_bundle.secret_values(settings, None)
    assert "csecretvalue" in report_bundle.secret_values(settings, None)
