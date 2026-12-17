"""The built-in ``source`` providers (muvid#468): ``illustration``'s sources, and a folder.

muvid adds no scraper. Searching stock and open-media archives is ``illustration``'s
job (reeleehq/illustration): one ``search()`` over Wikimedia Commons, the Internet
Archive, Pexels, Pixabay, Openverse and more, every hit carrying its licence,
attribution and whether its bytes may be downloaded. A provider here only names
which of its sources serve each medium and turns a hit into a :class:`Candidate`.

* ``wikimedia`` (video and images) and ``internet_archive`` (films) need no account;
  they are :data:`~muvid.backgrounds.source.DEFAULT_PROVIDERS`.
* ``pexels`` and ``pixabay`` are usable only when ``illustration`` has their key
  (its credentials: ``PEXELS_API_KEY``, ``PIXABAY_API_KEY`` or its config store);
  without one they are skipped, and the resolver says so.
* ``openverse`` serves images, keyless.
* ``folder`` is a local folder (``ref``, relative to the Look's folder) whose files
  all carry the ``licence`` the Look states: footage the caller owns.

Licences: by default only hits ``illustration`` classes as commercially safe are kept
(``license_allow=True``: CC0, public domain, CC BY, CC BY-SA, the Pexels licence), a
hit with no recorded licence or one marked not cacheable is dropped, and an entry's
``params`` go to the source untouched (``{"license_allow": [...]}`` widens or narrows
the gate).
"""

from __future__ import annotations

import re
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Mapping, Sequence

from muvid.backgrounds.source import Candidate, SourceError, register_provider

__all__ = ["IllustrationProvider", "FolderProvider", "ILLUSTRATION_SOURCES"]

#: Our provider name -> ``{medium: illustration source}``.
ILLUSTRATION_SOURCES: dict[str, dict[str, str]] = {
    "wikimedia": {"video": "wikimedia_video", "image": "wikimedia"},
    "internet_archive": {"video": "internet_archive_video"},
    "pexels": {"video": "pexels_video", "image": "pexels"},
    "pixabay": {"video": "pixabay_video", "image": "pixabay"},
    "openverse": {"image": "openverse"},
}
#: The providers that need an account (an API key ``illustration`` can find).
KEYED = ("pexels", "pixabay")
#: The rendition a video is fetched at: the smallest at least this tall, else the
#: tallest below it (a background is darkened under a scrim; 4K buys nothing).
TARGET_HEIGHT = 720
_VIDEO_MIMES = ("video/mp4", "video/webm")


def _illustration():
    try:
        import illustration
    except ImportError as e:
        raise ImportError(
            "a 'source' background searches with illustration: "
            "pip install 'muvid[backgrounds]'"
        ) from e
    return illustration


@contextmanager
def _source_trouble(name: str):
    """illustration's ``ProviderError`` (a source that failed, refused or rate-limited
    us) as a :class:`SourceError`, which the resolver notes and goes past. Its other
    errors are bugs or misconfiguration, and raise."""
    from illustration.errors import ProviderError

    try:
        yield
    except ProviderError as e:
        raise SourceError(f"{name}: {e}") from e


def _rendition_url(hit: Any) -> str:
    """The URL of the rendition nearest :data:`TARGET_HEIGHT` from above, among
    those not known to exceed the fetch cap."""
    from muvid.backgrounds.source import MAX_FETCH_BYTES

    playable = [
        r
        for r in getattr(hit, "renditions", None) or []
        if r.height
        and (r.mime_type or "").split(";")[0] in _VIDEO_MIMES
        and not (r.size_bytes and r.size_bytes > MAX_FETCH_BYTES)
    ]
    if not playable:
        return hit.url
    above = sorted(
        (r for r in playable if r.height >= TARGET_HEIGHT), key=lambda r: r.height
    )
    below = sorted(
        (r for r in playable if r.height < TARGET_HEIGHT), key=lambda r: -r.height
    )
    return (above or below)[0].url


def _credit(hit: Any) -> dict[str, str] | None:
    """A Look clip credit from an illustration hit, or ``None`` without a licence."""
    from illustration.licensing import display_license

    licence = display_license(hit.license) or hit.license
    if not licence:
        return None
    credit = {"licence": licence}
    for key, value in (
        ("title", hit.title),
        ("author", hit.author),
        ("source_url", hit.source_page_url or hit.url),
    ):
        if value:
            credit[key] = str(value)
    return credit


@dataclass(frozen=True)
class IllustrationProvider:
    """One of ``illustration``'s sources per medium, as a ``source`` provider."""

    name: str
    sources: Mapping[str, str]
    params: Mapping[str, Any] = field(default_factory=dict)

    def search(
        self, query: str, *, media: str, n: int, min_duration_s: float | None = None
    ) -> Sequence[Candidate]:
        source = self.sources.get(media)
        if source is None:
            return []
        kwargs: dict[str, Any] = {"license_allow": True, **self.params}
        # not illustration's min_duration: it drops every hit with no recorded
        # length, which is every Internet Archive film; the probe measures those
        with _source_trouble(self.name):
            hits = _illustration().search(
                query, n=n, source=source, media=media, **kwargs
            )
        out = []
        for hit in hits:
            credit = _credit(hit)
            if credit is None or hit.cacheable is False:
                continue
            length = getattr(hit, "duration_s", None)
            if min_duration_s and length is not None and length < min_duration_s:
                continue
            out.append(
                Candidate(
                    provider=self.name,
                    id=str(hit.id),
                    media=media,
                    url=_rendition_url(hit) if media == "video" else hit.url,
                    duration_s=getattr(hit, "duration_s", None),
                    credit=credit,
                    query=query,
                    raw=hit,
                )
            )
        return out

    def prepare(self, candidate: Candidate) -> Candidate:
        """Complete a hit through ``illustration.resolve`` (an archive film's MP4,
        its licence re-read from the item). Raises ``ValueError`` when it then has
        no licence or no playable file."""
        if candidate.raw is None:
            return candidate
        with _source_trouble(self.name):
            hit = _illustration().resolve(candidate.raw)
        credit = _credit(hit)
        if credit is None or hit.cacheable is False:
            raise ValueError("no licence on the item itself")
        url = _rendition_url(hit) if candidate.media == "video" else hit.url
        if candidate.media == "video" and not (
            getattr(hit, "renditions", None) or getattr(hit, "duration_s", None)
        ):
            raise ValueError("no playable video file in the item")
        return replace(
            candidate,
            url=url,
            credit=credit,
            duration_s=getattr(hit, "duration_s", None),
            raw=hit,
        )


def _key_missing(name: str):
    def unavailable() -> str | None:
        try:
            from illustration.credentials import check_requirements
            from illustration.errors import MissingCredentialError
        except ImportError:
            return "illustration is not installed (pip install 'muvid[backgrounds]')"
        try:
            check_requirements(name)
        except MissingCredentialError as e:
            return str(e)
        return None

    return unavailable


def _no_illustration() -> str | None:
    try:
        import illustration  # noqa: F401
    except ImportError:
        return "illustration is not installed (pip install 'muvid[backgrounds]')"
    return None


for _name, _sources in ILLUSTRATION_SOURCES.items():
    register_provider(
        _name,
        lambda entry, base, _n=_name, _s=_sources: IllustrationProvider(
            _n, _s, dict(entry.get("params") or {})
        ),
        unavailable=_key_missing(_name) if _name in KEYED else _no_illustration,
        media=tuple(_sources),
    )


# --------------------------------------------------------------------------
# a local folder
# --------------------------------------------------------------------------

_TOKEN = re.compile(r"[^\W\d_]+", re.UNICODE)


def _tokens(text: str) -> set[str]:
    return {t.lower() for t in _TOKEN.findall(text) if len(t) > 2}


@dataclass(frozen=True)
class FolderProvider:
    """The media files of one folder, ranked by how many query words their names hold.

    Every file is offered for every query (a folder is a pool the caller chose);
    a name that shares words with the query comes first.
    """

    folder: Path
    licence: str
    name: str = "folder"

    def _files(self, media: str) -> list[Path]:
        from muvid.footage.media_types import STILL_SUFFIXES, VIDEO_SUFFIXES

        suffixes = VIDEO_SUFFIXES if media == "video" else STILL_SUFFIXES
        return sorted(
            p
            for p in self.folder.iterdir()
            if p.is_file()
            and not p.name.startswith(".")
            and p.suffix.lower() in suffixes
        )

    def search(
        self, query: str, *, media: str, n: int, min_duration_s: float | None = None
    ) -> Sequence[Candidate]:
        words = _tokens(query)
        files = sorted(self._files(media), key=lambda p: -len(words & _tokens(p.stem)))
        return [
            Candidate(
                provider=self.name,
                id=p.name,
                media=media,
                path=str(p),
                credit={"licence": self.licence, "title": p.stem},
                query=query,
            )
            for p in files
        ]


def _folder(entry: Mapping[str, Any], base: Path | None) -> FolderProvider:
    ref, licence = entry.get("ref"), entry.get("licence")
    if not ref or not licence:
        raise ValueError(
            "a folder provider needs ref (the folder, relative to the Look) and "
            "licence (what its files may be used under)"
        )
    if base is None:
        raise ValueError("a folder provider's ref needs the Look's folder (base=)")
    folder = (base / ref).resolve()
    if not folder.is_dir():
        raise ValueError(f"folder provider: {ref!r} is not a folder under the Look")
    return FolderProvider(folder, licence)


register_provider("folder", _folder)
