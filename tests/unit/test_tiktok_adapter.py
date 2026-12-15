"""Адаптер TikTok: вход, обновление доступа, загрузка кусками, ошибки (#164)."""

from __future__ import annotations

import hashlib
from pathlib import Path

import httpx
import pytest

from reelsclipper.adapters import tiktok as tt
from reelsclipper.adapters.tiktok import Credentials, TikTokClient, TikTokError

CREDS = Credentials("awkey123", "secretsecret99", "rft.old")


def make_client(handler, saved=None):  # type: ignore[no-untyped-def]
    def wrapped(request: httpx.Request) -> httpx.Response:
        if str(request.url) == tt.TOKEN_URL:
            return httpx.Response(
                200,
                json={
                    "access_token": "act.access",
                    "expires_in": 7200,
                    "refresh_token": "rft.new",
                },
            )
        return handler(request)

    return TikTokClient(
        CREDS,
        transport=httpx.MockTransport(wrapped),
        sleep=lambda s: None,
        on_refresh=(saved.append if saved is not None else None),
    )


def test_pkce_is_hex_sha256_and_auth_url() -> None:
    verifier, challenge = tt.new_pkce()
    assert challenge == hashlib.sha256(verifier.encode()).hexdigest()
    url = tt.auth_url("awkey123", tt.redirect_uri(), challenge, "st", "direct")
    assert "code_challenge_method=S256" in url and "video.publish" in url
    assert "client_secret" not in url and "127.0.0.1%3A8421%2Fcallback%2F" in url
    assert "video.upload" in tt.auth_url("k", "u", "c", "s", "draft")


def test_client_needs_refresh_token() -> None:
    with pytest.raises(TikTokError) as exc:
        TikTokClient(Credentials("a", "b"))
    assert exc.value.kind == "auth"


def test_refresh_token_rotation_is_reported() -> None:
    saved: list[str] = []
    with make_client(lambda r: httpx.Response(200, json={}), saved) as client:
        assert client.access_token() == "act.access"
        client.access_token()  # второй раз из кеша, токен не меняется
    assert saved == ["rft.new"]


def test_chunk_plan() -> None:
    assert tt.chunk_plan(1_000_000) == (1_000_000, 1)
    assert tt.chunk_plan(7 * 1024 * 1024) == (7 * 1024 * 1024, 1)
    assert tt.chunk_plan(25 * 1024 * 1024) == (tt.CHUNK, 2)  # остаток в последнем куске


def test_caption_clamped_in_utf16_units() -> None:
    assert tt.clamp_caption("  привет  ") == "привет"
    long = "a" * 2300
    assert len(tt.clamp_caption(long)) == 2200
    emoji = "\U0001f600" * 1500  # по 2 единицы UTF-16
    out = tt.clamp_caption(emoji)
    assert len(out.encode("utf-16-le")) // 2 <= 2200 and len(out) == 1100


def test_init_draft_has_no_post_info_and_direct_has() -> None:
    bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        import json

        bodies.append({"url": str(request.url), **json.loads(request.content)})
        return httpx.Response(
            200,
            json={
                "data": {"publish_id": "v_pub~1", "upload_url": "https://up/1"},
                "error": {"code": "ok"},
            },
        )

    path = Path(__file__)
    with make_client(handler) as client:
        assert client.init(path, mode="draft") == ("v_pub~1", "https://up/1")
        creator = tt.Creator("u", "n", ("SELF_ONLY",), 600, True, False, False)
        client.init(path, mode="direct", caption="Привет", privacy="SELF_ONLY", creator=creator)
    assert bodies[0]["url"] == tt.INBOX_URL and "post_info" not in bodies[0]
    assert bodies[0]["source_info"]["source"] == "FILE_UPLOAD"
    info = bodies[1]["post_info"]
    assert bodies[1]["url"] == tt.DIRECT_URL
    assert info["privacy_level"] == "SELF_ONLY" and info["title"] == "Привет"
    assert info["disable_comment"] is True and info["brand_content_toggle"] is False


def test_unaudited_error_is_explained() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            403, json={"error": {"code": "unaudited_client_can_only_post_to_private_accounts"}}
        )

    with make_client(handler) as client, pytest.raises(TikTokError, match="аудит") as exc:
        client.init(Path(__file__), mode="direct", privacy="SELF_ONLY")
    assert exc.value.kind == "audit"


def test_invalid_token_means_login_again() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": {"code": "access_token_invalid"}})

    with make_client(handler) as client, pytest.raises(TikTokError) as exc:
        client.creator()
    assert exc.value.kind == "auth" and "tt login" in str(exc.value)


def test_limit_errors() -> None:
    for code, text in (
        ("spam_risk_too_many_pending_share", "черновиков"),
        ("spam_risk_too_many_posts", "Лимит"),
    ):
        resp = httpx.Response(403, json={"error": {"code": code}})
        with pytest.raises(TikTokError, match=text) as exc:
            tt.raise_for(resp, "x")
        assert exc.value.kind == "limit"


def test_send_in_chunks_with_content_range(tmp_path: Path) -> None:
    size = 25 * 1024 * 1024
    f = tmp_path / "r.mp4"
    f.write_bytes(b"x" * size)
    seen: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.headers["Content-Range"], request.headers["Content-Length"]))
        last = request.headers["Content-Range"].endswith(f"{size - 1}/{size}")
        return httpx.Response(201 if last else 206)

    with make_client(handler) as client:
        client.send("https://up/1", f)
    assert seen == [
        (f"bytes 0-{tt.CHUNK - 1}/{size}", str(tt.CHUNK)),
        (f"bytes {tt.CHUNK}-{size - 1}/{size}", str(size - tt.CHUNK)),
    ]


def test_send_retries_server_error_then_fails(tmp_path: Path) -> None:
    f = tmp_path / "r.mp4"
    f.write_bytes(b"x" * 1000)
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(503) if len(calls) < 3 else httpx.Response(201)

    with make_client(handler) as client:
        client.send("https://up/1", f)
    assert len(calls) == 3
    with make_client(lambda r: httpx.Response(503)) as client, pytest.raises(TikTokError) as exc:
        client.send("https://up/1", f)
    assert exc.value.kind == "net"


def test_wait_done_states() -> None:
    answers = iter(["PROCESSING_UPLOAD", "SEND_TO_USER_INBOX"])

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"data": {"status": next(answers)}, "error": {"code": "ok"}}
        )

    with make_client(handler) as client:
        assert client.wait_done("p") == "SEND_TO_USER_INBOX"

    def failed(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"data": {"status": "FAILED", "fail_reason": "file_format_check_failed"}},
        )

    with make_client(failed) as client, pytest.raises(TikTokError, match="формат файла"):
        client.wait_done("p")

    with make_client(
        lambda r: httpx.Response(200, json={"data": {"status": "PROCESSING_UPLOAD"}})
    ) as c:
        assert c.wait_done("p", wait_s=10) == "PROCESSING_UPLOAD"  # время вышло, файл принят


def test_login_flow_exchanges_code() -> None:
    import threading

    def transport(request: httpx.Request) -> httpx.Response:
        assert b"code_verifier" in request.content and b"client_secret" in request.content
        return httpx.Response(
            200,
            json={
                "access_token": "act.x",
                "refresh_token": "rft.y",
                "open_id": "OPEN1",
                "scope": "user.info.basic,video.upload",
            },
        )

    def opener(url: str) -> None:
        import urllib.parse

        q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        target = f"{q['redirect_uri'][0]}?code=abc&state={q['state'][0]}"
        threading.Thread(target=lambda: urllib.request.urlopen(target).read()).start()

    done = tt.login(
        CREDS,
        open_url=opener,
        transport=httpx.MockTransport(transport),
        timeout=10,
        port=18421,
    )
    assert done == tt.Login("rft.y", "OPEN1", "user.info.basic,video.upload")


def test_parse_credentials() -> None:
    assert tt.parse_credentials(None) is None
    assert tt.parse_credentials("{плохо") is None
    got = tt.parse_credentials('{"client_key": "k1", "client_secret": "s1"}')
    assert got is not None and got.client_key == "k1" and got.refresh_token is None
