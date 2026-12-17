"""Resolve a ``source`` background into a ``clips`` background, by the lyrics (muvid#468).

A ``source`` background is a REQUEST ("footage for these lyrics, from these places,
feeling like this brief"), not media. Renderers only know concrete kinds, so it is
resolved first, into a ``clips`` background whose every clip carries its credit,
and the result is returned as data: the caller stores it, and the same plan renders
again without a second search (searches drift; a stored plan does not).

Three registries, each one keyword argument of :func:`resolve_background`, each with
a default that works with no account and spends nothing:

``providers``
    search (and, for remote media, a URL the resolver fetches) per named source.
    Registered in :mod:`muvid.backgrounds.providers`: ``wikimedia`` and
    ``internet_archive`` (keyless; the default pair), ``pexels`` and ``pixabay``
    (usable only when their key is set), ``openverse`` (images) and ``folder`` (a
    local folder, with the licence its owner states). Searching is
    ``illustration``'s: muvid adds no scraper.
``terms``
    the lyrics of each timed section (plus the brief) to search queries. The
    default, ``keywords``, ranks each section's content words by how particular
    they are to it (no model, no network); an LLM strategy registers beside it.
``select``
    for one shot, the candidates in the order to try them. The default,
    ``spread``, never repeats a clip in a song while an unused one is left, and
    varies its first pick by the seed.

Every fetched file is checked twice before it is used: as a strict image or video
at the fetch (``muvid.mcp._fetch``, kind ``visual``) and by the background probe's
demuxer and codec allowlist (``render_ass.probe_background``). A candidate that
fails either is skipped, and said so in ``notes``.
"""

from __future__ import annotations

import math
import random
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Protocol, Sequence

__all__ = [
    "Candidate",
    "Provider",
    "ProviderSpec",
    "ResolvedBackground",
    "Shot",
    "SongSection",
    "DEFAULT_PROVIDERS",
    "providers",
    "terms_strategies",
    "select_strategies",
    "register_provider",
    "register_terms",
    "register_select",
    "song_sections",
    "shots_for",
    "keyword_terms",
    "spread_select",
    "resolve_background",
]

#: What a ``source`` asks of when a caller has nothing to say: no account needed.
DEFAULT_PROVIDERS: tuple[Mapping[str, Any], ...] = (
    {"name": "wikimedia"},
    {"name": "internet_archive"},
)
#: A shot's target length, in seconds: a section is cut into shots about this long.
SHOT_S = 10.0
#: A section longer than this is split at line starts, so a long verse gets more
#: than one set of search words.
MAX_SECTION_S = 40.0
#: Results asked of each provider per query and medium.
PER_QUERY = 8
#: A section stops querying once its pool holds this many candidates per shot.
POOL_PER_SHOT = 3
#: Search words per section query.
KEYWORDS_PER_QUERY = 2
#: ``spread`` varies its first pick among this many unused, best-ranked candidates.
SELECT_WINDOW = 3
#: The opening and closing fraction of a long video never chosen as a window
#: (title cards, leaders, end credits).
EDGE_FRACTION = 0.05
#: The shortest piece of a video worth a cut: a shorter clip is passed over for a
#: shot that still has this much to fill (and the blends of a longer one are never
#: capped by the renderer, which allows a blend a quarter of a clip).
MIN_CLIP_S = 4.0
#: A shot is covered when less than this is left to fill (rounding, not a gap).
COVERED_S = 0.01
#: Source time kept spare on each side of a window, for the crossfades.
WINDOW_MARGIN_S = 1.0
#: The fetch cap for one background file, in bytes (env ``MUVID_BACKGROUND_MAX_BYTES``).
MAX_FETCH_BYTES = int(
    __import__("os").environ.get("MUVID_BACKGROUND_MAX_BYTES", str(250 * 1024 * 1024))
)


# --------------------------------------------------------------------------
# records
# --------------------------------------------------------------------------


@dataclass(frozen=True, slots=True, kw_only=True)
class Candidate:
    """One piece of media a provider offers: where it is, what it is, whose it is.

    Exactly one of ``url`` (remote: the resolver fetches it) and ``path`` (local:
    used in place) is set. ``credit`` is a Look clip credit (``licence`` required).
    """

    provider: str
    id: str
    media: str
    credit: Mapping[str, str]
    url: str = ""
    path: str = ""
    duration_s: float | None = None
    query: str = ""
    #: The provider's own record, for its ``prepare`` (never compared or stored).
    raw: Any = field(default=None, compare=False, repr=False)

    @property
    def key(self) -> tuple[str, str]:
        return (self.provider, self.id)


@dataclass(frozen=True, slots=True)
class SongSection:
    """A stretch of the song and the words sung in it."""

    label: str
    start: float
    end: float
    text: str


@dataclass(frozen=True, slots=True)
class Shot:
    """One clip's place in the song: ``section`` indexes :func:`song_sections`."""

    index: int
    section: int
    start: float
    end: float

    @property
    def length(self) -> float:
        return self.end - self.start


class Provider(Protocol):
    """Search one source. ``media`` is ``"video"`` or ``"image"``.

    A provider may also define ``prepare(candidate) -> Candidate``: the second call
    a search hit needs before it can be fetched (a film's playable file, its
    licence re-read from the item). The resolver calls it only on the candidates
    it tries, never on every hit, and skips one it raises for.
    """

    def search(
        self, query: str, *, media: str, n: int, min_duration_s: float | None = None
    ) -> Sequence[Candidate]: ...


@dataclass(frozen=True, slots=True)
class ProviderSpec:
    """A registered provider: ``factory(entry, base)`` builds it from a Look entry;
    ``unavailable()`` says why it cannot run here (a key not set), or ``None``."""

    factory: Callable[[Mapping[str, Any], Path | None], Provider]
    unavailable: Callable[[], str | None] = lambda: None
    media: tuple[str, ...] = ("video", "image")


@dataclass(frozen=True, slots=True, kw_only=True)
class ResolvedBackground:
    """The plan a ``source`` became. ``background`` is a Look ``clips`` background."""

    background: Mapping[str, Any]
    credits: tuple[Mapping[str, Any], ...]
    sections: tuple[Mapping[str, Any], ...]
    notes: tuple[str, ...] = ()
    request: Mapping[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "background": dict(self.background),
            "credits": [dict(c) for c in self.credits],
            "sections": [dict(s) for s in self.sections],
            "notes": list(self.notes),
            "request": dict(self.request),
        }


# --------------------------------------------------------------------------
# registries
# --------------------------------------------------------------------------

#: name -> :class:`ProviderSpec`; filled by :mod:`muvid.backgrounds.providers`.
providers: dict[str, ProviderSpec] = {}
#: name -> ``terms(texts, *, brief) -> [[query, ...] per section]``.
terms_strategies: dict[str, Callable[..., list[list[str]]]] = {}
#: name -> ``select(shot, pools, *, used, seed) -> [Candidate, ...]``.
select_strategies: dict[str, Callable[..., list[Candidate]]] = {}


def register_provider(
    name: str,
    factory: Callable[[Mapping[str, Any], Path | None], Provider],
    *,
    unavailable: Callable[[], str | None] = lambda: None,
    media: Sequence[str] = ("video", "image"),
) -> None:
    """Make ``name`` usable as a ``source`` provider (replaces an existing one)."""
    providers[name] = ProviderSpec(factory, unavailable, tuple(media))


def register_terms(name: str, fn: Callable[..., list[list[str]]]) -> None:
    """Make ``name`` a terms strategy."""
    terms_strategies[name] = fn


def register_select(name: str, fn: Callable[..., list[Candidate]]) -> None:
    """Make ``name`` a select strategy."""
    select_strategies[name] = fn


def _registered(table: Mapping[str, Any], name_or_fn: Any, what: str) -> Any:
    if callable(name_or_fn):
        return name_or_fn
    try:
        return table[name_or_fn]
    except KeyError:
        raise ValueError(
            f"unknown {what} {name_or_fn!r}; registered: {sorted(table)}"
        ) from None


def _ensure_providers() -> None:
    import muvid.backgrounds.providers  # noqa: F401  (registers the built-ins)


# --------------------------------------------------------------------------
# the song: sections and shots
# --------------------------------------------------------------------------


def _as_timed_text(timed_text: Any):
    from muvid.lyricvid import timed_text as tt

    if isinstance(timed_text, tt.TimedText):
        return timed_text
    if isinstance(timed_text, Mapping):
        return tt.from_dict(timed_text)
    import json

    return tt.from_dict(json.loads(Path(timed_text).read_text(encoding="utf-8")))


def _line_text(line) -> str:
    return line.text or " ".join(w.text for w in line.words)


def song_sections(
    timed_text: Any,
    *,
    duration: float | None = None,
    max_section_s: float = MAX_SECTION_S,
) -> list[SongSection]:
    """The song cut where its timed sections start, covering ``[0, duration]``.

    The time before the first sung word belongs to the first section and an
    instrumental gap to the section before it. A section longer than
    ``max_section_s`` is split at line starts. A song with no timed words is one
    section with no text.

    >>> from muvid.lyricvid.timed_text import from_words
    >>> tt = from_words([("rain", 2, 3), ("falls", 3, 4), ("sun", 30, 31)], line_gap_s=5)
    >>> [(s.start, s.end, s.text) for s in song_sections(tt, duration=40)]
    [(0.0, 40.0, 'rain falls sun')]
    >>> [(s.start, s.end, s.text) for s in song_sections(tt, duration=40, max_section_s=20)]
    [(0.0, 30.0, 'rain falls'), (30.0, 40.0, 'sun')]
    """
    tt = _as_timed_text(timed_text)
    total = float(duration if duration is not None else tt.duration)
    lines = [(sec.label, ln) for sec in tt.sections for ln in sec.lines if ln.words]
    if total <= 0:
        raise ValueError("the song has no duration: pass duration=")
    if not lines:
        return [SongSection("song", 0.0, total, "")]
    # one group per labelled section, split when too long
    groups: list[tuple[str, list]] = []
    for label, ln in lines:
        start = ln.words[0].start
        if (
            not groups
            or groups[-1][0] != label
            or start - groups[-1][1][0].words[0].start > max_section_s
        ):
            groups.append((label, [ln]))
        else:
            groups[-1][1].append(ln)
    starts = [0.0] + [g[1][0].words[0].start for g in groups[1:]]
    ends = starts[1:] + [total]
    return [
        SongSection(label, round(s, 3), round(e, 3), " ".join(_line_text(x) for x in g))
        for (label, g), s, e in zip(groups, starts, ends)
        if e > s
    ]


def shots_for(sections: Sequence[SongSection], *, shot_s: float = SHOT_S) -> list[Shot]:
    """Each section cut into equal shots about ``shot_s`` long (at least one).

    >>> [(s.section, s.start, s.end) for s in shots_for([SongSection("v", 0, 25, "")])]
    [(0, 0.0, 12.5), (0, 12.5, 25.0)]
    """
    shots: list[Shot] = []
    for k, sec in enumerate(sections):
        n = max(1, round((sec.end - sec.start) / shot_s))
        step = (sec.end - sec.start) / n
        for j in range(n):
            a = sec.start + j * step
            b = float(sec.end) if j == n - 1 else sec.start + (j + 1) * step
            shots.append(Shot(len(shots), k, round(a, 3), round(b, 3)))
    return shots


# --------------------------------------------------------------------------
# terms: the default spends nothing
# --------------------------------------------------------------------------

#: Words too common to search for, in the languages lyrics most often come in
#: here. A language not listed still works: its function words just rank low,
#: being in every section.
STOPWORDS = frozenset(
    """
    a about after again all also am an and any are as at be because been before
    being but by can could did do does doing down for from had has have having he
    her here hers him his how i if in into is it its just like me more my no nor
    not now of off on once only or other our out over own same she should so some
    such than that the their them then there these they this those through to too
    under until up very was we were what when where which while who whom why will
    with would you your yours yeah oh ooh ah la na hey baby gonna wanna gotta cause
    get got let make made know say said go going come came see one two way back
    le la les un une des du de et ou mais donc car ni que qui quoi dont je tu il
    elle on nous vous ils elles me te se mon ma mes ton ta tes son sa ses notre nos
    votre vos leur leurs ce cet cette ces au aux en dans par pour sur sous avec sans
    pas plus ne y est sont suis es etait fait comme tout tous toute toutes si oui non
    el los las uno una unos unas del al lo y o pero que quien como cuando donde yo
    tu usted nosotros ellos ellas mi mis tus su sus nuestro es son soy eres esta
    estoy con sin por para sobre muy mas ya no si ay
    der die das ein eine und oder aber ich du er sie es wir ihr mit von zu den dem
    ist bin nicht auch auf aus bei
    """.split()
)
_WORD = re.compile(r"[^\W\d_]+", re.UNICODE)


def _plain(word: str) -> str:
    """Lower-case, accents folded (so ``était`` and ``etait`` are one word)."""
    folded = unicodedata.normalize("NFKD", word.lower())
    return "".join(c for c in folded if not unicodedata.combining(c))


def _content_words(text: str) -> list[str]:
    return [
        w
        for w in (_plain(m) for m in _WORD.findall(text))
        if len(w) > 2 and w not in STOPWORDS
    ]


def keyword_terms(
    texts: Sequence[str], *, brief: str = "", per_query: int = KEYWORDS_PER_QUERY
) -> list[list[str]]:
    """Search queries per section, best first: the section's most particular words.

    A word scores its count in the section times how few sections share it
    (tf-idf), ties broken by first appearance. Each section gets its top words
    together, then each alone, then the brief (with the top word, then alone).

    >>> keyword_terms(["the river runs to the river sea", "fire in the night"])
    [['river runs', 'river', 'runs'], ['fire night', 'fire', 'night']]
    >>> keyword_terms(["", "stars"], brief="night city")
    [['night city'], ['night city stars', 'stars', 'night city']]
    """
    words = [_content_words(t) for t in texts]
    df = Counter(w for ws in words for w in set(ws))
    n = max(1, len(texts))
    out: list[list[str]] = []
    for ws in words:
        tf = Counter(ws)
        first = {w: i for i, w in reversed(list(enumerate(ws)))}
        ranked = sorted(tf, key=lambda w: (-tf[w] * math.log(1 + n / df[w]), first[w]))[
            :per_query
        ]
        queries: list[str] = []
        if brief and ranked:
            queries.append(f"{brief} {ranked[0]}")
        if len(ranked) > 1 and not brief:
            queries.append(" ".join(ranked))
        queries += ranked
        if brief:
            queries.append(brief)
        out.append(list(dict.fromkeys(q for q in queries if q.strip())))
    return out


register_terms("keywords", keyword_terms)


# --------------------------------------------------------------------------
# select: no repeat while an unused clip is left
# --------------------------------------------------------------------------


def spread_select(
    shot: Shot,
    pools: Sequence[Sequence[Candidate]],
    *,
    used: Mapping[tuple[str, str], int],
    seed: int = 0,
) -> list[Candidate]:
    """The candidates to try for ``shot``, in order.

    Unused candidates of the shot's own section first (the first pick drawn from
    the best :data:`SELECT_WINDOW` by ``seed``), then unused ones of the other
    sections nearest first, then repeats, least used first. So a clip plays twice
    in a song only when the pool is too small.
    """
    own = list(pools[shot.section]) if shot.section < len(pools) else []
    order = sorted(range(len(pools)), key=lambda k: abs(k - shot.section))
    others = [c for k in order if k != shot.section for c in pools[k]]
    seen: set[tuple[str, str]] = set()
    unused_own, unused_other, repeats = [], [], []
    for c in own + others:
        if c.key in seen:
            continue
        seen.add(c.key)
        if used.get(c.key):
            repeats.append(c)
        elif c in own:
            unused_own.append(c)
        else:
            unused_other.append(c)
    if unused_own:
        window = min(SELECT_WINDOW, len(unused_own))
        first = random.Random(f"{seed}:{shot.index}").randrange(window)
        unused_own.insert(0, unused_own.pop(first))
    repeats.sort(key=lambda c: used[c.key])
    return unused_own + unused_other + repeats


register_select("spread", spread_select)


# --------------------------------------------------------------------------
# fetch and check
# --------------------------------------------------------------------------

_SAFE_ID = re.compile(r"[^A-Za-z0-9_-]+")


def _dest_for(candidate: Candidate, media_dir: Path) -> Path:
    from urllib.parse import urlparse

    from muvid.footage.media_types import MEDIA_SUFFIXES

    suffix = Path(urlparse(candidate.url).path).suffix.lower()
    if suffix not in MEDIA_SUFFIXES:
        suffix = ".mp4" if candidate.media == "video" else ".jpg"
    import hashlib

    # cleaned for a file name, plus a hash of the real id: two ids that clean to the
    # same name never share a file (and so never each other's credit)
    stem = _SAFE_ID.sub("-", f"{candidate.provider}-{candidate.id}").strip("-")[:80]
    tag = hashlib.sha256(f"{candidate.provider}\0{candidate.id}".encode()).hexdigest()[
        :8
    ]
    return media_dir / f"{stem}-{tag}{suffix}"


class SourceError(ValueError):
    """A provider could not answer (its service refused, failed or was unreachable).

    A provider raises it, or an ``OSError``, for what is the SOURCE's trouble; the
    resolver notes it and goes on. Anything else a provider raises is a bug and
    propagates.
    """


def _skippable_errors() -> tuple[type[BaseException], ...]:
    """What makes one candidate or one search unusable, never the song: a network
    or file error, a refusal (``ValueError``: the fetch guard, the probe, a
    provider's :class:`SourceError`) and an ffmpeg that could not read the file."""
    from muvid.visualize.ffmpeg import FfmpegError

    return (OSError, ValueError, FfmpegError)


#: An absolute path, POSIX (``/a/b/c``) or Windows (``C:\\a\\b`` or ``C:/a/b``);
#: group 1 or 2 is its last component.
_ABS_PATH = re.compile(
    r"(?<![\w.:])/(?:[^\s'\"/:]+/)+([^\s'\"/:]+)"
    r"|\b[A-Za-z]:[\\/](?:[^\s'\"\\/:]+[\\/])*([^\s'\"\\/:]+)"
)


def _scrub(error: BaseException) -> str:
    """An error's words with every absolute path cut to its file name: a note is
    written into the plan, which is shared with the video.

    >>> _scrub(ValueError("refused /home/someone/x/clip.webm: not a video"))
    'refused clip.webm: not a video'
    >>> _scrub(ValueError(r"refused C:\\Users\\someone\\x\\clip.webm: not a video"))
    'refused clip.webm: not a video'
    """
    return _ABS_PATH.sub(lambda m: m.group(1) or m.group(2), str(error))


def fetch_checked(candidate: Candidate, dest: Path) -> Path:
    """Fetch a remote candidate to ``dest`` as a strictly checked image or video.

    The default ``fetch=``: muvid's guarded intake (SSRF guard, size and time
    bounds, kind ``visual``). A file already at ``dest`` is reused.
    """
    if dest.is_file():
        return dest
    from muvid.mcp._fetch import fetch_media

    return fetch_media(candidate.url, dest, kind="visual", max_bytes=MAX_FETCH_BYTES)


def probe_checked(path: Path) -> tuple[bool, float | None]:
    """``(still, duration)`` of a background file, refused by the allowlist probe.

    The default ``probe=``. Raises ``ValueError`` for anything
    ``render_ass.probe_background`` refuses.
    """
    from muvid.lyricvid.render_ass import probe_background

    _, still = probe_background(path)
    if still:
        return True, None
    from muvid.visualize.ffmpeg import media_duration

    return False, float(media_duration(path))


def _window(
    duration: float | None, length: float, *, rng: random.Random
) -> tuple[float, float]:
    """``[in, out]`` of ``length`` seconds inside a video, away from its edges.

    >>> _window(100.0, 10.0, rng=random.Random(0))
    (71.865, 81.865)
    >>> _window(8.0, 10.0, rng=random.Random(0))
    (0.0, 8.0)
    """
    if duration is None or duration <= length:
        return 0.0, round(duration if duration else length, 3)
    lo = max(min(duration * EDGE_FRACTION, duration - length), 0.0)
    hi = max(duration * (1 - EDGE_FRACTION) - length, lo)
    lo, hi = min(lo + WINDOW_MARGIN_S, hi), max(hi - WINDOW_MARGIN_S, lo)
    start = lo + rng.random() * (hi - lo)
    return round(start, 3), round(start + length, 3)


def _local_copy(candidate: Candidate, media_dir: Path) -> Path:
    """A local candidate linked (else copied) into ``media_dir``, so the plan's refs
    all sit under its folder, whatever folder the files came from."""
    import os
    import shutil

    source = Path(candidate.path)
    dest = media_dir / f"{candidate.provider}-{source.name}"
    if not dest.exists():
        media_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.link(source, dest)
        except OSError:  # another filesystem: a copy, never a move
            shutil.copy2(source, dest)
    return dest


def _relative(path: Path, base: Path) -> str:
    try:
        return path.resolve().relative_to(base.resolve()).as_posix()
    except ValueError:
        raise ValueError(
            f"{path} is not under {base}: a Look ref is relative to its folder"
        ) from None


# --------------------------------------------------------------------------
# the resolver
# --------------------------------------------------------------------------


def _provider_instances(
    entries: Sequence[Mapping[str, Any]],
    *,
    base: Path | None,
    table: Mapping[str, ProviderSpec],
) -> tuple[list[tuple[str, Provider, tuple[str, ...]]], list[str]]:
    usable, notes = [], []
    for entry in entries:
        name = entry.get("name", "")
        spec = table.get(name)
        if spec is None:
            notes.append(f"provider {name!r} is not registered ({sorted(table)})")
            continue
        if reason := spec.unavailable():
            notes.append(f"provider {name!r} skipped: {reason}")
            continue
        if "license_allow" in (entry.get("params") or {}):
            notes.append(
                f"provider {name!r}: its licence filter is set by the Look "
                f"(license_allow={entry['params']['license_allow']!r}); read each "
                "credit's licence before publishing"
            )
        usable.append((name, spec.factory(entry, base), spec.media))
    return usable, notes


def _pool_for(
    queries: Sequence[str],
    *,
    needed: int,
    shot_s: float,
    media: Sequence[str],
    found: Sequence[tuple[str, Provider, tuple[str, ...]]],
    per_query: int,
    notes: list[str],
) -> list[Candidate]:
    skippable = _skippable_errors()
    pool: dict[tuple[str, str], Candidate] = {}
    for query in queries:
        for name, provider, offers in found:
            for medium in media:
                if medium not in offers:
                    continue
                try:
                    hits = provider.search(
                        query,
                        media=medium,
                        n=per_query,
                        min_duration_s=shot_s if medium == "video" else None,
                    )
                except skippable as e:  # one source down must not sink the song
                    notes.append(f"{name} search for {query!r} failed: {_scrub(e)}")
                    continue
                for c in hits:
                    pool.setdefault(c.key, c)
        if len(pool) >= needed * POOL_PER_SHOT:
            break
    return list(pool.values())


def resolve_background(
    background: Mapping[str, Any],
    timed_text: Any,
    *,
    base: str | Path,
    media_dir: str | Path | None = None,
    source_base: str | Path | None = None,
    duration: float | None = None,
    providers: Mapping[str, ProviderSpec] | None = None,
    terms: str | Callable[..., list[list[str]]] = "keywords",
    select: str | Callable[..., list[Candidate]] = "spread",
    fetch: Callable[[Candidate, Path], Path] | None = None,
    probe: Callable[[Path], tuple[bool, float | None]] | None = None,
    shot_s: float = SHOT_S,
    max_section_s: float = MAX_SECTION_S,
    per_query: int = PER_QUERY,
    crossfade_s: float | None = None,
) -> ResolvedBackground:
    """Resolve a ``source`` background into a ``clips`` background and its credits.

    Args:
        background: The Look's ``source`` background.
        timed_text: The song's timing (a ``TimedText``, its dict, or a JSON file).
        base: The folder the resolved refs are relative to (where the plan is kept).
        media_dir: Where fetched files go; under ``base`` (default ``base/media``).
            A file already there is reused, so re-resolving fetches nothing new. A
            local file (the folder provider) is linked in, so every ref is under
            ``base``.
        source_base: The folder a provider's own ``ref`` resolves against (the
            Look's folder; default ``base``).
        duration: The song's length (default: the timing's).
        providers: The provider registry (default :data:`providers`, filled by
            :mod:`muvid.backgrounds.providers`).
        terms, select: A registered strategy name or the callable itself.
        fetch, probe: How a remote candidate is fetched (default
            :func:`fetch_checked`), and how a file is checked (default
            :func:`probe_checked`: ``(still, duration)``, raising to refuse it).
        shot_s: The target shot length; sections are cut into shots about this long.
        crossfade_s: The crossfade the clips renderer draws between clips (default
            :data:`muvid.backgrounds.render.CLIPS_CROSSFADE_S`); a video's window
            is its shot plus this, so the crossfades do not eat into the song.

    Returns:
        A :class:`ResolvedBackground`; ``background`` validates as a Look ``clips``.

    Raises:
        ValueError: Not a ``source``; no usable provider; nothing found or usable.
    """
    if background.get("kind") != "source":
        raise ValueError(f"not a source background: {background.get('kind')!r}")
    base = Path(base)
    media_dir = Path(media_dir) if media_dir is not None else base / "media"
    _relative(media_dir, base)  # refuses a media_dir outside base, before any fetch
    if providers is None:
        _ensure_providers()
        providers = globals()["providers"]
    terms_fn = _registered(terms_strategies, terms, "terms strategy")
    select_fn = _registered(select_strategies, select, "select strategy")
    fetch = fetch or fetch_checked
    probe = probe or probe_checked
    if crossfade_s is None:
        from muvid.backgrounds.render import CLIPS_CROSSFADE_S as crossfade_s
    seed = int(background.get("seed", 0))
    media = tuple(background.get("media") or ("video", "image"))
    brief = background.get("brief", "") or ""

    sections = song_sections(timed_text, duration=duration, max_section_s=max_section_s)
    queries = terms_fn([s.text for s in sections], brief=brief)
    if not any(queries):
        raise ValueError(
            "nothing to search for: the lyrics give no words and there is no brief"
        )
    found, notes = _provider_instances(
        background.get("providers") or DEFAULT_PROVIDERS,
        base=Path(source_base) if source_base is not None else base,
        table=providers,
    )
    if not found:
        raise ValueError("no usable provider: " + "; ".join(notes))
    instances = {name: provider for name, provider, _ in found}
    shots = shots_for(sections, shot_s=shot_s)
    per_section = Counter(s.section for s in shots)
    pools = [
        _pool_for(
            queries[k],
            needed=per_section[k],
            shot_s=shot_s,
            media=media,
            found=found,
            per_query=per_query,
            notes=notes,
        )
        for k in range(len(sections))
    ]

    used: Counter = Counter()
    ready: dict[tuple[str, str], tuple[Path, bool, float | None]] = {}
    refused: set[tuple[str, str]] = set()
    clips: list[dict[str, Any]] = []
    spans: dict[tuple[str, str], list[list[float]]] = {}
    by_key: dict[tuple[str, str], Candidate] = {}
    skippable = _skippable_errors()

    def usable(c: Candidate, *, need: float, margin: float) -> bool:
        """Fetch and check ``c`` once; is it long enough for ``need`` seconds here?"""
        if c.key in refused:
            return False
        if c.key not in ready:
            try:
                if prepare := getattr(instances.get(c.provider), "prepare", None):
                    c = prepare(c)
                file = (
                    _local_copy(c, media_dir)
                    if c.path
                    else fetch(c, _dest_for(c, media_dir))
                )
                still, length = probe(file)
            except skippable as e:  # a bad candidate is skipped and named, never fatal
                refused.add(c.key)
                notes.append(f"skipped {c.provider} {c.id}: {_scrub(e)}")
                return False
            ready[c.key] = (file, still, length)
            by_key[c.key] = (
                c  # the prepared candidate: its credit may be the item's own
            )
        _, still, length = ready[c.key]
        return still or length is None or length - margin >= need

    # A shot is filled with clips until its time is covered, so the plan never relies
    # on the renderer starting the list again (which would replay the first clips and
    # shift every later section). A video's crossfades are read from inside its own
    # window: its window is what it shows plus one crossfade (half for the song's
    # first clip, which has no incoming blend), the clips renderer's arithmetic.
    for shot in shots:
        remaining, part = shot.length, 0
        while remaining > COVERED_S:
            margin = crossfade_s / 2 if not clips else crossfade_s
            need = min(remaining, MIN_CLIP_S)
            chosen = next(
                (
                    c
                    for c in select_fn(shot, pools, used=used, seed=seed)
                    if usable(c, need=need, margin=margin)
                ),
                None,
            )
            if chosen is None:
                raise ValueError(
                    f"no usable footage for {shot.start:.1f}-{shot.end:.1f} s: "
                    + "; ".join(notes[-5:])
                )
            file, still, length = ready[chosen.key]
            if still:
                a, b = 0.0, round(remaining, 3)
                shown = remaining
            else:
                rng = random.Random(
                    f"{seed}:{shot.index}:{part}:{chosen.provider}:{chosen.id}"
                )
                want = min(remaining, (length - margin) if length else remaining)
                a, b = _window(length, want + margin, rng=rng)
                shown = (b - a) - margin
            remaining -= shown
            part += 1
            used[chosen.key] += 1
            spans.setdefault(chosen.key, []).append([a, b])
            credit = dict(by_key[chosen.key].credit)
            clips.append(
                {"ref": _relative(file, base), "in": a, "out": b, "credit": credit}
            )

    resolved: dict[str, Any] = {"kind": "clips", "clips": clips}
    if "scrim" in background:
        resolved["scrim"] = background["scrim"]
    credits = tuple(
        {
            **by_key[k].credit,
            "provider": k[0],
            "id": k[1],
            "used_s": spans[k],
        }
        for k in spans
    )
    secs = tuple(
        {
            "label": s.label,
            "start": s.start,
            "end": s.end,
            "queries": queries[i],
        }
        for i, s in enumerate(sections)
    )
    return ResolvedBackground(
        background=resolved,
        credits=credits,
        sections=secs,
        notes=tuple(notes),
        request=dict(background),
    )
