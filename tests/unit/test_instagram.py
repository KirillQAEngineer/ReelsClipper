"""HTTP-клиент Instagram на httpx.MockTransport (research.md R1, R2, R10, R12)."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

import httpx
import pytest

from reelsclipper.adapters.instagram import InstagramClient
from reelsclipper.errors import IgAuthError, IgError, IgQuotaError, IgTransientError

TOKEN = "IGAAtestToken1234567890"
UID = "17841400000000000"


def _client(handler: Callable[[httpx.Request], httpx.Response], **kw: Any) -> InstagramClient:
    return InstagramClient(TOKEN, "v23.0", transport=httpx.MockTransport(handler), **kw)


def _form(request: httpx.Request) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(request.content.decode()).items()}


def test_me_sets_user_id() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200, json={"user_id": UID, "username": "kirill", "account_type": "MEDIA_CREATOR"}
        )

    client = _client(handler)
    me = client.me()
    assert me["username"] == "kirill" and client.user_id == UID
    url = seen[0].url
    assert url.host == "graph.instagram.com" and url.path == "/v23.0/me"
    assert url.params["access_token"] == TOKEN
    assert url.params["fields"] == "user_id,username,account_type"


def test_create_container_upload_status_publish(tmp_path: Path) -> None:
    reel = tmp_path / "reel.mp4"
    reel.write_bytes(b"x" * 3000)
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        path = request.url.path
        if path.endswith(f"/{UID}/media") and request.method == "POST":
            return httpx.Response(200, json={"id": "c1"})
        if request.url.host == "rupload.facebook.com":
            return httpx.Response(200, json={"success": True, "message": "Upload successful"})
        if path.endswith("/c1"):
            return httpx.Response(200, json={"status_code": "FINISHED", "status": "Finished"})
        if path.endswith("/media_publish"):
            return httpx.Response(200, json={"id": "m1"})
        if path.endswith("/m1"):
            return httpx.Response(200, json={"permalink": "https://www.instagram.com/reel/X/"})
        raise AssertionError(path)

    client = _client(handler, user_id=UID)
    assert client.create_reel_container("Описание #reels", 1000) == "c1"
    create = _form(seen[0])
    assert create == {
        "media_type": "REELS",
        "upload_type": "resumable",
        "caption": "Описание #reels",
        "thumb_offset": "1000",
        "share_to_feed": "true",
    }

    client.upload("c1", reel)
    up = seen[1]
    assert str(up.url).startswith("https://rupload.facebook.com/ig-api-upload/v23.0/c1")
    assert up.headers["Authorization"] == f"OAuth {TOKEN}"
    assert up.headers["offset"] == "0" and up.headers["file_size"] == "3000"
    assert up.read() == b"x" * 3000

    assert client.container_status("c1") == ("FINISHED", "Finished")
    assert seen[2].url.params["fields"] == "status_code,status"
    assert client.publish("c1") == "m1"
    assert _form(seen[3]) == {"creation_id": "c1"}
    assert client.permalink("m1") == "https://www.instagram.com/reel/X/"


def test_recent_media_limit_and_refresh() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/media"):
            assert request.url.params["fields"] == "id,caption,permalink,timestamp"
            return httpx.Response(200, json={"data": [{"id": "m1", "caption": "a"}]})
        if request.url.path.endswith("/content_publishing_limit"):
            return httpx.Response(
                200, json={"data": [{"quota_usage": 3, "config": {"quota_total": 100}}]}
            )
        if request.url.path == "/refresh_access_token":
            assert request.url.params["grant_type"] == "ig_refresh_token"
            assert request.url.params["access_token"] == TOKEN
            return httpx.Response(
                200, json={"access_token": "IGAAnew1234567", "expires_in": 5184000}
            )
        raise AssertionError(request.url)

    client = _client(handler, user_id=UID)
    assert client.recent_media() == [{"id": "m1", "caption": "a"}]
    assert client.publishing_limit() == (3, 100)
    assert client.refresh_token() == ("IGAAnew1234567", 5184000)
    assert client.token == "IGAAnew1234567"


def _error(status: int, **err: Any) -> Callable[[httpx.Request], httpx.Response]:
    return lambda request: httpx.Response(status, json={"error": {"message": "Ошибка"} | err})


@pytest.mark.parametrize(
    ("status", "err", "exc"),
    [
        (400, {"code": 190, "error_subcode": 463}, IgAuthError),
        (403, {"code": 10}, IgAuthError),
        (400, {"code": 9, "error_subcode": 2207042}, IgQuotaError),
        (400, {"code": 4}, IgTransientError),
        (400, {"code": 100, "is_transient": True}, IgTransientError),
        (500, {"code": 1}, IgTransientError),
        (503, {}, IgTransientError),
        (429, {}, IgTransientError),
        (400, {"code": 100}, IgError),
    ],
)
def test_graph_errors_map_to_exceptions(
    status: int, err: dict[str, Any], exc: type[IgError]
) -> None:
    client = _client(_error(status, **err), user_id=UID)
    with pytest.raises(exc) as info:
        client.publishing_limit()
    assert type(info.value) is exc
    assert TOKEN not in str(info.value)


def test_network_error_is_transient() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"boom {request.url}")

    with pytest.raises(IgTransientError) as info:
        _client(handler, user_id=UID).container_status("c1")
    assert TOKEN not in str(info.value)


def test_error_message_is_masked() -> None:
    client = _client(_error(400, code=100, message=f"bad access_token={TOKEN}"), user_id=UID)
    with pytest.raises(IgError) as info:
        client.me()
    assert TOKEN not in str(info.value)


def test_missing_ids_raise() -> None:
    client = _client(lambda r: httpx.Response(200, json={}), user_id=UID)
    with pytest.raises(IgError):
        client.create_reel_container("x", 0)
    with pytest.raises(IgError):
        client.publish("c1")
    with pytest.raises(IgError):
        client.refresh_token()
