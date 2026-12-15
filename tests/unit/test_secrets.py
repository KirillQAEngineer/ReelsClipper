"""Токен в хранилище секретов, фолбэк на .env и маскирование (research.md R11, FR-012)."""

from __future__ import annotations

from pathlib import Path

import keyring
from pydantic import SecretStr

from reelsclipper import secrets
from reelsclipper.config import Settings
from reelsclipper.joblog import JobLog
from tests.fakes import MemoryKeyring

TOKEN = "IGAAsecretForSecretsTest987654"


def test_set_get_delete_via_keyring(memory_keyring: MemoryKeyring) -> None:
    assert secrets.can_store()
    assert secrets.set_token(TOKEN)
    assert memory_keyring.data[(secrets.SERVICE, secrets.ACCOUNT)] == TOKEN
    assert secrets.get_token() == TOKEN
    secrets.delete_token()
    assert secrets.get_token() is None


def test_fallback_to_env_when_no_keyring(settings: Settings) -> None:
    keyring.set_keyring(MemoryKeyring(available=False))
    with_token = settings.model_copy(update={"ig_access_token": SecretStr(TOKEN)})
    assert secrets.get_token(with_token) == TOKEN
    assert secrets.get_token(settings) is None


def test_no_store_reports_false() -> None:
    from keyring.backends.fail import Keyring as FailKeyring

    keyring.set_keyring(FailKeyring())
    assert not secrets.can_store()
    assert not secrets.set_token(TOKEN)
    secrets.delete_token()  # не падает


def test_mask_patterns() -> None:
    assert secrets.mask(f"GET /me?access_token={TOKEN}&x=1") == "GET /me?access_token=***&x=1"
    assert secrets.mask(f"Authorization: OAuth {TOKEN}") == "Authorization: OAuth ***"
    assert secrets.mask(f'{{"access_token": "{TOKEN}"}}') == '{"access_token": "***"}'
    secrets.remember(TOKEN)
    assert secrets.mask(f"просто {TOKEN} в тексте") == "просто *** в тексте"
    secrets.remember("short")  # короткие строки не запоминаются
    assert secrets.mask("short") == "short"


def test_log_never_contains_token(tmp_path: Path) -> None:
    secrets.remember(TOKEN)
    with JobLog(tmp_path, name="publish.log") as log:
        log.info("x", url=f"https://graph.instagram.com/me?access_token={TOKEN}")
        log.error("y", header=f"OAuth {TOKEN}", raw=TOKEN)
    text = (tmp_path / "publish.log").read_text(encoding="utf-8")
    assert TOKEN not in text and "***" in text


def test_yt_credentials_roundtrip_and_mask(settings) -> None:  # type: ignore[no-untyped-def]
    from reelsclipper import secrets

    assert secrets.get_yt_credentials(settings) is None
    assert secrets.set_yt_credentials("cid", "GOCSPX-secret12345", "1//refresh12345")
    assert secrets.get_yt_credentials(settings) == ("cid", "GOCSPX-secret12345", "1//refresh12345")
    assert "refresh12345" not in secrets.mask("token 1//refresh12345 and refresh_token=abc123xyz")
    secrets.delete_yt_credentials()
    assert secrets.get_yt_credentials(settings) is None


def test_yt_credentials_from_env(settings) -> None:  # type: ignore[no-untyped-def]
    from pydantic import SecretStr

    from reelsclipper import secrets

    cfg = settings.model_copy(
        update={
            "yt_client_id": "cid",
            "yt_client_secret": SecretStr("s3cret-value"),
            "yt_refresh_token": SecretStr("1//r"),
        }
    )
    assert secrets.get_yt_credentials(cfg) == ("cid", "s3cret-value", "1//r")
