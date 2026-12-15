"""Адаптер YouTube: вход, обновление доступа, загрузка с докачкой (#142)."""

from __future__ import annotations

import json
import threading
from pathlib import Path

import httpx
import pytest

from reelsclipper.adapters import youtube as yt
from reelsclipper.adapters.youtube import Credentials, YouTubeClient, YouTubeError

CREDS = Credentials("cid.apps.googleusercontent.com", "GOCSPX-secretsecret", "1//refreshtoken")


def token_ok(request: httpx.Request) -> httpx.Response | None:
    if str(request.url) == yt.TOKEN_URL:
        return httpx.Response(200, json={"access_token": "ya29.access", "expires_in": 3600})
    return None


def make_client(handler) -> YouTubeClient:  # type: ignore[no-untyped-def]
    def wrapped(request: httpx.Request) -> httpx.Response:
        return token_ok(request) or handler(request)

    return YouTubeClient(CREDS, transport=httpx.MockTransport(wrapped), sleep=lambda s: None)


def test_pkce_and_auth_url() -> None:
    verifier, challenge = yt.new_pkce()
    assert len(verifier) >= 43 and challenge and "=" not in challenge
    url = yt.auth_url("cid", "http://127.0.0.1:5555", challenge, "st")
    assert "code_challenge_method=S256" in url and "access_type=offline" in url
    assert "youtube.upload" in url and "client_secret" not in url


def test_client_needs_refresh_token() -> None:
    with pytest.raises(YouTubeError) as exc:
        YouTubeClient(Credentials("a", "b"))
    assert exc.value.kind == "auth"


def test_channel_ok_and_none() -> None:
    def ok(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer ya29.access"
        return httpx.Response(200, json={"items": [{"id": "UC1", "snippet": {"title": "Мой"}}]})

    with make_client(ok) as client:
        assert client.channel() == yt.Channel("UC1", "Мой")
    empty = make_client(lambda r: httpx.Response(200, json={"items": []}))
    with empty as client, pytest.raises(YouTubeError, match="нет канала"):
        client.channel()


def test_invalid_grant_means_login_again() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": "invalid_grant"})

    client = YouTubeClient(CREDS, transport=httpx.MockTransport(handler))
    with pytest.raises(YouTubeError) as exc:
        client.channel()
    assert exc.value.kind == "auth" and "yt login" in str(exc.value)


def test_quota_error_kind() -> None:
    body = {"error": {"message": "x", "errors": [{"reason": "quotaExceeded"}]}}
    denied = make_client(lambda r: httpx.Response(403, json=body))
    with denied as client, pytest.raises(YouTubeError) as exc:
        client.channel()
    assert exc.value.kind == "quota"


def test_network_error_does_not_leak_secret() -> None:
    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"fail {request.url} 1//refreshtoken")

    client = YouTubeClient(CREDS, transport=httpx.MockTransport(boom))
    with pytest.raises(YouTubeError) as exc:
        client.channel()
    assert exc.value.kind == "net" and "refreshtoken" not in str(exc.value)


def video(tmp_path: Path, size: int = 3_000_000) -> Path:
    path = tmp_path / "reel.mp4"
    path.write_bytes(b"x" * size)
    return path


def test_upload_happy_path(tmp_path: Path) -> None:
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and str(request.url).startswith(yt.UPLOAD_URL):
            seen["meta"] = json.loads(request.content)
            return httpx.Response(200, headers={"Location": "https://up.example/s1"})
        assert request.method == "PUT"
        seen["range"] = request.headers["Content-Range"]
        seen["len"] = len(request.content)
        return httpx.Response(200, json={"id": "VID1"})

    path = video(tmp_path)
    marks: list[tuple[int, int]] = []
    with make_client(handler) as client:
        session = client.start_upload(path, title="Хук #Shorts", description="описание")
        assert client.send(session, path, lambda d, t: marks.append((d, t))) == "VID1"
    assert seen["meta"]["status"] == {"privacyStatus": "public", "selfDeclaredMadeForKids": False}  # type: ignore[index]
    assert seen["range"] == "bytes 0-2999999/3000000" and seen["len"] == 3_000_000
    assert marks and marks[-1] == (3_000_000, 3_000_000)


def test_upload_resumes_after_cut(tmp_path: Path) -> None:
    path = video(tmp_path, 2_000_000)
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        rng = request.headers.get("Content-Range", "")
        calls.append(rng)
        if rng == "bytes 0-1999999/2000000" and calls.count(rng) == 1:
            raise httpx.ReadError("cut")
        if rng == "bytes */2000000":
            return httpx.Response(308, headers={"Range": "bytes=0-999999"})
        assert rng == "bytes 1000000-1999999/2000000"
        return httpx.Response(201, json={"id": "VID2"})

    with make_client(handler) as client:
        assert client.send("https://up.example/s1", path) == "VID2"
    assert calls[-1] == "bytes 1000000-1999999/2000000"


def test_upload_already_complete_on_status_check(tmp_path: Path) -> None:
    path = video(tmp_path, 1_000_000)
    n = {"put": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.headers.get("Content-Range", "").startswith("bytes */"):
            return httpx.Response(200, json={"id": "VID3"})
        n["put"] += 1
        raise httpx.ReadError("cut")

    with make_client(handler) as client:
        assert client.send("https://up.example/s1", path) == "VID3"
    assert n["put"] == 1


def test_upload_gives_up_after_retries(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadError("down")

    with make_client(handler) as client, pytest.raises(YouTubeError) as exc:
        client.send("https://up.example/s1", video(tmp_path, 1000))
    assert exc.value.kind == "net"


def test_title_and_description_clamps() -> None:
    assert yt.clamp_title("Привет") == "Привет #Shorts"
    long = yt.clamp_title("а" * 300)
    assert len(long) == 100 and long.endswith(" #Shorts") and "…" in long
    text = "я" * 4000  # 8000 байт
    assert len(yt.clamp_description(text).encode()) <= 5000


def test_parse_credentials() -> None:
    assert yt.parse_credentials(None) is None
    assert yt.parse_credentials("{bad") is None
    got = yt.parse_credentials(json.dumps({"client_id": "a", "client_secret": "b"}))
    assert got is not None and got.refresh_token is None


def test_login_flow_with_loopback() -> None:
    """Браузер подменён: перенаправление Google идёт на наш loopback, код меняется на токен."""

    def token(request: httpx.Request) -> httpx.Response:
        body = dict(x.split("=", 1) for x in request.content.decode().split("&"))
        assert body["grant_type"] == "authorization_code" and body["code"] == "CODE1"
        assert body["code_verifier"]
        return httpx.Response(200, json={"refresh_token": "1//new"})

    def open_url(url: str) -> None:
        import urllib.parse

        query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        redirect = query["redirect_uri"][0]
        target = f"{redirect}/?code=CODE1&state={query['state'][0]}"
        threading.Thread(target=lambda: urllib.request.urlopen(target, timeout=5).read()).start()

    got = yt.login(
        Credentials("cid", "sec"),
        open_url=open_url,
        transport=httpx.MockTransport(token),
        timeout=10,
    )
    assert got == "1//new"


def test_login_ignores_foreign_request_with_wrong_state() -> None:
    """Запрос с чужим state получает 400 и вход не срывает: настоящий код проходит."""

    def token(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"refresh_token": "1//ok"})

    def open_url(url: str) -> None:
        import urllib.error
        import urllib.parse

        query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        redirect = query["redirect_uri"][0]

        def go() -> None:
            with pytest.raises(urllib.error.HTTPError):
                urllib.request.urlopen(f"{redirect}/?code=C&state=evil", timeout=5)
            urllib.request.urlopen(f"{redirect}/?code=OK&state={query['state'][0]}", timeout=5)

        threading.Thread(target=go).start()

    got = yt.login(
        Credentials("cid", "sec"),
        open_url=open_url,
        transport=httpx.MockTransport(token),
        timeout=10,
    )
    assert got == "1//ok"


def test_partial_308_on_put_is_resumed(tmp_path: Path) -> None:
    path = video(tmp_path, 2_000_000)
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        rng = request.headers.get("Content-Range", "")
        seen.append(rng)
        if rng == "bytes 0-1999999/2000000":
            return httpx.Response(308, headers={"Range": "bytes=0-999999"})
        if rng == "bytes */2000000":
            return httpx.Response(308, headers={"Range": "bytes=0-999999"})
        return httpx.Response(200, json={"id": "V9"})

    with make_client(handler) as client:
        assert client.send("https://up.example/s", path) == "V9"
    assert seen[-1] == "bytes 1000000-1999999/2000000"
