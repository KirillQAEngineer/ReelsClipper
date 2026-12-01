"""Токены по аккаунтам (фича 005, R7): свой ключ, перенос общего ключа фичи 002."""

from __future__ import annotations

from reelsclipper import secrets
from tests.fakes import MemoryKeyring

OLD = "IGAAlegacyTokenForMainAccount123"
SECOND = "IGAAsecondAccountToken4567890"


def test_legacy_token_moves_to_default_account(memory_keyring: MemoryKeyring) -> None:
    assert secrets.set_token(OLD)
    # Не основной аккаунт общий ключ не получает.
    assert secrets.get_account_token(None, "2", is_default=False) is None
    assert secrets.get_account_token(None, "1", is_default=True) == OLD
    assert memory_keyring.data[(secrets.SERVICE, "instagram:1")] == OLD
    assert (secrets.SERVICE, secrets.ACCOUNT) not in memory_keyring.data
    assert secrets.get_account_token(None, "1", is_default=True) == OLD


def test_tokens_are_separate(memory_keyring: MemoryKeyring) -> None:
    secrets.set_token(OLD, "1")
    secrets.set_token(SECOND, "2")
    assert secrets.get_account_token(None, "1", is_default=True) == OLD
    assert secrets.get_account_token(None, "2", is_default=False) == SECOND
    secrets.delete_token("2")
    assert secrets.get_account_token(None, "2", is_default=False) is None
    assert secrets.get_account_token(None, "1", is_default=True) == OLD
    assert secrets.mask(f"{OLD} {SECOND}") == "*** ***"
