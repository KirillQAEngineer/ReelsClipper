"""Сервис аккаунтов (фича 005, US3, T024): добавить, основной, удалить с решением."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from reelsclipper import accounts
from reelsclipper.config import Settings
from reelsclipper.models import IgAccount, PublicationStatus
from reelsclipper.publisher import queue_job
from reelsclipper.secrets import SERVICE
from reelsclipper.services import ServiceError
from reelsclipper.store import Store
from tests.fakes import FakeInstagram, MemoryKeyring
from tests.publish_helpers import NOW, prepared_job

S = PublicationStatus
TOKEN_A = "IGAAfirstAccountToken1234567890"
TOKEN_B = "IGAAsecondAccountToken123456789"


@pytest.fixture
def psettings(settings: Settings) -> Settings:
    return settings.model_copy(update={"timezone": "Europe/Moscow", "publish_times": ["18:00"]})


@pytest.fixture
def fakes() -> dict[str, FakeInstagram]:
    return {
        TOKEN_A: FakeInstagram(user_id="111", username="first"),
        TOKEN_B: FakeInstagram(user_id="222", username="second"),
    }


def _factory(fakes: dict[str, FakeInstagram]) -> Any:
    return lambda settings, token, user_id=None: fakes[token]


def _add(psettings: Settings, fakes: dict[str, FakeInstagram], token: str) -> IgAccount:
    account, _ = accounts.add(psettings, token, _factory(fakes), NOW)
    return account


@pytest.fixture
def two(psettings: Settings, fakes: dict[str, FakeInstagram]) -> tuple[IgAccount, IgAccount]:
    return _add(psettings, fakes, TOKEN_A), _add(psettings, fakes, TOKEN_B)


@pytest.fixture
def store(psettings: Settings) -> Iterator[Store]:
    with Store(psettings.db_path) as s:
        yield s


def test_second_account_is_added_first_stays_default(
    two: tuple[IgAccount, IgAccount], store: Store, memory_keyring: MemoryKeyring
) -> None:
    listed = store.list_accounts()
    assert [x.username for x in listed] == ["first", "second"]
    assert listed[0].is_default and not listed[1].is_default
    assert memory_keyring.data[(SERVICE, "instagram:111")] == TOKEN_A
    assert memory_keyring.data[(SERVICE, "instagram:222")] == TOKEN_B


def test_relogin_updates_token_without_duplicate(
    two: tuple[IgAccount, IgAccount],
    psettings: Settings,
    fakes: dict[str, FakeInstagram],
    store: Store,
    memory_keyring: MemoryKeyring,
) -> None:
    fresh = "IGAAsecondAccountRenewed98765432"
    fakes[fresh] = fakes[TOKEN_B]
    again = _add(psettings, fakes, fresh)
    assert again.id == two[1].id
    assert len(store.list_accounts()) == 2
    assert memory_keyring.data[(SERVICE, "instagram:222")] == fresh


def test_new_account_gets_standard_template(two: tuple[IgAccount, IgAccount], store: Store) -> None:
    for acc in two:
        tpl = store.default_template(acc.account_key)
        assert tpl is not None and tpl.name == "Стандартный"


def test_set_default_pins_old_rows(
    two: tuple[IgAccount, IgAccount], psettings: Settings, store: Store
) -> None:
    a, b = two
    job = prepared_job(store, psettings, (50, 90))
    pubs = queue_job(store, psettings, job, NOW)
    assert all(p.account_id is None for p in pubs)
    accounts.set_default(store, b.id)  # type: ignore[arg-type]
    assert store.get_account().id == b.id  # type: ignore[union-attr]
    # Reels, которые шли в основной, остаются за прежним основным.
    assert {p.account_id for p in store.list_publications()} == {a.id}


def test_remove_with_queued_needs_decision(
    two: tuple[IgAccount, IgAccount], psettings: Settings, store: Store
) -> None:
    b = two[1]
    job = prepared_job(store, psettings, (50, 90))
    queue_job(store, psettings, job, NOW, account_id=b.id)
    with pytest.raises(accounts.AccountInUse) as err:
        accounts.remove(psettings, store, b.id, NOW)  # type: ignore[arg-type]
    assert err.value.queued == 2 and err.value.code == 4
    assert store.get_account(b.id) is not None


def test_remove_move_to(
    two: tuple[IgAccount, IgAccount],
    psettings: Settings,
    store: Store,
    memory_keyring: MemoryKeyring,
) -> None:
    a, b = two
    queue_job(store, psettings, prepared_job(store, psettings, (50,)), NOW)
    queue_job(store, psettings, prepared_job(store, psettings, (50,)), NOW, account_id=b.id)
    same_slot = {p.slot_at for p in store.list_publications()}
    assert len(same_slot) == 1  # разные аккаунты в одном слоте
    done = accounts.remove(psettings, store, b.id, NOW, move_to=a.id)  # type: ignore[arg-type]
    assert done["moved"] == 1
    rows = store.list_publications()
    assert {p.account_id for p in rows} == {None, a.id}
    # У основного слот был занят: переведённый Reel встал на следующий день.
    assert len({p.slot_at for p in rows}) == 2
    assert store.get_account(b.id) is None
    assert (SERVICE, "instagram:222") not in memory_keyring.data
    assert (SERVICE, "instagram:111") in memory_keyring.data


def test_remove_unqueue(
    two: tuple[IgAccount, IgAccount], psettings: Settings, store: Store
) -> None:
    b = two[1]
    queue_job(store, psettings, prepared_job(store, psettings, (50, 90)), NOW, account_id=b.id)
    done = accounts.remove(psettings, store, b.id, NOW, unqueue=True)  # type: ignore[arg-type]
    assert done["unqueued"] == 2
    assert {p.status for p in store.list_publications()} == {S.REMOVED}


def test_remove_last_account_pauses_its_reels(
    psettings: Settings, fakes: dict[str, FakeInstagram], store: Store
) -> None:
    a = _add(psettings, fakes, TOKEN_A)
    queue_job(store, psettings, prepared_job(store, psettings, (50,)), NOW)
    done = accounts.remove(psettings, store, a.id, NOW)  # type: ignore[arg-type]
    assert done["paused"] == 1
    assert store.list_accounts() == []


def test_view_has_no_token(
    two: tuple[IgAccount, IgAccount], psettings: Settings, store: Store
) -> None:
    data = accounts.list_view(store, psettings, NOW)
    assert data["default_id"] == two[0].id
    text = repr(data)
    assert TOKEN_A not in text and TOKEN_B not in text
    second = data["accounts"][1]
    assert (second["username"], second["is_default"], second["queued"]) == ("second", False, 0)


def test_resolve_by_name_and_id(two: tuple[IgAccount, IgAccount], store: Store) -> None:
    assert accounts.resolve(store, "@second").id == two[1].id
    assert accounts.resolve(store, str(two[0].id)).username == "first"
    with pytest.raises(ServiceError):
        accounts.resolve(store, "@nobody")


def test_queue_account_unpauses_on_active_account(
    two: tuple[IgAccount, IgAccount], psettings: Settings, store: Store
) -> None:
    from reelsclipper.services import queue_account

    a, b = two
    queue_job(store, psettings, prepared_job(store, psettings, (50,)), NOW, account_id=b.id)
    pub = store.list_publications()[0]
    store.update_publication(pub.id, status=S.PAUSED)
    moved = queue_account(store, psettings, pub.id, a.id, NOW)  # type: ignore[arg-type]
    assert moved.status == S.QUEUED and moved.account_id == a.id
    store.update_publication(pub.id, status=S.UPLOADING)
    with pytest.raises(ServiceError):
        queue_account(store, psettings, pub.id, b.id, NOW)  # type: ignore[arg-type]


def test_failed_rows_need_decision_too(
    two: tuple[IgAccount, IgAccount], psettings: Settings, store: Store
) -> None:
    b = two[1]
    queue_job(store, psettings, prepared_job(store, psettings, (50,)), NOW, account_id=b.id)
    pub = store.list_publications()[0]
    store.update_publication(pub.id, status=S.FAILED, error="сбой")
    with pytest.raises(accounts.AccountInUse):
        accounts.remove(psettings, store, b.id, NOW)  # type: ignore[arg-type]
