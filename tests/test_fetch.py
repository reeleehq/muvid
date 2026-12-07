"""Tests for muvid.mcp._fetch — the SSRF-guarded fetch EXECUTION path.

The load-bearing guarantee (module docstring): the guard is graze's, redirects are never
followed by a library and every hop's target is re-checked, so a public URL can't 302 into
an internal one; plus a hard byte cap and a wall-clock deadline. These drive the streaming
fetch end-to-end (:func:`_get`) through graze's own seams (muvid#7): a fake ``resolver``
names hosts and a ``connector`` dials a local loopback HTTP server instead of the pinned
address while recording what the guard asked for. No real network, no real DNS. The thing
under test is the address the guard dials: it must only ever dial one it has checked.
"""

from __future__ import annotations

import http.server
import ipaddress
import socket
import threading
import time
from urllib.parse import parse_qs, urlsplit

import pytest

pytest.importorskip("nw")  # keep in step with the [mcp]-extra gating

from muvid.mcp import _fetch  # noqa: E402

PUBLIC_IP = "93.184.216.34"
HOSTS = {"public.test": PUBLIC_IP, "public2.test": "93.184.216.35"}


class _Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, status, body=b"", headers=()):
        self.send_response(status)
        for name, value in headers:
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        parts = urlsplit(self.path)
        query = parse_qs(parts.query)
        if parts.path == "/redirect":
            self._send(302, headers=[("Location", query["to"][0])])
        elif parts.path == "/loop":
            self._send(302, headers=[("Location", "/loop")])
        elif parts.path == "/noloc":
            self._send(302)
        elif parts.path == "/status":
            self._send(int(query["code"][0]), b"no")
        elif parts.path == "/big":
            self._send(200, b"x" * 5000)
        elif parts.path == "/ua":
            self._send(200, self.headers.get("User-Agent", "").encode())
        elif parts.path == "/zip":
            self._send(200, b"PK\x03\x04" + b"0" * 64)
        elif parts.path == "/slow":  # one byte a tick, well inside any per-read timeout
            self.send_response(200)
            self.send_header("Connection", "close")
            self.end_headers()
            try:
                for _ in range(200):
                    self.wfile.write(b"x")
                    self.wfile.flush()
                    time.sleep(0.05)
            except OSError:
                pass
        else:
            self._send(200, b"hello-bytes")


@pytest.fixture(scope="module")
def server():
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield httpd
    httpd.shutdown()


@pytest.fixture
def guard(monkeypatch, server):
    """Graze's seams for ``_fetch``: fake DNS, and a connector that records what it was asked to dial."""
    dialed: list[str] = []

    def resolver(host, port):
        try:
            return [str(ipaddress.ip_address(host))]  # a literal IP names itself
        except ValueError:
            if host not in HOSTS:
                raise socket.gaierror(socket.EAI_NONAME, "no such host")
            return [HOSTS[host]]

    def connector(address, timeout):
        dialed.append(address[0])
        return socket.create_connection(
            ("127.0.0.1", server.server_address[1]), timeout=timeout
        )

    monkeypatch.setattr(
        _fetch, "GUARD_SEAMS", {"resolver": resolver, "connector": connector}
    )
    return dialed


def _get(url: str, tmp_path) -> bytes:
    """The body as the one fetch path writes it (``fetch_to_file_streaming``, under the
    module's cap). These tests drove ``fetch_bytes`` until it was removed as dead code
    (muvid#293); the guarantees they pin are the streaming path's."""
    out = _fetch.fetch_to_file_streaming(
        url, tmp_path / "out", max_bytes=_fetch.MAX_BYTES
    )
    return out.read_bytes()


def test_redirect_into_a_private_target_is_rejected(guard, tmp_path):
    # A public URL that 302s to link-local metadata must be rejected: the single most
    # important SSRF-bypass vector. The private address is never dialed.
    with pytest.raises(_fetch.FetchError):
        _get("http://public.test/redirect?to=http://169.254.169.254/latest", tmp_path)
    assert guard == [PUBLIC_IP]


def test_redirect_to_loopback_is_rejected(guard, tmp_path):
    with pytest.raises(_fetch.FetchError):
        _get("http://public.test/redirect?to=http://127.0.0.1/x", tmp_path)
    assert guard == [PUBLIC_IP]


def test_a_private_address_is_refused_before_any_connection(guard, tmp_path):
    for url in ("http://10.0.0.5/a", "http://127.0.0.1/a", "http://169.254.169.254/"):
        with pytest.raises(_fetch.FetchError):
            _get(url, tmp_path)
    assert guard == []  # nothing was dialed


def test_a_host_resolving_to_a_private_address_is_refused(monkeypatch, guard, tmp_path):
    HOSTS["rebind.test"] = "10.1.2.3"
    try:
        with pytest.raises(_fetch.FetchError):
            _get("http://rebind.test/a", tmp_path)
    finally:
        del HOSTS["rebind.test"]
    assert guard == []


def test_validate_target_is_grazes_check_without_connecting(guard):
    _fetch._validate_target("http://public.test/a")  # public: fine
    for bad in ("http://10.0.0.5/a", "file:///etc/passwd", "http://public.test:6379/"):
        with pytest.raises(_fetch.FetchError):
            _fetch._validate_target(bad)
    assert guard == []  # it never connects


def test_unresolvable_and_private_first_hops_read_the_same(guard, tmp_path):
    # A caller must not be able to probe which internal names exist.
    messages = set()
    for url in ("http://10.0.0.5/a", "http://nowhere.test/a"):
        with pytest.raises(_fetch.FetchError) as e:
            _fetch.fetch_to_file_streaming(url, tmp_path / "x", max_bytes=1024)
        messages.add(str(e.value))
    assert messages == {_fetch._FIRST_HOP_REFUSAL}
    assert guard == []


def test_every_hop_is_resolved_once_and_the_dialed_address_is_the_checked_one(
    monkeypatch, guard, tmp_path
):
    # A resolver that answers public to the check and private afterwards must not be
    # able to steer the connection: the socket goes to the address that was checked.
    seen = []

    def flipping(host, port):
        seen.append(host)
        return [PUBLIC_IP] if len(seen) <= 2 else ["10.0.0.9"]  # check + pin, then "rebind"

    monkeypatch.setitem(_fetch.GUARD_SEAMS, "resolver", flipping)
    assert _get("http://public.test/ok", tmp_path) == b"hello-bytes"
    assert guard == [PUBLIC_IP]  # never the post-check private answer


def test_a_user_agent_is_sent(guard, tmp_path):
    # http.client sends none, and some hosts answer that with a 403 that reads as "private".
    assert _get("http://public.test/ua", tmp_path) == _fetch.USER_AGENT.encode()


def test_a_3xx_that_is_no_redirect_is_not_kept_as_a_body(guard, tmp_path):
    dest = tmp_path / "x"
    with pytest.raises(_fetch.FetchError, match="HTTP 304"):
        _fetch.fetch_to_file_streaming(
            "http://public.test/status?code=304", dest, max_bytes=1024
        )
    assert not dest.exists()


def test_too_many_redirects_is_rejected(guard, tmp_path):
    with pytest.raises(_fetch.FetchError, match="redirected more than"):
        _get("http://public.test/loop", tmp_path)
    assert len(guard) == _fetch.MAX_REDIRECTS + 1


def test_redirect_without_location_is_rejected(guard, tmp_path):
    with pytest.raises(_fetch.FetchError, match="Location"):
        _get("http://public.test/noloc", tmp_path)


def test_byte_cap_is_enforced(monkeypatch, guard, tmp_path):
    monkeypatch.setattr(_fetch, "MAX_BYTES", 1024)
    with pytest.raises(_fetch.FetchError, match="limit"):
        _get("http://public.test/big", tmp_path)


def test_happy_path_returns_bounded_bytes(guard, tmp_path):
    assert _get("http://public.test/ok", tmp_path) == b"hello-bytes"


def test_a_public_redirect_hop_is_followed_then_bodied(guard, tmp_path):
    # A public->public redirect is allowed (each hop re-checked) and the final body wins.
    url = "http://public.test/redirect?to=http://public2.test/final"
    assert _get(url, tmp_path) == b"hello-bytes"
    assert guard == [PUBLIC_IP, "93.184.216.35"]  # both hops were dialed, each checked


def test_the_deadline_is_enforced_while_the_body_trickles(monkeypatch, guard, tmp_path):
    # Each byte arrives well inside any per-read timeout; only a wall-clock budget stops it.
    monkeypatch.setattr(_fetch, "TOTAL_TIMEOUT_S", 0.5)
    monkeypatch.setattr(_fetch, "MIN_RATE_BPS", 1e12)  # no extra time for the byte cap
    dest = tmp_path / "slow.mp4"
    started = time.monotonic()
    with pytest.raises(_fetch.FetchError, match="time budget"):
        _fetch.fetch_to_file_streaming("http://public.test/slow", dest, max_bytes=10**6)
    assert time.monotonic() - started < 5
    assert not dest.exists()


# -- streaming (video) fetch: chunk-to-disk, byte-capped, cleaned on failure --


def test_streaming_fetch_writes_to_disk_under_the_cap(guard, tmp_path):
    dest = tmp_path / "clip.mp4"
    out = _fetch.fetch_to_file_streaming("http://public.test/ok", dest, max_bytes=1024)
    assert out == dest and dest.read_bytes() == b"hello-bytes"


def test_streaming_fetch_enforces_the_cap_and_cleans_up(guard, tmp_path):
    dest = tmp_path / "big.mp4"
    with pytest.raises(_fetch.FetchError, match="limit"):
        _fetch.fetch_to_file_streaming("http://public.test/big", dest, max_bytes=1024)
    assert not dest.exists()  # partial file removed on failure


def test_streaming_fetch_revalidates_a_redirect_to_internal(guard, tmp_path):
    dest = tmp_path / "ssrf.mp4"
    with pytest.raises(_fetch.FetchError):
        _fetch.fetch_to_file_streaming(
            "http://public.test/redirect?to=http://169.254.169.254/x", dest, max_bytes=1024
        )
    assert not dest.exists()


def test_the_archive_check_fires_before_the_first_chunk_escapes(guard, tmp_path):
    # A folder archive (PK\x03\x04) where one video was asked for is refused before a
    # byte reaches the file.
    dest = tmp_path / "clip.mp4"
    with pytest.raises(_fetch.FetchError):
        _fetch.fetch_to_file_streaming(
            "http://public.test/zip", dest, max_bytes=1024, expect_kind="video"
        )
    assert not dest.exists()
    assert not list(tmp_path.glob(".clip.mp4.*"))  # not even the temp sibling


# -- honest permission errors (muvid#23, acceptance criterion 2) ---------------


@pytest.mark.parametrize("code", [401, 403])
def test_an_auth_status_names_the_permission_problem(guard, tmp_path, code):
    # A 401/403 is not transient and no URL reformatting fixes it, so it must not
    # collapse into the generic "fetch failed: HTTP {code}" that reads as retryable.
    dest = tmp_path / "clip.mp4"
    with pytest.raises(_fetch.PermissionDeniedError) as excinfo:
        _fetch.fetch_to_file_streaming(
            f"http://public.test/status?code={code}", dest, max_bytes=1024
        )
    message = str(excinfo.value)
    assert "private or not shared" in message
    # Same wording graze uses for the HTML-interstitial half, so the two paths
    # tell the caller to do the same thing.
    assert "anyone-with-the-link" in message  # the fix, not just the diagnosis
    assert not dest.exists()


def test_another_status_is_a_plain_fetch_error(guard, tmp_path):
    with pytest.raises(_fetch.FetchError, match="HTTP 404") as excinfo:
        _fetch.fetch_to_file_streaming(
            "http://public.test/status?code=404", tmp_path / "x", max_bytes=1024
        )
    assert not isinstance(excinfo.value, _fetch.PermissionDeniedError)


def test_permission_errors_are_still_caught_as_fetch_errors():
    # A subclass, deliberately: every existing `except FetchError` in the tool layer
    # keeps working, so callers gain the distinction without needing to change.
    assert issubclass(_fetch.PermissionDeniedError, _fetch.FetchError)


# -- the one intake (muvid#293) ----------------------------------------------------


def test_a_folder_link_is_a_typed_refusal_before_any_fetch(monkeypatch):
    def no_fetch(*a, **k):
        raise AssertionError("a folder link must not be fetched")

    monkeypatch.setattr(_fetch, "fetch_to_file_streaming", no_fetch)
    monkeypatch.setattr(
        _fetch, "resolve_share_link", lambda url: ("https://x/folder.zip", "archive")
    )
    with pytest.raises(_fetch.FolderLinkError):
        _fetch.fetch_media("https://drive.example/folders/abc", "/tmp/never")
    assert issubclass(_fetch.FolderLinkError, _fetch.FetchError)  # old excepts still catch


def test_fetch_media_resolves_then_streams_with_the_declared_kind(monkeypatch, tmp_path):
    seen = {}
    monkeypatch.setattr(
        _fetch, "resolve_share_link", lambda url: ("https://direct/x.mp3", "file")
    )

    def stream(uri, dest, *, max_bytes, expect_kind=""):
        seen.update(uri=uri, max_bytes=max_bytes, kind=expect_kind)
        return dest

    monkeypatch.setattr(_fetch, "fetch_to_file_streaming", stream)
    out = _fetch.fetch_media("  https://share/x  ", tmp_path / "a", kind="audio")
    assert out == tmp_path / "a"
    assert seen == {"uri": "https://direct/x.mp3", "max_bytes": _fetch.MAX_BYTES, "kind": "audio"}


@pytest.mark.parametrize("bad", ["", "   ", None, 3])
def test_a_missing_link_is_refused_in_words(bad):
    with pytest.raises(_fetch.FetchError, match="http"):
        _fetch.resolve_media_link(bad)


def test_fetch_media_refuses_a_private_address_end_to_end(tmp_path):
    """No stand-ins: the one intake keeps the SSRF guard (the #293 review)."""
    for url in ("http://127.0.0.1/a.mp3", "http://169.254.169.254/latest", "file:///etc/passwd"):
        with pytest.raises(_fetch.FetchError):
            _fetch.fetch_media(url, tmp_path / "x", kind="audio")
    assert not (tmp_path / "x").exists()
