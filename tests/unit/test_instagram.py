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
    # rupload не принимает chunked: тело должно идти с Content-Length.
    assert up.headers["Content-Length"] == "3000"
    assert "Transfer-Encoding" not in up.headers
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


def test_create_story_container_has_no_caption() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"id": "s1"})

    client = _client(handler, user_id=UID)
    assert client.create_story_container() == "s1"
    assert _form(seen[0]) == {"media_type": "STORIES", "upload_type": "resumable"}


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


# --- ключ через Facebook Login (EAA…) --------------------------------------------------

FB_TOKEN = "EAAtestSystemUserToken1234567890"


def _fb(handler: Callable[[httpx.Request], httpx.Response], **kw: Any) -> InstagramClient:
    return InstagramClient(FB_TOKEN, "v23.0", transport=httpx.MockTransport(handler), **kw)


def test_facebook_token_uses_facebook_graph_with_known_id(tmp_path: Path) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == f"/v23.0/{UID}":
            return httpx.Response(200, json={"id": UID, "username": "kino_lavina"})
        if request.url.path.endswith("/debug_token"):
            return httpx.Response(200, json={"data": {"is_valid": True, "expires_at": 0}})
        if request.url.path.endswith("/content_publishing_limit"):
            return httpx.Response(
                200, json={"data": [{"quota_usage": 1, "config": {"quota_total": 50}}]}
            )
        if request.url.path.endswith(f"/{UID}/media"):
            return httpx.Response(200, json={"id": "c9"})
        return httpx.Response(404, json={"error": {"message": "нет", "code": 100}})

    client = _fb(handler, user_id=UID)
    me = client.me()
    assert me == {"user_id": UID, "username": "kino_lavina", "account_type": "BUSINESS"}
    assert client.token_expires_in() == 0
    assert client.publishing_limit() == (1, 50)
    assert client.create_reel_container("текст", 1000) == "c9"
    assert {r.url.host for r in seen} == {"graph.facebook.com"}
    debug = next(r for r in seen if r.url.path.endswith("/debug_token"))
    assert debug.url.params["input_token"] == FB_TOKEN
    with pytest.raises(IgError, match="не продлевается"):
        client.refresh_token()


def test_facebook_token_finds_account_via_pages() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v23.0/me/accounts":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"id": "p1"},
                        {"id": "p2", "instagram_business_account": {"id": UID, "username": "kino"}},
                    ]
                },
            )
        if request.url.path == f"/v23.0/{UID}":
            return httpx.Response(200, json={"id": UID, "username": "kino_lavina"})
        return httpx.Response(404, json={"error": {"message": "нет", "code": 100}})

    client = _fb(handler)
    assert client.me()["user_id"] == UID and client.user_id == UID


def test_facebook_token_without_pages_asks_for_id() -> None:
    from reelsclipper.adapters.instagram import IgAccountNotFound

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v23.0/me/accounts":
            return httpx.Response(200, json={"data": []})
        return httpx.Response(
            400, json={"error": {"message": "Unsupported get request", "code": 100}}
        )

    with pytest.raises(IgAccountNotFound, match="укажи ID"):
        _fb(handler).me()
    with pytest.raises(IgAccountNotFound, match="не нашёл"):
        _fb(handler, user_id="123").me()


def test_facebook_token_expiry_from_debug_token() -> None:
    import time

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": {"expires_at": int(time.time()) + 3600}})

    assert 3500 < (_fb(handler).token_expires_in() or 0) <= 3600
    assert InstagramClient(TOKEN, "v23.0").token_expires_in() is None


def test_upload_reports_progress(tmp_path: Path) -> None:
    reel = tmp_path / "reel.mp4"
    reel.write_bytes(b"x" * (2 * 1024 * 1024 + 10))

    def handler(request: httpx.Request) -> httpx.Response:
        request.read()
        return httpx.Response(200, json={"success": True})

    client = _client(handler)
    seen: list[tuple[int, int]] = []
    client.on_upload_progress = lambda done, total: seen.append((done, total))
    client.upload("c1", reel)
    size = reel.stat().st_size
    assert seen[-1] == (size, size) and len(seen) == 3


def test_upload_error_from_rupload_debug_info(tmp_path: Path) -> None:
    reel = tmp_path / "reel.mp4"
    reel.write_bytes(b"x" * 100)

    def handler(request: httpx.Request) -> httpx.Response:
        request.read()
        return httpx.Response(
            400,
            json={
                "debug_info": {
                    "retriable": False,
                    "type": "ProcessingFailedError",
                    "message": "Request processing failed",
                }
            },
        )

    with pytest.raises(IgError) as err:
        _client(handler).upload("c1", reel)
    assert not isinstance(err.value, IgTransientError)
    assert "ProcessingFailedError" in str(err.value)
    assert "Request processing failed" in str(err.value)


def test_upload_retriable_rupload_error_is_transient(tmp_path: Path) -> None:
    reel = tmp_path / "reel.mp4"
    reel.write_bytes(b"x" * 100)

    def handler(request: httpx.Request) -> httpx.Response:
        request.read()
        return httpx.Response(
            400, json={"debug_info": {"retriable": True, "type": "UploadError", "message": "x"}}
        )

    with pytest.raises(IgTransientError):
        _client(handler).upload("c1", reel)


# --- статистика медиа (окно аккаунта, #114) -----------------------------------------------


def _stats_handler(insights: httpx.Response) -> Callable[[httpx.Request], httpx.Response]:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/m1/insights"):
            assert request.url.params["metric"] == "views"
            return insights
        assert request.url.path.endswith("/m1")
        assert request.url.params["fields"] == "like_count,comments_count"
        return httpx.Response(200, json={"like_count": 120, "comments_count": 7, "id": "m1"})

    return handler


def test_media_stats_with_views() -> None:
    insights = httpx.Response(
        200, json={"data": [{"name": "views", "period": "lifetime", "values": [{"value": 4300}]}]}
    )
    assert _client(_stats_handler(insights)).media_stats("m1") == {
        "likes": 120,
        "comments": 7,
        "views": 4300,
    }


def test_media_stats_without_insights_permission_has_no_views() -> None:
    denied = httpx.Response(
        400, json={"error": {"message": "Permission missing", "code": 10, "type": "OAuthException"}}
    )
    assert _client(_stats_handler(denied)).media_stats("m1") == {
        "likes": 120,
        "comments": 7,
        "views": None,
    }


def test_media_stats_bad_token_and_network_still_fail() -> None:
    expired = httpx.Response(400, json={"error": {"message": "Session expired", "code": 190}})
    with pytest.raises(IgAuthError):
        _client(_stats_handler(expired)).media_stats("m1")
    down = httpx.Response(503, json={"error": {"message": "down", "code": 2}})
    with pytest.raises(IgTransientError):
        _client(_stats_handler(down)).media_stats("m1")


# --- Business Discovery (#115) -------------------------------------------------------------


def test_business_discovery_parses_media_and_needs_facebook_token() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path.endswith("/me"):
            return httpx.Response(200, json={"id": UID})
        return httpx.Response(
            200,
            json={
                "business_discovery": {
                    "media": {
                        "data": [
                            {
                                "id": "1",
                                "permalink": "https://www.instagram.com/reel/a/",
                                "thumbnail_url": "https://cdn/t.jpg",
                                "media_type": "VIDEO",
                                "media_product_type": "REELS",
                                "like_count": 40,
                                "comments_count": 3,
                                "view_count": 900,
                            },
                            {"id": "2", "media_type": "IMAGE", "like_count": 5},
                        ]
                    },
                    "id": "99",
                },
                "id": UID,
            },
        )

    client = InstagramClient(
        "EAAfacebookToken1234567890", transport=httpx.MockTransport(handler), user_id=UID
    )
    rows = client.business_discovery("some.channel", 50)
    assert [(r["id"], r["video"], r["likes"], r["views"]) for r in rows] == [
        ("1", True, 40, 900),
        ("2", False, 5, None),
    ]
    req = seen[-1]
    assert req.url.host == "graph.facebook.com" and req.url.path.endswith(f"/{UID}")
    assert "business_discovery.username(some.channel)" in req.url.params["fields"]
    with pytest.raises(IgError, match="Facebook Login"):
        _client(handler).business_discovery("x")


def test_dm_conversations_and_send_instagram_login() -> None:
    import json as _json

    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path.endswith("/conversations"):
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": "c1",
                            "messages": {
                                "data": [
                                    {
                                        "id": "m_old",
                                        "created_time": "2026-12-15T10:00:00+0000",
                                        "from": {"id": "u1"},
                                        "message": "раньше",
                                    },
                                    {
                                        "id": "m_new",
                                        "created_time": "2026-12-15T11:00:00+0000",
                                        "from": {"id": "u1"},
                                        "message": "цена?",
                                    },
                                ]
                            },
                        }
                    ]
                },
            )
        return httpx.Response(200, json={"recipient_id": "u1", "message_id": "mid.1"})

    client = _client(handler, user_id=UID)
    convs = client.dm_conversations()
    assert [m["id"] for m in convs[0]["messages"]] == ["m_new", "m_old"]
    assert convs[0]["messages"][0]["from_id"] == "u1"
    assert seen[0].url.host == "graph.instagram.com"
    assert seen[0].url.path == f"/v23.0/{UID}/conversations"
    assert seen[0].url.params["platform"] == "instagram"
    assert client.send_dm("u1", "ответ") == "mid.1"
    body = _json.loads(seen[1].content)
    assert seen[1].url.path == f"/v23.0/{UID}/messages"
    assert body == {"recipient": {"id": "u1"}, "message": {"text": "ответ"}}
    assert "HUMAN_AGENT" not in seen[1].content.decode()


def test_dm_facebook_login_uses_page_token() -> None:
    import json as _json

    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path.endswith("/me/accounts"):
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": "P1",
                            "access_token": "PAGE",
                            "instagram_business_account": {"id": UID},
                        }
                    ]
                },
            )
        return httpx.Response(200, json={"data": [], "message_id": "mid.2"})

    client = InstagramClient(
        "EAAfacebookToken1234567890",
        "v23.0",
        user_id=UID,
        transport=httpx.MockTransport(handler),
    )
    assert client.dm_conversations() == []
    assert seen[-1].url.path == "/v23.0/P1/conversations"
    assert seen[-1].url.params["access_token"] == "PAGE"
    client.send_dm("u1", "x")
    assert _json.loads(seen[-1].content)["messaging_type"] == "RESPONSE"
