"""SSRF-hardened fetch of a caller-supplied media URL (server-side, shared prod box).

The ``music_visualizer`` tools fetch a user-given audio (and optional cover) URL on the
server, so an unguarded fetch is a server-side request forgery hole: a URL could point
at localhost, cloud metadata (169.254.169.254), or a private/link-local address. The
guard is graze's (:func:`graze.guarded.guarded_open`, muvid#7): the host is resolved once,
every address checked, and the socket opened to exactly the address that was checked (no
DNS rebinding window); redirects are never followed by a library and every hop goes back
through the same check; the whole fetch, body included, is bounded by a wall-clock
deadline, a redirect cap and a total-bytes cap. The first hop is resolved exactly once, by
that same guard (muvid#436): no separate pre-check, so the answer that is checked is the
one that is dialed, and a refusal of the caller's own URL always reads
``_FIRST_HOP_REFUSAL``, whatever the DNS answered. What this module adds is muvid's own
vocabulary and knobs:

- the byte cap and the deadline are env-tunable (``MUVID_FETCH_*``), the deadline derived
  from the cap (:func:`deadline_for`);
- graze's refusals become :class:`FetchError` (a ``ValueError``), and a 401/403 becomes
  :class:`PermissionDeniedError`, so every caller's ``except FetchError`` is unchanged;
- the payload kind (``PK`` archive, media, sign-in page) is asserted before the first
  chunk reaches the disk.

Two consequences of fetching through graze's pinned transport are stricter than a plain
``urllib`` fetch, on purpose:

- **environment proxies are ignored** (``HTTP_PROXY`` / ``HTTPS_PROXY`` / ``ALL_PROXY``):
  the socket goes to the checked address, never to a proxy that would resolve the host
  again, so a host that reaches the internet only through a proxy cannot fetch media;
- **a link with userinfo** (``http://user@host/``, ``http://user:pw@host/``), a backslash,
  whitespace or a control character **is refused at the first hop**, before any lookup:
  parsers disagree on where such a URL's host is.

Because audio is legitimately tens of MB, the byte cap is larger than a document cap and
env-tunable. A per-*duration* cap (a long song is cheap to download but expensive to
render) is enforced separately, on the render path, via ``muvid.visualize.media_duration``.

Every single-file intake goes through :func:`fetch_media` (muvid#293); a folder of clips
through :func:`resolve_share_link` + :func:`extract_media_members`.

braidio keeps its own copy (``braidio.mcp._docs``); folding it onto graze is its own change.
"""

from __future__ import annotations

import inspect
import os
from pathlib import Path

from graze.guarded import (
    FetchFailed,
    FetchLimitExceeded,
    GuardedFetchError,
    HTTPStatusError,
    UnsafeTarget,
    check_target,
    guarded_open,
)

#: Total-bytes cap for a media fetch (env ``MUVID_FETCH_MAX_BYTES``; default 60 MB —
#: audio is legitimately large, matching braidio's audio-download cap intent).
MAX_BYTES = int(os.environ.get("MUVID_FETCH_MAX_BYTES", str(60 * 1024 * 1024)))
#: Redirect-hop cap (each hop is re-validated).
MAX_REDIRECTS = 5
#: Floor for the wall-clock deadline, in seconds (env ``MUVID_FETCH_TIMEOUT_S``).
#:
#: This is a FLOOR, not the deadline: see :func:`deadline_for`. A constant 60 s against a
#: 400 MB byte cap demanded a sustained 6.7 MB/s or the fetch died — a byte cap and a time
#: cap that contradict each other is a misconfiguration, not a policy (muvid#24 B1).
TOTAL_TIMEOUT_S = float(os.environ.get("MUVID_FETCH_TIMEOUT_S", "60"))
#: Slowest transfer rate a fetch is expected to sustain, in bytes/second
#: (env ``MUVID_FETCH_MIN_RATE_BPS``; default 1 MB/s). The deadline for a given byte cap is
#: derived from this, so raising the cap cannot silently make fetches unachievable.
MIN_RATE_BPS = float(os.environ.get("MUVID_FETCH_MIN_RATE_BPS", str(1024 * 1024)))


def deadline_for(max_bytes: int) -> float:
    """Seconds allowed for a transfer of up to ``max_bytes``.

    ``TOTAL_TIMEOUT_S`` as a floor, plus the time ``max_bytes`` needs at
    :data:`MIN_RATE_BPS`. Keeps the time budget and the size budget consistent by
    construction: a 400 MB clip gets ~460 s rather than the 60 s that used to kill it.
    """
    return TOTAL_TIMEOUT_S + max(0.0, max_bytes) / max(1.0, MIN_RATE_BPS)


#: Chunk size for the bounded read.
_CHUNK = 64 * 1024

#: Keyword arguments passed to graze's guard: its seams. Empty in production, which gets
#: graze's defaults (public addresses only, schemes http(s), ports 80/443, system DNS). A
#: test or a self-hosted deployment that must reach a LAN host puts its seams here. Every
#: key reaches both :func:`check_target` (when it takes it) and :func:`guarded_open`, so
#: the check and the fetch cannot disagree; a key outside :data:`GUARD_SEAM_KEYS` is a
#: ``TypeError`` at the next fetch, never silently dropped.
GUARD_SEAMS: dict = {}
#: Seams :func:`check_target` takes: its keywords, read from its signature, minus the URL
#: and the time budget (muvid's own: :func:`deadline_for`, :data:`CHECK_TIMEOUT_S`).
_CHECK_SEAMS = tuple(
    name
    for name, param in inspect.signature(check_target).parameters.items()
    if param.kind is inspect.Parameter.KEYWORD_ONLY and name != "timeout"
)
#: Seams only a fetch that connects takes (:func:`guarded_open`).
_CONNECT_SEAMS = ("connector", "ssl_context")
#: Every key :data:`GUARD_SEAMS` may hold.
GUARD_SEAM_KEYS = _CHECK_SEAMS + _CONNECT_SEAMS
#: Time budget, in seconds, of the stand-alone check (:func:`_validate_target`): one DNS
#: lookup, so a few seconds, rather than graze's whole-fetch default of 30 s that would sit
#: outside any deadline its caller states.
CHECK_TIMEOUT_S = 5.0


def _guard_seams() -> dict:
    """:data:`GUARD_SEAMS`, after refusing any key graze's guard does not take."""
    unknown = sorted(set(GUARD_SEAMS) - set(GUARD_SEAM_KEYS))
    if unknown:
        raise TypeError(
            f"GUARD_SEAMS has unknown key(s) {unknown}; it takes only "
            f"{list(GUARD_SEAM_KEYS)} (the time budget is muvid's: deadline_for)"
        )
    return dict(GUARD_SEAMS)


class FetchError(ValueError):
    """A media fetch was rejected (unsafe target) or failed (network/size/timeout)."""


class FolderLinkError(FetchError):
    """A FOLDER (or whole-folder archive) link where one file was asked for.

    Typed so each surface adds only its own next step — the footage tools point at
    ``add_footage_folder``, the visualizer and subgenre inputs say "share the single
    file" — while the resolve, the refusal and the fetch stay one code path (muvid#293).
    """


class PermissionDeniedError(FetchError):
    """The link is private or not shared — no amount of retrying or re-normalising helps.

    A *subclass* of :class:`FetchError` on purpose: every existing ``except FetchError``
    keeps catching it, so no caller has to change. Callers that want to tell "fix your
    sharing settings" apart from "the network hiccuped" now can.
    """


def _refusal(e: GuardedFetchError) -> FetchError:
    """graze's refusal as muvid's: same words (graze redacts URLs and addresses)."""
    return FetchError(str(e))


#: What a caller is told of a first-hop target the guard did not let through. One
#: message for "not allowed" and "does not resolve", so a remote caller cannot probe which
#: internal names exist (graze collapses redirect hops itself; the first hop is the
#: surface's to collapse, per its docstring).
_FIRST_HOP_REFUSAL = (
    "the link does not point to a public http(s) address (scheme, port or host)"
)

#: Sent with every fetch: ``http.client`` sends none, and some hosts answer a request
#: without one with a 403 that would read as a private link. It names muvid and where
#: it lives, as Wikimedia's user-agent policy asks: its media servers answered a bare
#: ``muvid-fetch`` with HTTP 429 from the third file on, and this with none (muvid#468).
USER_AGENT = "muvid (+https://github.com/reeleehq/muvid)"


def _validate_target(uri: str) -> None:
    """Raise :class:`FetchError` unless ``uri`` is a safe http(s) public target.

    graze's check without connecting (:func:`graze.guarded.check_target`), for a fetcher
    that cannot pin: yb's page-link download receives this as its ``validate_target``.
    muvid's own fetch does not call it (graze's guard checks the first hop as it
    connects, muvid#436). Every refusal carries the same words, a link with userinfo
    (``http://user@host/``) included, and the lookup is bounded by
    :data:`CHECK_TIMEOUT_S`.
    """
    seams = {k: v for k, v in _guard_seams().items() if k in _CHECK_SEAMS}
    try:
        check_target(uri, timeout=CHECK_TIMEOUT_S, **seams)
    except (UnsafeTarget, FetchFailed, FetchLimitExceeded) as e:
        raise FetchError(_FIRST_HOP_REFUSAL) from e
    except GuardedFetchError as e:
        raise _refusal(e) from e


def _any_address(address) -> bool:
    """The address policy of :func:`_check_url_form`, which looks up nothing."""
    return True


def _no_lookup(host: str, port: int) -> list:
    """The resolver of :func:`_check_url_form`: a documentation address (RFC 5737),
    never dialed, so the form check costs no DNS query."""
    return ["192.0.2.1"]


def _check_url_form(uri: str, seams: dict) -> None:
    """:func:`check_target`'s refusals of the URL's FORM (userinfo, backslash,
    whitespace, control characters, scheme, port, missing host), without a DNS lookup.

    The address is graze's guard's to check, once, as it connects: looking it up here
    too would be the double resolve muvid#436 removed.
    """
    policy = {k: seams[k] for k in ("allow_schemes", "allow_ports") if k in seams}
    check_target(
        uri,
        timeout=CHECK_TIMEOUT_S,
        resolver=_no_lookup,
        is_allowed_address=_any_address,
        **policy,
    )


def _open_following_redirects(uri: str, max_bytes: int):
    """Open ``uri`` through graze's guard; return the response (body not yet read).

    The URL's form is checked first, without a lookup (:func:`_check_url_form`: a link
    with userinfo is refused here). Then graze checks every hop as it connects, the first
    included: the host is resolved once, the socket is pinned to the checked address, and
    the deadline (:func:`deadline_for`) and ``max_bytes`` are graze's to enforce while the
    body is read. Environment proxies are not used. The first hop is fetched as
    ``untrusted``, so a name that does not resolve is refused exactly like a forbidden
    one, and any refusal of the caller's own URL reads ``_FIRST_HOP_REFUSAL``. The caller
    consumes the body with ``iter_chunks`` and closes it.
    """
    seams = _guard_seams()
    try:
        _check_url_form(uri, seams)
    except GuardedFetchError as e:
        raise FetchError(_FIRST_HOP_REFUSAL) from e
    try:
        resp = guarded_open(
            uri,
            headers={"User-Agent": USER_AGENT},
            timeout=deadline_for(max_bytes),
            max_bytes=max_bytes,
            max_redirects=MAX_REDIRECTS,
            untrusted=True,
            **seams,
        )
    except HTTPStatusError as e:
        if e.status in (401, 403):
            # Not transient, and not something a different URL form fixes.
            raise PermissionDeniedError(
                f"the link is private or not shared (HTTP {e.status}). Set it to "
                "anyone-with-the-link in the provider's UI, or use a "
                "direct-download URL. Retrying will not help."
            ) from e
        raise FetchError(f"fetch failed: HTTP {e.status}") from e
    except UnsafeTarget as e:
        # The caller's own URL: one message for forbidden, unresolvable and slow-to-resolve
        # (``untrusted`` makes all three an UnsafeTarget). Only UnsafeTarget: a FetchFailed
        # or FetchLimitExceeded naming ``uri`` is a connection or a budget failure after
        # the check passed, and graze's words say which.
        if e.url == uri:
            raise FetchError(_FIRST_HOP_REFUSAL) from e
        # A redirect hop: graze already gives it one message.
        raise _refusal(e) from e
    except GuardedFetchError as e:
        raise _refusal(e) from e
    if (
        resp.status >= 300
    ):  # a 3xx that is no redirect (304, 305...): not a body to keep
        resp.close()
        raise FetchError(f"fetch failed: HTTP {resp.status}")
    return resp


def _guarded_chunks(resp):
    """The body in chunks, a graze refusal mid-stream (time, size) raised as :class:`FetchError`."""
    try:
        yield from resp.iter_chunks(_CHUNK)
    except GuardedFetchError as e:
        raise _refusal(e) from e


def fetch_to_file_streaming(
    uri: str, dest: Path, *, max_bytes: int, expect_kind: str = ""
) -> Path:
    """Stream a (large) ``uri`` straight to ``dest``, chunk by chunk (SSRF/size/time-bound).

    For video footage: the body is written to disk as it arrives and the running total is
    checked against ``max_bytes`` — never buffered whole in RAM. It lands in a temp
    sibling and is renamed onto ``dest`` only when complete, so a failure leaves ``dest``
    exactly as it was. Returns ``dest``.

    ``expect_kind`` (``'video'`` / ``'audio'`` / …) asserts the payload's magic bytes before
    a single byte reaches the file. Without it, a share link that answers ``HTTP 200`` with
    a sign-in page writes ~900 KB of HTML to ``dest``, and the caller discovers it only when
    ffprobe fails with "Invalid data found when processing input" — technically loud,
    practically unhelpful. See :mod:`graze.content_kind`.
    """
    import tempfile

    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    # Into a temp sibling, then one rename: a failed fetch never truncates or removes a
    # file already at ``dest`` (a persistent input folder keeps its last good song), and
    # a reader never sees half a download (muvid#23 review).
    fd, part = tempfile.mkstemp(
        dir=str(dest.parent), prefix=f".{dest.name}.", suffix=".part"
    )
    total = 0
    try:
        with (
            os.fdopen(fd, "wb") as f,
            _open_following_redirects(uri, max_bytes) as resp,
        ):
            for chunk in _kind_guarded(_guarded_chunks(resp), expect_kind, uri):
                total += len(chunk)
                if total > max_bytes:
                    raise FetchError(f"resource exceeds the {max_bytes}-byte limit")
                f.write(chunk)
        os.replace(part, dest)
    except BaseException:
        Path(part).unlink(missing_ok=True)
        raise
    return dest


def resolve_media_link(url: str) -> str:
    """The direct-download URL for a pasted media link — a share link (Drive / Dropbox
    / OneDrive) normalised, a direct URL as it is; :class:`FolderLinkError` for a folder
    link, which holds many files. The one place a single-file intake resolves a link."""
    if not isinstance(url, str) or not url.strip():
        raise FetchError("the link must be an http(s) URL")
    direct, kind = resolve_share_link(url.strip())
    if kind in ("archive", "folder"):
        raise FolderLinkError("that is a FOLDER link, which holds many files")
    return direct


def fetch_media(
    url: str, dest: Path, *, kind: str = "", max_bytes: "int | None" = None
) -> Path:
    """Fetch ONE media file from a caller's link to ``dest`` — THE intake (muvid#293).

    :func:`resolve_media_link` (share links normalised, a folder refused with
    :class:`FolderLinkError`), then :func:`fetch_to_file_streaming` (SSRF-guarded,
    streamed to disk under ``max_bytes`` and :func:`deadline_for` it, the payload's
    ``kind`` — ``'audio'``, ``'video'``, ``'image'``, or ``'visual'`` (an image or a
    video, strictly recognised) — asserted before a byte is written; ``''`` asserts
    nothing). Every surface that takes a media URL goes through
    here and adds only its own words to a :class:`FetchError`. ``max_bytes`` defaults
    to :data:`MAX_BYTES`, read at call time. Returns ``dest``.
    """
    return fetch_to_file_streaming(
        resolve_media_link(url),
        dest,
        max_bytes=MAX_BYTES if max_bytes is None else max_bytes,
        expect_kind=kind,
    )


#: The ``x-muvid-kind`` meaning "an image or a video" (muvid#461); see
#: :data:`muvid.subgenres._schema.MEDIA_KINDS`.
VISUAL_KIND = "visual"
#: The families ``visual`` admits, as graze's sniffer names them.
VISUAL_FAMILIES = frozenset({"image", "video"})


def _visual_checked(chunks, uri: str):
    """Pass ``chunks`` through only when their first bytes are an image or a video.

    Strict, unlike graze's permissive check (an unrecognised payload passes there): a
    background reaches ffmpeg's demuxer, and the payloads graze does not recognise
    include text formats that name OTHER files for ffmpeg to open (an HLS playlist, a
    concat list). So "unknown" is refused here, by name.
    """
    from graze.content_kind import SNIFF_BYTES, sniff_content_family

    head, held = b"", []
    it = iter(chunks)
    for chunk in it:
        held.append(chunk)
        head += chunk
        if len(head) >= SNIFF_BYTES:
            break
    family = sniff_content_family(head[:SNIFF_BYTES])
    if family == "image" and head.lstrip()[:1] == b"<":
        family = "markup (SVG)"  # an image graze reads from its text: it can name files
    if family not in VISUAL_FAMILIES:
        what = (
            "a format muvid does not recognise" if family is None else f"{family} bytes"
        )
        raise FetchError(
            f"expected an image or a video from {uri}, got {what}. A background must be "
            "a picture (PNG, JPEG, GIF, WebP, TIFF) or a video (MP4, MOV, WebM, MKV, AVI)."
        )
    yield from held
    yield from it


def _kind_guarded(chunks, expect_kind: str, uri: str):
    """Assert the payload kind before any chunk escapes, when a kind was declared.

    The other half of the permission story lives here, and it is graze's: when media
    was asked for and markup arrived, ``ContentKindMismatch`` already says "the usual
    cause is a share link that is not public: set it to anyone-with-the-link". That
    message is passed through verbatim rather than reworded — it is the better
    diagnosis, and a private share link answers ``HTTP 200``, so there is no status
    code for :func:`_open_following_redirects` to classify.
    """
    if not expect_kind:
        yield from chunks
        return
    if expect_kind == VISUAL_KIND:
        yield from _visual_checked(chunks, uri)
        return
    from graze.content_kind import ContentKindMismatch, kind_checked

    try:
        yield from kind_checked(chunks, expect_kind=expect_kind, url=uri)
    except ContentKindMismatch as e:
        raise FetchError(str(e)) from e


def extract_media_members(
    archive: Path,
    dest_dir: Path,
    *,
    extensions: "tuple[str, ...]",
    max_members: int,
    max_member_bytes: int,
) -> "tuple[list[Path], list[dict]]":
    """Extract media members of ``archive`` into ``dest_dir``: ``(paths, skipped)``.

    A folder share link resolves to ONE zip of N files, so this is what turns a shoot into
    clips. Returns the extracted paths in archive order, plus a ``skipped`` list of
    ``{name, reason}`` — a member dropped for any reason is NAMED rather than silently
    omitted, because a coverage decision made on quietly-truncated input is worse than one
    made on a short list.

    Members are filtered by extension, capped in count and in per-member size, and their
    names are flattened to a basename — which also closes zip-slip (a member named
    ``../../etc/x`` can never escape ``dest_dir``).
    """
    import zipfile

    dest_dir.mkdir(parents=True, exist_ok=True)
    out: list[Path] = []
    skipped: list[dict] = []
    try:
        zf = zipfile.ZipFile(archive)
    except zipfile.BadZipFile as e:
        raise FetchError(f"the downloaded archive is not a readable ZIP: {e}") from e
    with zf:
        for info in zf.infolist():
            name = info.filename
            base = Path(name).name  # flattens any path -> zip-slip cannot escape
            if info.is_dir() or not base or base.startswith("."):
                continue
            if Path(base).suffix.lower().lstrip(".") not in extensions:
                skipped.append({"name": name, "reason": "not a recognised media file"})
                continue
            if info.file_size > max_member_bytes:
                skipped.append(
                    {
                        "name": name,
                        "reason": f"{info.file_size} bytes exceeds the "
                        f"{max_member_bytes}-byte per-clip limit",
                    }
                )
                continue
            if len(out) >= max_members:
                skipped.append(
                    {"name": name, "reason": f"over the {max_members}-clip limit"}
                )
                continue
            target = dest_dir / base
            with zf.open(info) as src, open(target, "wb") as dst:
                while chunk := src.read(_CHUNK):
                    dst.write(chunk)
            out.append(target)
    return out, skipped


def resolve_share_link(uri: str) -> "tuple[str, str]":
    """Normalise a pasted share link: ``(direct_url, kind)``.

    ``kind`` is :class:`graze.share_links.ShareLinkKind`'s value — ``'file'``, ``'archive'``
    (a folder link, which downloads as ONE zip of many members), ``'folder'`` (needs a
    provider API) or ``'unknown'``. A URL that is nobody's share link passes through
    unchanged as ``'unknown'``.

    muvid does not own any provider regexes; :mod:`graze.share_links` does, and it is pure
    (no socket), so this stays deterministic and offline-testable.
    """
    from graze.share_links import ShareLinkResolutionError, resolve_share_url

    try:
        resolved = resolve_share_url(uri)
    except ShareLinkResolutionError as e:
        raise FetchError(str(e)) from e
    if not resolved.resolved or not resolved.direct_url:
        raise FetchError(
            f"{resolved.provider} link cannot be turned into a direct download: "
            f"{resolved.reason or 'no direct URL exists for this link form'}"
        )
    return resolved.direct_url, str(resolved.kind)
