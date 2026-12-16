"""Per-user, STATEFUL project for the footage-aligned ``music_video`` genre.

Unlike the visualizer (a pure function of audio+cover), a music-video project accumulates
state across calls: one fixed song, several uploaded clips, a persisted alignment
manifest, and rendered outputs. This is deliberately NEW infrastructure (not the stateless
``VisualizerWorkspace``), reusing only the identity + fetch + tool-aggregation seams.

Layout (default root ``~/.local/share/muvid``; override via ``MUVID_DATA_HOME`` — shared
with the visualizer's root, different subtree). **Never** inside the app/deploy tree:

- ``{root}/music_video/projects/{email}/{project_id}/manifest.json`` — title, canvas, song
- ``.../song/song.<ext>`` — the one fixed clean song
- ``.../clips/{clip_id}.<ext>`` — an uploaded footage clip
- ``.../alignments.json`` — the persisted per-clip alignment
- ``.../renders/{render_id}/`` — an assembled music video
- ``.../edits/{edit_id}.json`` — a named, persisted edit (an EDL plus how it was made)
- ``.../cover.jpg`` — the project's cover frame (hosted projects only)

**The catalog seam.** ``MusicVideoFootageProject(..., media_catalog=None)``: when a host
places the project (:class:`muvid.Project`), every song, clip, render and cover that
lands here is also registered in the host's artifact catalog
(:class:`muvid.catalog.HostArtifactCatalog`) and its ``artifact_id`` recorded beside it,
so the host can serve the bytes. ``None`` — the MCP connector's per-caller workspace —
registers nothing and records nothing, so its on-disk records are unchanged.

**Every JSON record here is replaced, never truncated in place** (muvid#17 item 4).
``manifest.json`` and ``alignments.json`` used to be bare ``write_text`` calls — a
truncate-then-write — while ``manifest()`` deliberately swallows ``OSError``/``ValueError``
so an unreadable project reads as an EMPTY one. Put together, a process killed between
the truncate and the write left a project that presented as having no song and no clips:
not an error a caller could act on, but a plausible state a caller would act on wrongly
(re-uploading everything, or rendering nothing). The scoring layer three directories
away already wrote tmp + ``os.replace``; :func:`atomic_write_text` is the ONE such dance
now, shared by every manifest/alignment/meta write here, ``scoring/grid.py`` (through
:func:`atomic_write_bytes`, its ``.npz`` primitive) and ``downloads.organise``. A reader
sees the whole prior record or the whole new one. The on-disk FORMAT is untouched: that
would be a migration.

**Invalidation runs BEFORE the write that would make the stale artifact look current.**
``set_song`` drops ``alignments.json`` and the score tracks first and replaces the manifest
LAST, so no crash window leaves a manifest naming the new song beside an alignment measured
against the old one — the offsets would then be read as if they belonged to it, which is
muvid#59's silently-out-of-sync video by another route.

Invalidation is deliberate and lives here, beside the state it protects: ``set_song``
and ``remove_clip`` both drop ``alignments.json`` and every persisted score track,
because the alignment is a measurement of exactly the song and the clip set that were
present when it was taken (muvid#22 — a removed clip's offset must not outlive the
clip, and the score tensor is keyed on that alignment's fingerprint).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import time
import warnings
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from muvid.footage.edl import DECLARED, FootageAlignment
from muvid.paths import (
    DATA_HOME_ENV_VAR as _DATA_HOME_ENV_VAR,
    caller_bucket,
    canonical_email,
    data_home,
    safe_component,
)

#: Re-exported from :mod:`muvid.paths`, the SSOT for where muvid's data lives. Kept as
#: names here because both are public API of this module (``muvid.mcp`` re-exports
#: ``data_root``, and ``downloads`` imports ``safe_component`` from here).
DATA_HOME_ENV_VAR = _DATA_HOME_ENV_VAR

#: Named output canvases a project may choose at create (the genre Templates).
CANVASES: dict[str, tuple[int, int]] = {
    "landscape": (1920, 1080),
    "portrait": (1080, 1920),
    "square": (1080, 1080),
}
DEFAULT_CANVAS_NAME = "landscape"


def data_root() -> Path:
    """The muvid data root: ``$MUVID_DATA_HOME`` or ``~/.local/share/muvid``.

    A thin forwarder rather than ``data_root = data_home``: a plain alias keeps
    ``__module__ == "muvid.paths"``, which drops the name out of anything that filters
    a module's members by where they were defined — ``automodule :members:`` (so this
    docstring would not render here) and this repo's own drift-test idiom in
    ``tests/test_mcp.py``. Costs one call; keeps the module's surface introspectable.
    """
    return data_home()


#: What a caller-chosen id (a clip's, an edit's) may be — after surrounding whitespace is
#: dropped. Letters, digits, ``_`` and ``-`` only: an id names a FILE (``clips/<id>.mp4``,
#: ``edits/<id>.json``), and a looser rule let ``*`` through to a glob that deleted every
#: clip, and ``" c1"`` replace ``c1``'s bytes under a different manifest key.
ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def normalise_id(value: str, *, label: str) -> str:
    """``value`` stripped, and refused (``ValueError``) unless it matches
    :data:`ID_PATTERN`.

    >>> normalise_id(" c01 ", label="clip_id")
    'c01'
    >>> normalise_id("*", label="clip_id")
    Traceback (most recent call last):
        ...
    ValueError: invalid clip_id '*': use 1-64 letters, digits, '_' or '-'
    """
    v = (value or "").strip() if isinstance(value, str) else ""
    if not ID_PATTERN.fullmatch(v):
        # an id is a name of at most 64 characters: never echo more of a refused one
        shown = repr(value)[:66]
        raise ValueError(
            f"invalid {label} {shown}: use 1-64 letters, digits, '_' or '-'"
        )
    return v


def _files_with_stem(directory: Path, stem: str) -> list[Path]:
    """The files in ``directory`` whose name is exactly ``<stem>.<one extension>`` — an
    exact match, never a glob, so ``A`` does not reach ``A.x.mp4``."""
    if not directory.is_dir():
        return []
    return [
        p
        for p in directory.iterdir()
        if p.is_file() and p.suffix and p.name[: -len(p.suffix)] == stem
    ]


def replace_file(src, dest, *, link: bool = False) -> Path:
    """Put a copy of ``src`` at ``dest`` as a NEW file (temp sibling + ``os.replace``).

    ``link=True`` makes the new name a HARDLINK of ``src`` instead of a copy, so an asset
    bound into a second project is stored once (muvid#22); it falls back to a copy where
    the filesystem cannot link (another device, a FAT volume). Safe because nothing here
    writes a stored file in place.

    Never writes into an existing ``dest``: a project's media is hardlinked into the
    host's content-addressed catalog (``blobs/<sha256>``), so an in-place overwrite would
    silently change the bytes behind an id that names the old ones. A rename gives
    ``dest`` a new inode and leaves the blob exactly as it was.
    """
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(
        dir=str(dest.parent), prefix=f".{dest.name}.", suffix=".tmp"
    )
    os.close(fd)
    try:
        copy_or_link(src, tmp, link=link)
        os.replace(tmp, dest)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return dest


def copy_or_link(src, dest, *, link: bool = False) -> None:
    """Make ``dest`` (which exists, as a ``mkstemp`` placeholder) a copy of ``src`` — or
    with ``link=True`` a hardlink of it, falling back to a copy when linking fails."""
    if link:
        try:
            os.unlink(dest)
            os.link(src, dest)
            return
        except OSError:
            Path(dest).unlink(missing_ok=True)  # the placeholder, if the link failed
    shutil.copyfile(src, dest)


def store_cover(
    root, image, *, taken_from: str, register, update_manifest
) -> "str | None":
    """Put ``image`` at ``<root>/cover.jpg`` (as a NEW file, so a blob the previous cover
    was hardlinked into keeps its bytes), register it, and record
    ``{file, taken_from[, artifact_id]}`` as the manifest's ``cover``; return the id.

    The one cover primitive of every hosted production (footage, lyric video,
    visualizer): ``register(path, kind=...)`` is the catalog seam (``None`` result with
    no catalog), ``update_manifest(change)`` the production's own locked manifest write.
    """
    dest = Path(root) / "cover.jpg"
    if Path(image) != dest:
        replace_file(image, dest)
    artifact_id = register(dest, kind="image")
    cover = {"file": dest.name, "taken_from": taken_from}
    _set_or_drop(cover, "artifact_id", artifact_id)
    update_manifest(lambda m: m.update(cover=cover))
    return artifact_id


@contextmanager
def fresh_output(dest):
    """A temp path beside ``dest`` for a writer that cannot be told to be careful
    (ffmpeg); on success it is renamed onto ``dest`` — a new inode, as in
    :func:`replace_file` — and on failure removed."""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f".{dest.stem}.{os.getpid()}.tmp{dest.suffix}")
    try:
        yield tmp
        os.replace(tmp, dest)
    finally:
        tmp.unlink(missing_ok=True)


def file_identity(path) -> "tuple[int, int, int] | None":
    """``(inode, size, mtime_ns)`` of ``path``, or ``None`` when it is absent — what a
    measurement recorded after the fact checks the file still is (muvid#254). Every
    project write replaces a file (a new inode, :func:`replace_file`), so a re-upload
    under the same name never shares an identity with the file it replaced."""
    try:
        st = os.stat(path)
    except FileNotFoundError:
        return None
    return st.st_ino, st.st_size, st.st_mtime_ns


#: The suffix every muvid lock file carries — ``dol``'s sidecar for the file it protects.
LOCK_SUFFIX = ".lock"


@contextmanager
def file_lock(path):
    """An exclusive advisory lock on the lock file ``path`` (which must end in
    :data:`LOCK_SUFFIX`) for a read-modify-write. Serialises concurrent edits of one
    project's files; each write is also atomic, so a reader never needs the lock.

    The fleet's lock, :func:`dol.atomic.file_lock` (muvid#254): on Windows it polls
    rather than raising after ~10 s of contention (``LK_LOCK`` did, and
    :func:`muvid.footage.beats.cached_signals` holds its lock across minutes of work),
    and the body still runs when the folder cannot be locked at all (read-only, a
    filesystem without lock support). ``path`` names the lock file itself, as before,
    so every existing lock file keeps its name. Not re-entrant: taking it again on the
    same path from the same thread raises ``RuntimeError`` (dol>=0.3.109) rather than
    waiting on itself.
    """
    from dol.atomic import file_lock as _file_lock

    path = Path(path)
    text = os.fspath(path)
    if not text.endswith(LOCK_SUFFIX):
        raise ValueError(
            f"a lock file's name ends in {LOCK_SUFFIX!r}, got {path.name!r}"
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    with _file_lock(text[: -len(LOCK_SUFFIX)], sidecar=LOCK_SUFFIX) as held:
        if not held:
            warnings.warn(
                f"could not lock {path.name} (a read-only folder, or a filesystem "
                "without lock support): this read-modify-write runs unserialised",
                stacklevel=3,
            )
        yield held


#: The manifest key of the song sequence (muvid#136).
SONG_SEQUENCE_KEY = "song_sequence"
#: What the project's song was joined from, when it is a song sequence (muvid#136).
SONG_SEQUENCE_MUX_KEY = "song_sequence_mux"


def _prune_sequence(m: dict, candidate_id: str) -> None:
    """Drop ``candidate_id`` from the manifest's song sequence (all of it when that
    leaves fewer than two songs: one song is no sequence)."""
    row = m.get(SONG_SEQUENCE_KEY)
    if not row:
        return
    ids = [c for c in row.get("candidate_ids", []) if c != candidate_id]
    if len(ids) < 2:
        m.pop(SONG_SEQUENCE_KEY, None)
    else:
        row["candidate_ids"] = ids


@dataclass(frozen=True)
class MusicVideoFootageProject:
    """One caller's stateful music-video project (song + clips + alignments + renders)."""

    email: str
    project_id: str
    root: Path
    #: Where this project's media is registered for a host to serve it — a
    #: :class:`muvid.catalog.HostArtifactCatalog` (anything with its ``register``), or
    #: ``None`` for the MCP workspace, which registers nothing.
    media_catalog: object = field(default=None, compare=False, repr=False)
    #: What :meth:`manifest` reads before anything is written — a hosted project's
    #: title and canvas come from its genre envelope, so READING its footage creates
    #: nothing; the first write persists them.
    defaults: dict = field(default_factory=dict, compare=False, repr=False)

    # -- the host catalog ------------------------------------------------------
    def _register(self, path, *, kind: str, **meta) -> "str | None":
        """Register ``path`` in the host catalog; its id, or ``None`` with no catalog."""
        if self.media_catalog is None:
            return None
        return self.media_catalog.register(path, kind=kind, **meta)

    # -- manifest ------------------------------------------------------------
    def _manifest_path(self) -> Path:
        return self.root / "manifest.json"

    def manifest(self) -> dict:
        try:
            return json.loads(self._manifest_path().read_text())
        except (OSError, ValueError):
            return {
                "title": self.project_id,
                "canvas": DEFAULT_CANVAS_NAME,
                **self.defaults,
            }

    def _write_manifest(self, m: dict) -> None:
        """Overwrite the manifest, unlocked — a test fixture's setup step only; every
        writer of a live project goes through :meth:`update_manifest`."""
        self.root.mkdir(parents=True, exist_ok=True)
        m.setdefault("created", time.time())
        atomic_write_text(self._manifest_path(), json.dumps(m, indent=2))

    def manifest_lock(self):
        """Serialise a read-modify-write of ``manifest.json`` (see :func:`file_lock`).

        Every manifest writer takes it, through :meth:`update_manifest` (muvid#254):
        each write was already atomic, but two writers that read the same manifest
        (an upload recording its clip while another records a duration) lost one
        update. The rule is the alignments lock's: do the slow work (copy, probe,
        hash, register) OUTSIDE it, then re-read and change under it. Lock order:
        :meth:`alignments_lock` may be held when this is taken, never the reverse, and
        nothing done under this lock takes another lock.
        """
        return file_lock(self.root / "locks" / "manifest.lock")

    def update_manifest(self, change):
        """Re-read the manifest under :meth:`manifest_lock`, apply ``change(m)`` (which
        mutates ``m`` in place and may raise to write nothing), and write it if it
        changed; return what ``change`` returned (:func:`update_json_record`).

        The read is STRICT, unlike :meth:`manifest`'s: only an absent manifest reads as
        the defaults. A transient read failure written back as "defaults plus this
        change" would drop every clip. And a change that changes nothing writes
        nothing, so a no-op neither creates a manifest nor moves its mtime.
        """
        from dol.atomic import InvalidJSONError

        def stamped(m):  # "created" rides the first write, as update_json sees one
            before = _record_dumps(m)
            out = change(m)
            if _record_dumps(m) != before:
                m.setdefault("created", time.time())
            return out

        self.root.mkdir(parents=True, exist_ok=True)
        try:
            return update_json_record(
                self._manifest_path(),
                stamped,
                default=self.manifest,
                lock=self.manifest_lock(),
            )
        except InvalidJSONError as e:  # a manifest torn before writes were atomic
            from muvid.footage.errors import FootageError

            raise FootageError(
                "this project's manifest.json is not valid JSON, so nothing can be "
                "recorded in it without losing what it held; restore it from a "
                "backup"
            ) from e

    def canvas(self) -> tuple[int, int]:
        return CANVASES.get(
            self.manifest().get("canvas"), CANVASES[DEFAULT_CANVAS_NAME]
        )

    # -- the fixed song ------------------------------------------------------
    def set_song(
        self,
        src_path: str,
        *,
        ext: str,
        name: str = "",
        duration_s: "float | None" = None,
        notice: str = "",
        link: bool = False,
        source_url: str = "",
        joined_from: "dict | None" = None,
    ) -> None:
        """Store (replacing) the project's one clean song from a local file.

        The order of operations is the contract (muvid#17 item 4), in three phases:

        1. **Everything that can fail runs first, against a staged copy** — the copy
           itself, the duration probe, the content hash. A missing source or an
           un-probeable file raises here and the project is exactly as it was: the old
           song, its alignment and its scores all still stand.
        2. **What the old song vouched for is dropped** — ``alignments.json`` and the
           score tracks — BEFORE the manifest can name the new song. The song is the
           alignment reference, so an offset measured against the old one is meaningless
           against the new one; but nothing on disk ties an alignment record to a song,
           so a manifest that named the new song beside the old alignment would have
           those offsets read as its own and cut a video silently out of sync (the
           muvid#59 failure shape, by a different route). Dropping first means the worst
           a crash can leave is a project that demands a fresh ``align_footage``.
        3. **The song file lands, then the manifest is replaced LAST** — it names the
           file, so the file must exist before any reader can be pointed at it.

        ``name`` is the display name (an uploaded file's original name); ``duration_s``
        is a duration the caller already probed, so a 100 MB song is not probed twice.
        ``notice`` is a copyright notice that travels with a song taken from a page link
        (muvid#274), recorded as ``song_notice`` only when given, with the page it came
        from as ``song_source_url`` (``source_url``, muvid#333). ``link`` makes the stored
        song a hardlink of ``src_path`` (an asset already in another project, muvid#22).
        ``joined_from`` says what the file was joined from (see
        :meth:`song_sequence_mux`), written with the song's own manifest entry.
        With a host catalog the song is registered too, and its id recorded as
        ``song_artifact_id`` (it equals ``song_hash``: both are the SHA-256 of the bytes).
        """
        import shutil

        suffix = _safe_ext(ext)
        song_dir = self.root / "song"
        dest = song_dir / f"song{suffix}"
        # Phase 1: stage beside the song dir (same filesystem, so the final move is a
        # rename) and measure. Nothing the project owns has been touched yet.
        self.root.mkdir(parents=True, exist_ok=True)
        fd, staged_name = tempfile.mkstemp(
            dir=str(self.root), prefix=".song.", suffix=suffix
        )
        os.close(fd)
        staged = Path(staged_name)
        # One cleanup for every phase, the lock's acquisition included: after os.replace
        # the staged name no longer exists and the unlink does nothing.
        try:
            copy_or_link(src_path, staged, link=link)
            duration = (
                float(duration_s) if duration_s is not None else _probe_duration(staged)
            )
            # Compute the song hash ONCE here (chunked) and cache it — scoring/reads
            # compare the stored hash rather than re-hashing a 100 MB file on every poll.
            digest = _hash_file(staged)
            # Phases 2-3b under the alignments lock (muvid#236). A writer merging under
            # it checks the song hash first, so once phase 2 has dropped the old
            # alignment none can save offsets until phase 3b has named the new song.
            # That holds only when 3b completes: if it raises (the catalog, the
            # manifest write), the lock is released with the NEW file in place, the
            # alignment dropped and the manifest still carrying the OLD hash, so a
            # writer may then save offsets under that hash. set_song again repairs it.
            with self.alignments_lock():
                # Phase 2: invalidate what the OLD song vouched for, before anything can
                # name the new one. footage_timeline/assemble then demand a fresh
                # align_footage rather than silently cutting to a song the offsets no
                # longer match.
                (self.root / "alignments.json").unlink(missing_ok=True)
                self.invalidate_scores()
                # Phase 3a: the file. Replace the whole dir so a prior song under a
                # different extension cannot be orphaned beside the new one.
                if song_dir.exists():
                    shutil.rmtree(song_dir)
                song_dir.mkdir(parents=True, exist_ok=True)
                os.replace(staged, dest)
                # Phase 3b: the manifest, LAST — after the catalog, so a manifest never
                # names an artifact id the host cannot resolve.
                artifact_id = self._register(
                    dest, kind="audio", artifact_id=digest, duration_s=duration
                )

                def name_the_song(m):
                    m["song"] = dest.name
                    m["song_duration"] = duration
                    m["song_hash"] = digest
                    _set_or_drop(m, "song_name", name or None)
                    _set_or_drop(m, "song_artifact_id", artifact_id)
                    _set_or_drop(m, "song_notice", notice or None)
                    _set_or_drop(m, "song_source_url", source_url or None)
                    _set_or_drop(
                        m,
                        SONG_SEQUENCE_MUX_KEY,
                        joined_from and {**joined_from, "song_hash": digest},
                    )

                self.update_manifest(name_the_song)
        finally:
            staged.unlink(missing_ok=True)

    def song_hash(self) -> str:
        """The clean song's content hash (cached in the manifest; computed if missing)."""
        h = self.manifest().get("song_hash")
        if not h:
            path = self.song_path()
            identity = file_identity(path)
            h = _hash_file(path)  # outside the lock: a 100 MB song takes a while

            def record(m):
                # only if it is still the very file that was hashed (#254)
                if m.get("song") == path.name and file_identity(path) == identity:
                    m["song_hash"] = h

            self.update_manifest(record)
        return h

    def invalidate_scores(self) -> None:
        """Delete persisted score tracks — the primary invalidation on song/offset change."""
        import shutil

        shutil.rmtree(self.root / "scores", ignore_errors=True)

    def song_path(self) -> Path:
        name = self.manifest().get("song")
        if not name:
            raise FileNotFoundError("no song set — call set_song first")
        return self.root / "song" / name

    def song_duration(self) -> float:
        d = self.manifest().get("song_duration")
        return float(d) if d is not None else _probe_duration(self.song_path())

    def has_song(self) -> bool:
        return bool(self.manifest().get("song"))

    # -- song candidates (muvid#135) ------------------------------------------
    def add_song_candidate(
        self,
        candidate_id: str,
        src_path: str,
        *,
        ext: str,
        name: str = "",
        duration_s: "float | None" = None,
        song_hash: str = "",
    ) -> str:
        """Store a song the footage could be cut to instead — a CANDIDATE, ranked by
        ``rank_songs`` and chosen with ``use_song_candidate``. It is not the project's
        song: nothing is aligned or scored against it. Returns its id.

        The file lands first, the manifest names it, and only then is a stale file of
        the same id with another extension removed — a crash never leaves the
        manifest naming a missing file."""
        cid = normalise_id(candidate_id, label="candidate_id")
        folder = self.root / "song_candidates"
        folder.mkdir(parents=True, exist_ok=True)
        dest = replace_file(src_path, folder / f"{cid}{_safe_ext(ext)}")
        artifact_id = self._register(dest, kind="audio")
        row = {"candidate_id": cid, "file": dest.name, "name": name or cid}
        _set_or_drop(row, "duration_s", duration_s)
        _set_or_drop(row, "song_hash", song_hash or None)
        _set_or_drop(row, "artifact_id", artifact_id)

        def add(m):
            rows = m.setdefault("song_candidates", [])
            rows[:] = [r for r in rows if r.get("candidate_id") != cid] + [row]

        self.update_manifest(add)
        for old in _files_with_stem(folder, cid):
            if old != dest:
                old.unlink()
        return cid

    def song_candidates(self) -> list[dict]:
        """``[{candidate_id, name, duration_s?, artifact_id?}]`` — no server paths."""
        return [
            {k: v for k, v in r.items() if k != "file"}
            for r in self.manifest().get("song_candidates", [])
        ]

    def song_candidate_path(self, candidate_id: str) -> Path:
        """The stored file of candidate ``candidate_id`` (exact id; ``KeyError`` if none)."""
        cid = normalise_id(candidate_id, label="candidate_id")
        for r in self.manifest().get("song_candidates", []):
            if r.get("candidate_id") == cid:
                return self.root / "song_candidates" / r["file"]
        raise KeyError(cid)

    def remove_song_candidate(self, candidate_id: str) -> bool:
        """Forget candidate ``candidate_id`` and its file; whether it existed."""
        cid = normalise_id(candidate_id, label="candidate_id")

        def drop(m) -> bool:
            rows = m.get("song_candidates", [])
            kept = [r for r in rows if r.get("candidate_id") != cid]
            found = len(kept) != len(rows)
            if found:
                m["song_candidates"] = kept
                _prune_sequence(m, cid)  # a sequence never names a missing song
            return found

        # the manifest first: it never names a missing file
        if not self.update_manifest(drop):
            return False
        for old in _files_with_stem(self.root / "song_candidates", cid):
            old.unlink()
        return True

    # -- the song sequence (muvid#136) ---------------------------------------
    def song_sequence(self) -> "dict | None":
        """``{"candidate_ids": [...], "crossfade_s": float}``: the song candidates, in
        order, the footage is to be cut to one after another; ``None`` when the project
        has none (one song, as always)."""
        row = self.manifest().get(SONG_SEQUENCE_KEY)
        return dict(row) if row else None

    def set_song_sequence(
        self, candidate_ids: "list[str]", *, crossfade_s: float
    ) -> None:
        """Record the sequence (replacing it); an empty list forgets it. The ids are
        the caller's to have checked (``service.set_song_sequence`` does): only the
        manifest is written, so nothing measured is invalidated."""

        def record(m):
            if candidate_ids:
                m[SONG_SEQUENCE_KEY] = {
                    "candidate_ids": list(candidate_ids),
                    "crossfade_s": float(crossfade_s),
                }
            else:
                m.pop(SONG_SEQUENCE_KEY, None)

        self.update_manifest(record)

    def song_sequence_mux(self) -> "dict | None":
        """``{"song_hash", "crossfade_s", "songs": [{"song_hash", "duration_s"}]}`` when
        the project's song IS a joined sequence, else ``None``. The record names the
        file it describes by content hash, so replacing the song retires it."""
        row = self.manifest().get(SONG_SEQUENCE_MUX_KEY)
        if not row or not self.has_song() or row.get("song_hash") != self.song_hash():
            return None
        return dict(row)

    # -- footage clips -------------------------------------------------------
    def add_clip(
        self,
        clip_id: str,
        src_path: str,
        *,
        ext: str,
        name: str = "",
        kind: str = "",
        taken_at: "float | None" = None,
        taken_source: str = "",
        source_hash: str = "",
        link: bool = False,
    ) -> str:
        """Store a footage clip from a local file; returns its ``clip_id``. ``link``
        stores it as a hardlink of ``src_path`` (an asset already in another project,
        muvid#22) instead of a copy.

        ``kind="still"`` stores a photo (no sound, no duration); the default is a video,
        and writes no ``kind`` key, so a manifest written before photos existed reads
        the same. ``taken_at`` (wall-clock seconds, see
        :mod:`muvid.footage.capture_time`) and ``taken_source`` (the tag it came from)
        are recorded only when known — a manifest without them reads the same too.
        ``source_hash`` is the hash of the file the clip was MADE from when the stored
        bytes are not those (a photo is stored re-encoded upright), so a re-import can
        tell an unchanged source without re-adding it; absent for a byte copy."""
        import shutil

        cid = normalise_id(clip_id, label="clip_id")
        clips_dir = self.root / "clips"
        clips_dir.mkdir(parents=True, exist_ok=True)
        # Remove any prior file for this clip_id (a re-add with a different extension would
        # otherwise orphan the old one) before writing the new one.
        for old in _files_with_stem(clips_dir, cid):
            old.unlink()
        dest = replace_file(src_path, clips_dir / f"{cid}{_safe_ext(ext)}", link=link)
        artifact_id = self._register(dest, kind="image" if kind == "still" else "video")
        entry = {"clip_id": cid, "file": dest.name, "name": name or cid}
        _set_or_drop(entry, "kind", kind or None)
        _set_or_drop(entry, "artifact_id", artifact_id)
        _set_or_drop(entry, "taken_at", taken_at)
        _set_or_drop(entry, "taken_source", taken_source or None)
        _set_or_drop(entry, "source_hash", source_hash or None)

        def add(m):
            clips = m.setdefault("clips", [])
            clips[:] = [c for c in clips if c.get("clip_id") != cid] + [entry]

        self.update_manifest(add)
        return cid

    def remove_clip(self, clip_id: str) -> dict:
        """Delete one clip — its file(s) and its manifest entry — and invalidate what
        was measured against it (muvid#22).

        A removal changes the clip SET the alignment describes, so ``alignments.json``
        is dropped and, with it, every persisted score track — the same invalidation
        ``set_song`` performs, and for the same reason: scores are keyed on the alignment
        fingerprint, which no longer matches. Whole-artifact, not surgical: pruning one
        record from the alignment would still move the fingerprint and strand the
        score manifest, and editing that manifest in place is a migration-surface change
        this method deliberately does not make.

        The steps run in an order where every crash-intermediate state is a valid
        project: alignment and scores go first (leaving "present, unaligned"), then the
        manifest (leaving at worst an orphan file ``add_clip`` would sweep), then the
        file — never a manifest entry pointing at a file that is gone.

        Returns what happened: ``{clip_id, name, files, alignment_invalidated,
        scores_invalidated}``. Raises ``KeyError`` for a ``clip_id`` the manifest does
        not hold; the MCP tool turns that into a refusal naming the known ids.
        """
        cid = normalise_id(clip_id, label="clip_id")
        alignment = self.root / "alignments.json"
        # Held through the manifest write: an `align` merging under the lock re-reads
        # the clip list, so it must not see this clip after its records are dropped.
        # This orders remove_clip against the other alignments writers; the manifest
        # write itself is under the manifest lock, as every manifest write is (#254).
        with self.alignments_lock():
            # Look the clip up UNDER the lock: a second remove that overlapped this one
            # must refuse, not drop the measured records made since the first (muvid#236).
            m = self.manifest()
            entry = next(
                (c for c in m.get("clips", []) if c.get("clip_id") == cid), None
            )
            if entry is None:
                raise KeyError(cid)
            had_alignment = alignment.exists()
            # A DECLARED offset is not a measurement of the clip set — a person set it
            # for one clip — so it outlives another clip's removal. Only measurements go.
            kept = [
                a
                for a in self.load_alignments()
                if a.source == DECLARED and a.clip_id != cid
            ]
            alignment.unlink(missing_ok=True)
            if kept:
                self.save_alignments(kept)
            had_scores = (self.root / "scores").exists()
            self.invalidate_scores()

            def drop(m):  # re-read: another writer may have changed it since
                m["clips"] = [c for c in m.get("clips", []) if c.get("clip_id") != cid]

            self.update_manifest(drop)
        removed_files = []
        # The same sweep add_clip uses: any extension this id was ever stored under.
        for old in _files_with_stem(self.root / "clips", cid):
            old.unlink()
            removed_files.append(old.name)
        return {
            "clip_id": cid,
            "name": entry.get("name", cid),
            "files": removed_files,
            "alignment_invalidated": had_alignment,
            "scores_invalidated": had_scores,
        }

    def clip_paths(self) -> dict:
        out = {}
        for c in self.manifest().get("clips", []):
            out[c["clip_id"]] = str(self.root / "clips" / c["file"])
        return out

    def list_clips(self) -> list[dict]:
        """``[{clip_id, name}]`` — plus ``artifact_id`` when the host catalog holds it,
        ``kind: "still"`` for a photo, ``has_song`` when a person said (``set_has_song``),
        and ``picture_duration`` (seconds) when the manifest recorded the video's picture
        length (muvid#322), so a screen can bound a slip by the picture, not the container."""
        rows = []
        for c in self.manifest().get("clips", []):
            row = {"clip_id": c["clip_id"], "name": c.get("name", c["clip_id"])}
            _set_or_drop(row, "artifact_id", c.get("artifact_id"))
            _set_or_drop(row, "kind", c.get("kind"))
            _set_or_drop(row, "has_song", c.get("has_song"))
            _set_or_drop(row, "taken_at", c.get("taken_at"))
            _set_or_drop(row, "picture_duration", c.get("picture_duration"))
            rows.append(row)
        return rows

    def song_info(self) -> "dict | None":
        """The song's display facts (``None`` before one is set)."""
        m = self.manifest()
        if not m.get("song"):
            return None
        info = {
            "file": m["song"],
            "name": m.get("song_name") or m["song"],
            "duration": m.get("song_duration"),
        }
        _set_or_drop(info, "artifact_id", m.get("song_artifact_id"))
        _set_or_drop(info, "notice", m.get("song_notice"))
        _set_or_drop(info, "source_url", m.get("song_source_url"))
        return info

    # -- named edits ---------------------------------------------------------
    @property
    def edits_dir(self) -> Path:
        return self.root / "edits"

    def _edit_path(self, edit_id: str) -> Path:
        return self.edits_dir / f"{normalise_id(edit_id, label='edit_id')}.json"

    def edits_lock(self):
        """Serialise a read-modify-write of this project's edits (see :func:`file_lock`)."""
        # ``locks/edits.lock`` beside the other two: a lock named just ``.lock`` has no
        # name before the suffix, which newer dol refuses as "a file path, not a folder"
        return file_lock(self.root / "locks" / "edits.lock")

    def has_edit(self, edit_id: str) -> bool:
        return self._edit_path(edit_id).exists()

    def write_edit(self, edit_id: str, record: dict) -> None:
        """Persist one named edit record (replacing it atomically)."""
        self.edits_dir.mkdir(parents=True, exist_ok=True)
        atomic_write_text(self._edit_path(edit_id), json.dumps(record, indent=2))

    def read_edit(self, edit_id: str) -> dict:
        """One edit record; ``KeyError`` if there is no such edit."""
        path = self._edit_path(edit_id)
        try:
            return json.loads(path.read_text())
        except FileNotFoundError:
            raise KeyError(edit_id) from None

    def delete_edit(self, edit_id: str) -> bool:
        """Remove one edit record (and its undo history); whether it existed."""
        path = self._edit_path(edit_id)
        existed = path.exists()
        path.unlink(missing_ok=True)
        self._history_path(edit_id).unlink(missing_ok=True)
        return existed

    def _history_path(self, edit_id: str) -> Path:
        # A sibling directory, so `list_edit_records`' *.json glob never sees it.
        name = normalise_id(edit_id, label="edit_id")
        return self.edits_dir / ".history" / f"{name}.json"

    def read_edit_history(self, edit_id: str) -> dict:
        """``{"undo": [...], "redo": [...]}`` — earlier/later versions of one edit."""
        try:
            h = json.loads(self._history_path(edit_id).read_text())
        except (OSError, ValueError):
            h = {}
        return {"undo": list(h.get("undo") or []), "redo": list(h.get("redo") or [])}

    def write_edit_history(self, edit_id: str, history: dict) -> None:
        """Persist one edit's undo/redo stacks (atomically; callers hold the lock)."""
        path = self._history_path(edit_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(path, json.dumps(history))

    def list_edit_records(self) -> list[dict]:
        """Every readable edit record, oldest first (by its ``created`` stamp)."""
        if not self.edits_dir.exists():
            return []
        rows = []
        for p in sorted(self.edits_dir.glob("*.json")):
            try:
                rec = json.loads(p.read_text())
            except (OSError, ValueError):
                continue
            if isinstance(rec, dict):
                rec.setdefault("edit_id", p.stem)
                rows.append(rec)
        rows.sort(key=lambda r: (r.get("created") or 0, r["edit_id"]))
        return rows

    # -- cover ---------------------------------------------------------------
    def cover_info(self) -> "dict | None":
        """``{file, artifact_id, taken_from}`` of the cover frame, or ``None``."""
        cover = self.manifest().get("cover")
        return dict(cover) if isinstance(cover, dict) else None

    def set_cover(self, image_path, *, taken_from: str) -> "str | None":
        """Store ``image_path`` as ``cover.jpg``, register it; return its artifact id."""
        return store_cover(
            self.root,
            image_path,
            taken_from=taken_from,
            register=self._register,
            update_manifest=self.update_manifest,
        )

    # -- alignments ----------------------------------------------------------
    def alignments_lock(self):
        """Serialise a read-modify-write of ``alignments.json`` (see :func:`file_lock`).

        Taken by EVERY writer — ``align``, ``set_offset``, ``clear_offset``,
        ``measure_spans``, :meth:`remove_clip`, :meth:`set_song` — and never across a
        measurement: a writer measures first, then re-reads and merges under the lock
        (muvid#236). Not re-entrant (``flock`` on a second descriptor waits on the first),
        so nothing holding it may call another writer. The lock file lives in its own
        ``locks/`` folder, as the edits lock lives in ``edits/``: a dotfile in the project
        root is what a torn atomic write leaves behind, and must stay readable as that.
        """
        return file_lock(self.root / "locks" / "alignments.lock")

    def save_alignments(self, aligns: list[FootageAlignment]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        atomic_write_text(
            self.root / "alignments.json",
            json.dumps([a.to_dict() for a in aligns], indent=2),
        )

    def load_alignments(self) -> list[FootageAlignment]:
        p = self.root / "alignments.json"
        if not p.exists():
            return []
        try:
            return [FootageAlignment.from_dict(d) for d in json.loads(p.read_text())]
        except (OSError, ValueError):
            # Treated as empty so the next ``align`` repairs it (atomic writes make a torn
            # file unexpected) — but that also drops any offset a person DECLARED, so it
            # is said, not silent (muvid#348).
            warnings.warn(
                "alignments.json could not be read: treating the project as unaligned "
                "(a re-align repairs it, and any offset you set by hand is lost)",
                RuntimeWarning,
                stacklevel=2,
            )
            return []

    # -- renders -------------------------------------------------------------
    @property
    def renders_dir(self) -> Path:
        """Where this project's renders live.

        Named to match ``VisualizerProject.renders_dir`` so anything that spans
        both muvid genres — ``muvid.downloads`` — sees one shape instead of
        branching on which drawer it is looking in.
        """
        return self.root / "renders"

    def new_render_dir(self, render_id: str) -> Path:
        rid = safe_component(render_id, label="render_id")
        d = self.renders_dir / rid
        d.mkdir(parents=True, exist_ok=True)
        return d

    def write_render_meta(self, render_id: str, meta: dict) -> None:
        rid = safe_component(render_id, label="render_id")
        atomic_write_text(
            self.root / "renders" / rid / "meta.json", json.dumps(meta, indent=2)
        )

    def ensure_render_refs(self) -> dict:
        """Give every render a stable, speakable reference; return ``{id: n}``.

        A render id is a uuid4 slice (``b02fc05417ea``) — fine for a URL, useless
        in a sentence. Nobody can ask for "a bit less of the wide shot in
        b02fc05417ea". So each render also carries a small ordinal, rendered as
        ``cut 4`` by :func:`nw.delivery.format_ref` at the delivery boundary.

        This module stores the INTEGER only. The word "cut" belongs to
        ``nw.delivery`` and is spelled in exactly one place; core muvid does not
        depend on nw (it is in the ``mcp`` extra, so ``muvid.visualize`` and
        downstreams like ``yb`` stay lightweight), and a local second spelling
        is precisely the drift ``nw.delivery`` exists to prevent.

        Two properties make it worth persisting rather than deriving:

        - **Stable.** Assigned once, at creation, and never renumbered. A
          position in a sorted list would shift under the user every time they
          rendered again, so the reference they wrote down would rot.
        - **Chronological.** Backfill runs OLDEST first, so ``cut 1`` is the
          first thing they made, which is what someone means by "the first cut".

        Self-healing on read, in the same spirit as an open-time schema
        migration: renders made before refs existed acquire one the first time
        anything lists or resolves them, and the assignment is written back so
        it never moves again.
        """
        rdir = self.root / "renders"
        if not rdir.exists():
            return {}
        rows = []
        for child in sorted(rdir.iterdir()):
            meta_path = child / "meta.json"
            if not (child.is_dir() and meta_path.exists()):
                continue
            try:
                meta = json.loads(meta_path.read_text())
            except (OSError, ValueError):
                continue
            rows.append((meta_path.stat().st_mtime, child.name, meta, meta_path))

        assigned = {
            name: int(meta["ref_n"])
            for _, name, meta, _ in rows
            if isinstance(meta.get("ref_n"), int)
        }
        # Oldest first: the earliest render becomes cut 1.
        rows.sort(key=lambda r: r[0])
        nxt = max(assigned.values(), default=0) + 1
        for _, name, meta, meta_path in rows:
            if name in assigned:
                continue
            try:
                # Under the meta's lock, so a concurrent organise is not lost; and a
                # ref another writer assigned meanwhile wins (refs never renumber).
                n = update_json_record(
                    meta_path,
                    lambda m, n=nxt: _assign_ref(m, n),
                    default=None,  # must exist: never re-create a removed render's record
                )
            except (OSError, ValueError):
                # A read-only or unreadable meta must not break listing; the ref is
                # still correct for THIS call, it just isn't durable yet.
                n = nxt
            assigned[name] = n
            nxt = max(nxt, n) + 1
        return assigned

    def next_render_ref(self) -> int:
        """The ordinal the next render will carry (1-based, never reused)."""
        return max(self.ensure_render_refs().values(), default=0) + 1

    def list_renders(self) -> list[dict]:
        rdir = self.root / "renders"
        if not rdir.exists():
            return []
        rows = []
        for child in sorted(rdir.iterdir()):
            meta = child / "meta.json"
            if child.is_dir() and meta.exists():
                try:
                    row = json.loads(meta.read_text())
                except (OSError, ValueError):
                    row = {"render_id": child.name}
                row.setdefault("render_id", child.name)
                row["_mtime"] = meta.stat().st_mtime
                rows.append(row)
        rows.sort(key=lambda r: r.pop("_mtime"), reverse=True)
        # Backfill is cheap (a stat + a parse already done above) and makes the
        # reference visible everywhere a render is, which is the only way a user
        # learns it exists.
        refs = self.ensure_render_refs()
        for row in rows:
            n = refs.get(row.get("render_id"))
            if n is not None:
                row.setdefault("ref_n", n)
        return rows


def _assign_ref(meta: dict, n: int) -> int:
    """The render's ``ref_n``: the one it holds when that is an int (assigned once,
    never renumbered — another writer may have got there first), else ``n``."""
    if not isinstance(meta.get("ref_n"), int):
        meta["ref_n"] = n
    return meta["ref_n"]


def _set_or_drop(d: dict, key: str, value) -> None:
    """``d[key] = value``, or remove ``key`` when ``value`` is ``None`` (omit-when-absent,
    so a record written without a host catalog is byte-identical to one written before
    the catalog existed)."""
    if value is None:
        d.pop(key, None)
    else:
        d[key] = value


def _safe_ext(ext: str) -> str:
    """``.<ext>`` when it is a media extension, else ``.bin`` (see :mod:`media_types`).

    >>> _safe_ext("MP4"), _safe_ext("m3u8"), _safe_ext("")
    ('.mp4', '.bin', '.bin')
    """
    from muvid.footage.media_types import MEDIA_SUFFIXES

    e = "." + (ext or "").strip().lower().lstrip(".")
    return e if e in MEDIA_SUFFIXES else ".bin"


def _probe_duration(path: Path) -> float:
    from muvid.visualize.ffmpeg import media_duration  # lazy

    return float(media_duration(path))


def _hash_file(path: Path, *, chunk: int = 1 << 20) -> str:
    """sha256 of a file, read in ``chunk``-sized blocks (never load the whole file)."""
    import hashlib

    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(chunk), b""):
            h.update(block)
    return h.hexdigest()


def atomic_write_bytes(path: Path, data: bytes) -> None:
    """Replace ``path``'s content with ``data`` so a reader never sees a torn file.

    The ONE tmp + fsync + ``os.replace`` dance in the package (muvid#17 item 4); every
    JSON record in this module goes through :func:`atomic_write_text`, and the
    scoring layer's ``.npz`` arrays come here directly. The pieces, and why each is
    load-bearing:

    - **The temp file is created in ``path``'s own directory** (``tempfile.mkstemp``,
      so a concurrent writer gets its own name rather than racing on a fixed
      ``.tmp``). ``os.replace`` is only a rename — and only atomic — within one
      filesystem; a temp under ``/tmp`` would make it a copy with a torn window.
    - **The temp is fsync'd before the rename.** Without it the rename can reach the
      journal before the data reaches the disk, and a power cut leaves the new name
      pointing at zeros — the failure mode a rename alone is wrongly believed to
      exclude.
    - **The directory is fsync'd after the rename, best-effort.** That is what makes
      the rename itself — and any ``unlink`` a caller did in the same directory just
      before it, which is how :meth:`MusicVideoFootageProject.set_song` orders its
      invalidation — durable. Directories cannot be opened for fsync on every platform
      (Windows), so an ``OSError`` there is the one exception swallowed: the data is
      already safe on disk; only the metadata's promptness is lost.
    - **On any failure the temp is removed and the error propagates.** ``write_text``
      raised too; the difference is that ``path`` still holds the previous complete
      record instead of a truncated one.

    ``mkstemp`` creates the file ``0600``, which is what these per-user records want and
    what ``downloads.organise`` already did for ``meta.json``; the mode of an existing
    file is not carried over, deliberately, so the outcome does not depend on history.
    """
    path = Path(path)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    _fsync_dir(path.parent)


def _fsync_dir(directory: Path) -> None:
    """Flush a directory's metadata (renames, unlinks) — best-effort, see the caller."""
    try:
        dfd = os.open(str(directory), os.O_RDONLY)
    except OSError:
        return  # a platform (Windows) or filesystem that cannot open a directory
    try:
        os.fsync(dfd)
    except OSError:
        pass  # same: the data is on disk; only the directory entry's promptness is lost
    finally:
        os.close(dfd)


def atomic_write_text(path: Path, text: str) -> None:
    """Atomically replace ``path`` with ``text`` (UTF-8) — see :func:`atomic_write_bytes`.

    Every ``manifest.json``, ``alignments.json`` and render ``meta.json`` write goes
    through here. UTF-8 is a superset of the ASCII ``json.dumps`` emits by default, so
    the bytes on disk are identical to what ``write_text`` produced and the locale-default
    ``read_text`` on the read side is untouched — the FORMAT does not change, only the
    way it gets there.
    """
    atomic_write_bytes(path, text.encode("utf-8"))


def update_json_record(path, change, *, default=dict, lock=None):
    """Re-read the JSON record at ``path`` under its lock, apply ``change(record)``
    (which mutates it in place and may raise to write nothing), and write it back only
    if it changed; return what ``change`` returned.

    The ONE locked read-modify-write of a muvid record (muvid#254, muvid#280), over the
    fleet's :func:`dol.atomic.update_json`: the lock is ``lock`` (a context manager
    yielding whether it is held, e.g. a project's ``manifest_lock()``; default
    :func:`file_lock` of ``<path>.lock`` beside it), the write is dol's
    :func:`~dol.atomic.atomic_write`, fsync'd and :data:`RECORD_PERMS` (as
    :func:`atomic_write_bytes` writes; dol's also retries a Windows reader holding the
    file), the format is ``indent=2`` as every record already is. The read is STRICT: only an absent file starts from
    ``default()``; a file that is not valid JSON raises
    :class:`dol.atomic.InvalidJSONError` (a ``ValueError``), because writing "default
    plus this change" over a record that could not be read destroys what it held. A
    change that changes nothing writes nothing — no file created, no mtime moved.

    Do the slow work (copy, probe, hash) OUTSIDE, then call this: the lock is held
    only for the read, the change and the write. ``path``'s folder must exist.
    """
    from functools import partial

    from dol.atomic import atomic_write, update_json

    path = Path(path)
    if lock is None:
        lock = file_lock(path.with_name(path.name + LOCK_SUFFIX))
    return update_json(
        path,
        change,
        default=default,
        dumps=_record_dumps,
        lock=lock,
        warn_unlocked=False,  # file_lock warns, naming the lock
        write=partial(atomic_write, fsync=True, perms=RECORD_PERMS),
    )


#: The mode of every record :func:`update_json_record` writes: owner-only, as
#: :func:`atomic_write_bytes` (``mkstemp``) always made them.
RECORD_PERMS = 0o600


def _record_dumps(record) -> str:
    """A record's on-disk form — and what "it changed" is measured on."""
    return json.dumps(record, indent=2)


def read_json_dict(path) -> "dict | None":
    """The JSON object at ``path``, or ``None`` when it is absent, unreadable or not an
    object — the read side of :func:`atomic_write_text` for a record a reader may
    find missing."""
    try:
        data = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def init_footage_project(
    root: Path,
    *,
    project_id: str,
    title: str = "",
    canvas: str = DEFAULT_CANVAS_NAME,
    media_catalog=None,
    email: str = "",
) -> MusicVideoFootageProject:
    """A footage project rooted at ``root``, writing its manifest if there is none yet.

    The one place a footage manifest is born, for both the MCP workspace (below) and a
    host-placed :class:`muvid.Project` (whose footage lives at ``<project>/footage``).
    Idempotent: an existing manifest is left exactly as it is.
    """
    root = Path(root)
    if not (root / "manifest.json").exists():
        root.mkdir(parents=True, exist_ok=True)
        canvas_name = canvas if canvas in CANVASES else DEFAULT_CANVAS_NAME
        atomic_write_text(
            root / "manifest.json",
            json.dumps(
                {
                    "title": title or project_id,
                    "canvas": canvas_name,
                    "created": time.time(),
                },
                indent=2,
            ),
        )
    return MusicVideoFootageProject(
        email, project_id, root, media_catalog=media_catalog
    )


@dataclass(frozen=True)
class FootageWorkspace:
    """A caller's private music-video area, addressed by ``email``."""

    email: str
    root: Path

    @classmethod
    def for_email(cls, email: str, *, root: Path | None = None) -> "FootageWorkspace":
        return cls(email=canonical_email(email), root=root or data_root())

    @property
    def projects_dir(self) -> Path:
        return caller_bucket(self.root / "music_video" / "projects", self.email)

    def project_root(self, project_id: str) -> Path:
        return self.projects_dir / safe_component(project_id, label="project_id")

    def create_project(
        self, project_id: str, *, title: str = "", canvas: str = DEFAULT_CANVAS_NAME
    ) -> MusicVideoFootageProject:
        root = self.project_root(project_id)
        if root.exists():
            raise FileExistsError(
                f"project {project_id!r} already exists for {self.email}"
            )
        return init_footage_project(
            root, project_id=project_id, title=title, canvas=canvas, email=self.email
        )

    def open_project(self, project_id: str) -> MusicVideoFootageProject:
        root = self.project_root(project_id)
        if not (root / "manifest.json").exists():
            raise FileNotFoundError(f"no project {project_id!r} for {self.email}")
        return MusicVideoFootageProject(self.email, project_id, root)

    def list_projects(self) -> list[dict]:
        pdir = self.projects_dir
        if not pdir.exists():
            return []
        rows = []
        for child in pdir.iterdir():
            spec = child / "manifest.json"
            if not (child.is_dir() and spec.exists()):
                continue
            try:
                manifest = json.loads(spec.read_text())
                if not isinstance(manifest, dict):
                    manifest = {}
            except (OSError, ValueError):
                manifest = {}
            try:
                mtime = spec.stat().st_mtime
            except OSError:
                continue  # vanished mid-scan
            # `modified`/`created` stay on the row: every consumer used to
            # re-guess an order this method had already computed and popped
            # (the delivery seam's ProjectLister sorts a cross-genre union).
            rows.append(
                {
                    "project_id": child.name,
                    "title": manifest.get("title") or child.name,
                    "created": manifest.get("created"),
                    "modified": mtime,
                }
            )
        rows.sort(key=lambda r: r["modified"], reverse=True)
        return rows
