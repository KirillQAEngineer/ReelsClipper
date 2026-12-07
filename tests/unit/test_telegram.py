"""Клиент Telegram на httpx.MockTransport, привязка канала и хранение (issue #109)."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from reelsclipper import telegram
from reelsclipper.adapters.telegram import TelegramClient, TelegramError
from reelsclipper.config import Settings
from reelsclipper.models import IgAccount
from reelsclipper.secrets import (
    SERVICE,
    delete_tg_token,
    get_tg_token,
    mask,
    set_tg_token,
)
from reelsclipper.store import Store
from tests.fakes import MemoryKeyring
from tests.publish_helpers import NOW

TOKEN = "123456789:AAH_fakeTokenForTestsOnly_1234567890"
Handler = Callable[[str, dict[str, Any]], tuple[int, dict[str, Any]]]


def client_for(handler: Handler) -> TelegramClient:
    def run(request: httpx.Request) -> httpx.Response:
        method = request.url.path.rsplit("/", 1)[-1]
        assert f"/bot{TOKEN}/" in request.url.path
        status, body = handler(method, json.loads(request.content or b"{}"))
        return httpx.Response(status, json=body)

    return TelegramClient(TOKEN, transport=httpx.MockTransport(run))


def ok(result: Any) -> tuple[int, dict[str, Any]]:
    return 200, {"ok": True, "result": result}


def err(code: int, text: str) -> tuple[int, dict[str, Any]]:
    return code, {"ok": False, "error_code": code, "description": text}


CHAT = {"id": -1001, "type": "channel", "title": "Кино", "username": "kino"}


def admin_update(chat: dict[str, Any], status: str = "administrator", post: bool = True) -> Any:
    return {
        "update_id": 1,
        "my_chat_member": {
            "chat": chat,
            "new_chat_member": {"status": status, "can_post_messages": post},
        },
    }


def test_me_returns_bot() -> None:
    c = client_for(lambda m, p: ok({"id": 7, "username": "clipbot"}))
    assert c.me().username == "clipbot"


def test_bad_token_is_auth_error_without_token_in_text() -> None:
    c = client_for(lambda m, p: err(401, "Unauthorized"))
    with pytest.raises(TelegramError) as info:
        c.me()
    assert info.value.kind == "auth"
    assert TOKEN not in str(info.value)


def test_network_error_does_not_leak_token() -> None:
    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"failed {request.url}")

    c = TelegramClient(TOKEN, transport=httpx.MockTransport(boom))
    with pytest.raises(TelegramError) as info:
        c.me()
    assert info.value.kind == "net"
    assert TOKEN not in str(info.value)


def test_channels_lists_admin_channels_and_drops_removed() -> None:
    other = {"id": -1002, "type": "channel", "title": "Старый"}
    updates = [
        admin_update(CHAT),
        admin_update(other),
        admin_update(other, status="kicked"),
        admin_update({"id": -5, "type": "group", "title": "Чат"}),
        admin_update({"id": -1003, "type": "channel", "title": "Без прав"}, post=False),
    ]
    c = client_for(lambda m, p: ok(updates))
    assert [ch.chat_id for ch in c.channels()] == ["-1001"]


def _resolve_handler(member: dict[str, Any], chat: dict[str, Any] = CHAT) -> Handler:
    def handler(method: str, params: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        if method == "getChat":
            return ok(chat)
        if method == "getMe":
            return ok({"id": 7, "username": "clipbot"})
        assert method == "getChatMember"
        assert params["user_id"] == 7
        return ok(member)

    return handler


def test_resolve_ok() -> None:
    c = client_for(_resolve_handler({"status": "administrator", "can_post_messages": True}))
    assert c.resolve("@kino").chat_id == "-1001"


def test_resolve_creator_ok() -> None:
    assert client_for(_resolve_handler({"status": "creator"})).resolve("@kino").title == "Кино"


def test_resolve_rejects_non_admin_and_missing_post_right() -> None:
    with pytest.raises(TelegramError) as info:
        client_for(_resolve_handler({"status": "member"})).resolve("@kino")
    assert info.value.kind == "rights"
    with pytest.raises(TelegramError) as info2:
        client_for(
            _resolve_handler({"status": "administrator", "can_post_messages": False})
        ).resolve("@kino")
    assert "права публиковать" in str(info2.value)


def test_resolve_rejects_group_and_unknown_chat() -> None:
    group = {"id": -5, "type": "supergroup", "title": "Чат"}
    with pytest.raises(TelegramError):
        client_for(_resolve_handler({"status": "creator"}, group)).resolve("@chat")
    c = client_for(lambda m, p: err(400, "Bad Request: chat not found"))
    with pytest.raises(TelegramError) as info:
        c.resolve("@nope")
    assert info.value.kind == "chat"


def test_send_text_returns_message_id() -> None:
    seen: dict[str, Any] = {}

    def handler(method: str, params: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        seen.update(params, method=method)
        return ok({"message_id": 42})

    assert client_for(handler).send_text("-1001", "привет") == 42
    assert seen["chat_id"] == "-1001" and seen["method"] == "sendMessage"


def test_mask_cuts_token_from_url_text() -> None:
    assert TOKEN.split(":")[1] not in mask(f"POST https://api.telegram.org/bot{TOKEN}/getMe")


def test_token_storage_roundtrip(memory_keyring: MemoryKeyring, settings: Settings) -> None:
    assert get_tg_token(settings) is None
    assert set_tg_token(TOKEN)
    assert memory_keyring.data[(SERVICE, "telegram")] == TOKEN
    assert get_tg_token(settings) == TOKEN
    delete_tg_token()
    assert get_tg_token(settings) is None


def test_token_from_env_when_no_keyring(memory_keyring: MemoryKeyring, settings: Settings) -> None:
    memory_keyring.available = False
    assert not set_tg_token(TOKEN)
    s = settings.model_copy(update={"tg_bot_token": SecretStr(TOKEN)})
    assert get_tg_token(s) == TOKEN


def test_make_client_without_token_explains(settings: Settings) -> None:
    with pytest.raises(TelegramError, match="tg login"):
        telegram.make_client(settings)


@pytest.fixture
def account(store: Store) -> IgAccount:
    from datetime import timedelta

    return store.upsert_account(
        IgAccount(
            ig_user_id="111",
            username="first",
            account_type="BUSINESS",
            token_issued_at=NOW,
            token_expires_at=NOW + timedelta(days=60),
        )
    )


def test_link_unlink_and_survives_relogin(store: Store, account: IgAccount) -> None:
    assert account.tg_chat_id is None
    c = client_for(_resolve_handler({"status": "creator"}))
    channel = telegram.link(store, c, account, "@kino")
    linked = store.get_account(account.id)
    assert linked is not None and linked.tg_chat_id == channel.chat_id
    assert linked.tg_linked_at is not None
    again = store.upsert_account(linked.model_copy(update={"username": "renamed"}))
    assert again.tg_chat_id == channel.chat_id
    assert telegram.unlink(store, again) is True
    cleared = store.get_account(account.id)
    assert cleared is not None and cleared.tg_chat_id is None and cleared.tg_linked_at is None
    assert telegram.unlink(store, cleared) is False


def test_two_accounts_may_share_one_channel(store: Store, account: IgAccount) -> None:
    from datetime import timedelta

    second = store.upsert_account(
        IgAccount(
            ig_user_id="222",
            username="second",
            account_type="BUSINESS",
            token_issued_at=NOW,
            token_expires_at=NOW + timedelta(days=60),
        )
    )
    assert account.id and second.id
    store.set_account_telegram(account.id, "-1001", "Кино")
    store.set_account_telegram(second.id, "-1001", "Кино")
    assert [a.tg_chat_id for a in store.list_accounts()] == ["-1001", "-1001"]


def test_delete_account_drops_binding(store: Store, account: IgAccount) -> None:
    assert account.id
    store.set_account_telegram(account.id, "-1001", "Кино")
    store.delete_account(account.id)
    assert store.list_accounts() == []


def test_send_test_requires_channel(store: Store, account: IgAccount) -> None:
    c = client_for(lambda m, p: ok({"message_id": 1}))
    with pytest.raises(TelegramError, match="tg link"):
        telegram.send_test(c, account)


def test_tg_post_one_per_publication_and_cascade(store: Store, settings: Settings) -> None:
    from reelsclipper.models import TgStatus
    from reelsclipper.publisher import queue_job
    from tests.publish_helpers import prepared_job

    job = prepared_job(store, settings, (50,))
    queue_job(store, settings, job, NOW)
    pub = store.job_publications(job.id)[0]
    assert store.get_tg_post(pub.id) is None
    assert store.add_tg_post(pub.id, "-1001") is True
    assert store.add_tg_post(pub.id, "-1001") is False
    post = store.get_tg_post(pub.id)
    assert post is not None and post.status == TgStatus.PENDING
    done = store.update_tg_post(post.id, status=TgStatus.SENT, message_id=9, sent_at=NOW)
    assert done.status == TgStatus.SENT and done.message_id == 9
    with pytest.raises(Exception, match="Нельзя менять"):
        store.update_tg_post(post.id, publication_id=2)
    assert store.list_tg_posts((TgStatus.FAILED,)) == []
    store.delete_job(job.id)
    assert store.list_tg_posts() == []


def test_migration_v7_adds_telegram(tmp_path: Any) -> None:
    import sqlite3

    db = tmp_path / "old.db"
    Store(db).close()
    conn = sqlite3.connect(db)
    conn.executescript(
        "ALTER TABLE ig_accounts DROP COLUMN tg_chat_id;"
        " ALTER TABLE ig_accounts DROP COLUMN tg_chat_title;"
        " ALTER TABLE ig_accounts DROP COLUMN tg_linked_at;"
        " DROP TABLE tg_posts; PRAGMA user_version = 7;"
    )
    conn.close()
    with Store(db) as store:
        assert store.list_tg_posts() == []
        store.upsert_account(
            IgAccount(
                ig_user_id="1",
                username="a",
                account_type="BUSINESS",
                token_issued_at=NOW,
                token_expires_at=NOW.replace(year=NOW.year + 1),
            )
        )
        acc = store.get_account()
        assert acc is not None and acc.tg_chat_id is None


def test_bad_token_format_rejected_without_leak() -> None:
    with pytest.raises(TelegramError) as info:
        TelegramClient("abc def\nxyz")
    assert info.value.kind == "auth" and "abc" not in str(info.value)


def test_send_text_over_limit_is_refused_before_request() -> None:
    def never(method: str, params: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        raise AssertionError("запрос не должен уйти")

    with pytest.raises(TelegramError) as info:
        client_for(never).send_text("-1001", "я" * 5000)
    assert info.value.kind == "size"


def test_rate_limit_and_webhook_messages() -> None:
    c = client_for(
        lambda m, p: (
            429,
            {"ok": False, "description": "Too Many", "parameters": {"retry_after": 7}},
        )
    )
    with pytest.raises(TelegramError, match="7 с"):
        c.me()
    with pytest.raises(TelegramError, match="webhook"):
        client_for(lambda m, p: err(409, "Conflict: webhook is active")).channels()


def test_send_video_multipart_with_thumbnail(tmp_path: Any) -> None:
    seen: dict[str, Any] = {}

    def run(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path.rsplit("/", 1)[-1]
        seen["ctype"] = request.headers["content-type"]
        seen["body"] = request.content
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 77}})

    video, thumb = tmp_path / "r.mp4", tmp_path / "c.jpg"
    video.write_bytes(b"VIDEOBYTES")
    thumb.write_bytes(b"THUMBBYTES")
    c = TelegramClient(TOKEN, transport=httpx.MockTransport(run))
    assert c.send_video("-1001", video, "подпись", thumb) == 77
    assert seen["path"] == "sendVideo" and seen["ctype"].startswith("multipart/form-data")
    body = seen["body"]
    assert b"VIDEOBYTES" in body and b"THUMBBYTES" in body and b'name="thumbnail"' in body
    assert "подпись".encode() in body


def test_send_video_refuses_big_file_and_long_caption_before_request(tmp_path: Any) -> None:
    def never(request: httpx.Request) -> httpx.Response:
        raise AssertionError("запрос не должен уйти")

    c = TelegramClient(TOKEN, transport=httpx.MockTransport(never))
    big = tmp_path / "big.mp4"
    with big.open("wb") as f:
        f.truncate(51 * 1024 * 1024)
    with pytest.raises(TelegramError) as info:
        c.send_video("-1001", big, "x")
    assert info.value.kind == "size" and "50 МБ" in str(info.value)
    small = tmp_path / "s.mp4"
    small.write_bytes(b"x")
    with pytest.raises(TelegramError, match="1024"):
        c.send_video("-1001", small, "я" * 1025)


def test_oversized_thumbnail_is_skipped(tmp_path: Any) -> None:
    seen: dict[str, Any] = {}

    def run(request: httpx.Request) -> httpx.Response:
        seen["body"] = request.content
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})

    video, thumb = tmp_path / "r.mp4", tmp_path / "c.jpg"
    video.write_bytes(b"V")
    thumb.write_bytes(b"T" * (201 * 1024))
    TelegramClient(TOKEN, transport=httpx.MockTransport(run)).send_video("-1001", video, "p", thumb)
    assert b'name="thumbnail"' not in seen["body"]


def test_send_photo_and_limits(tmp_path: Any) -> None:
    seen: dict[str, Any] = {}

    def run(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path.rsplit("/", 1)[-1]
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 5}})

    photo = tmp_path / "c.jpg"
    photo.write_bytes(b"jpg")
    c = TelegramClient(TOKEN, transport=httpx.MockTransport(run))
    assert c.send_photo("-1001", photo, "подпись") == 5 and seen["path"] == "sendPhoto"
    with pytest.raises(TelegramError, match="1024"):
        c.send_photo("-1001", photo, "я" * 1025)
