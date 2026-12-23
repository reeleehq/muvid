"""Why each cut is where it is — the post-mortem of an edit, in plain words.

A person watching an edit asks "why did it cut THERE?", "why this clip?", "why is this
one slightly off the beat?". This module answers from the edit itself and the same
measurements the cutting used — the song's beat grid and sections, each video's picture
signal — so the answer is about the edit as it stands now (a cut a person changed is
explained as changed), and the screen, the assistant and a reader all get one record.

Each cut gets a few sentences in a fixed order — *where and on what* → *how the picture
changes* → *what picture and why that stretch* → *what is worth a look* — plus the
facts behind them (song times, the beat it lands on, the fade's real start) and
``flags`` for the ones worth a look: ``straddles_the_beat``, ``off_the_beat``,
``long_hold``, ``repeated_stretch``, ``only_weak_footage`` (a synced video whose sync
nobody can vouch for, shown because no other video covers that stretch in trustworthy
sync — the TRUST half of muvid#20's clause b; :func:`muvid.footage.edl.only_weak_footage`). Every clock time in a sentence is also listed in
``times`` with its second, so a screen can turn it into a link that seeks the player.

Plain nouns only (beat, bar, fade, picture, photo, clip); clock times, never floats.
The explanation says what the system did by default when that is the reason — the
post-mortem is only useful if it admits its defaults.

Pure: the measurements come in as arguments (:func:`explain`); the service builds
them (``service.explain_edit``).
"""

from __future__ import annotations

from typing import Any, Callable, Mapping, Optional, Sequence

import numpy as np

__all__ = ["explain", "clock", "FLAG_WORDS"]

#: A boundary within this of a beat is ON the beat (about a frame at 25 fps).
ON_BEAT_S = 0.04
#: A hold longer than this many bars, or seconds, is flagged.
LONG_HOLD_BARS, LONG_HOLD_S = 4, 8.0
#: A stretch of a clip shown again overlapping this much of an earlier showing.
REPEAT_FRACTION = 0.5
#: A beat "hit" by the picture: a change at least this many times the clip's typical.
HIT_FACTOR = 2.0
#: One section longer than this share of the song (or of one song of a joined song) is
#: the song heard as one long stretch: no shape found to pace the cuts by.
ONE_STRETCH_SHARE = 0.75
#: The edit's ``selection`` key saying each song of a joined song was cut on its own,
#: with its own style (muvid#136); absent, a joined song was cut as one.
SONG_BY_SONG = "song_by_song"
#: The edit's ``selection`` key holding the tempo(s) its style was picked from, one per
#: song cut on its own (muvid#442): the analysis can be measured differently later, and
#: the words must name the style the edit used.
STYLE_TEMPOS = "style_tempos"
#: ...and the style(s) it picked, in the same order: a recorded tempo is rounded, so at
#: the threshold it cannot say which style the unrounded one chose.
STYLES_PICKED = "styles_picked"
#: ...and whether its cuts were changed by hand since (kept on the edit's record).
RECUT_BY_HAND = "recut_by_hand"

#: What each flag says, for a chip.
FLAG_WORDS = {
    "straddles_the_beat": "starts before the beat",
    "off_the_beat": "not on a beat",
    "long_hold": "long hold",
    "repeated_stretch": "shown before",
    "only_weak_footage": "only weak footage here",
}

_ORDINAL = {1: "first", 2: "second", 3: "third", 4: "fourth", 5: "fifth", 6: "sixth"}
_MOVES = {
    "slow_push": "pushes in slowly toward its most detailed part",
    "slow_pull": "pulls back slowly from its most detailed part",
    "pan_left": "drifts slowly to the left",
    "pan_right": "drifts slowly to the right",
    "punch_in": "comes in close on its most detailed part",
}
_STYLE_WORDS = {
    "beat_cut": "hard cuts on the beat",
    "ballad_dissolve": "fades, for a slower song",
    "stop_motion": "quick flip-book holds",
}


def clock(t: float) -> str:
    """``72.41`` -> ``"1:12.4"`` — how a time is said.

    >>> clock(72.41), clock(5.0)
    ('1:12.4', '0:05.0')
    """
    m, sec = divmod(max(0.0, float(t)), 60.0)
    if round(sec, 1) >= 60.0:
        m, sec = m + 1, 0.0
    return f"{int(m)}:{sec:04.1f}"


def _span_words(seconds: float) -> str:
    """A length as a person says it.

    >>> _span_words(0.34), _span_words(0.68), _span_words(21.0)
    ('a third of a second', 'two-thirds of a second', '21 seconds')
    """
    s = float(seconds)
    for limit, words in (
        (0.2, "a fraction of a second"),
        (0.42, "a third of a second"),
        (0.58, "half a second"),
        (0.8, "two-thirds of a second"),
        (1.25, "about a second"),
    ):
        if s < limit:
            return words
    return f"{s:.0f} seconds" if s >= 3 else f"{s:.1f} seconds"


class _Grid:
    """The song's beats and bars, for naming a moment ("beat 3 of bar 34")."""

    def __init__(self, beats: Sequence[float], downbeats: Sequence[float]):
        self.beats = np.asarray(beats, dtype=float)
        self.downs = np.asarray(downbeats, dtype=float)

    def nearest(self, t: float) -> tuple[Optional[float], float]:
        if not self.beats.size:
            return None, float("inf")
        i = int(np.argmin(np.abs(self.beats - t)))
        return float(self.beats[i]), float(t - self.beats[i])

    def name(self, t: float) -> str:
        """The beat at ``t`` (which must be one), by bar."""
        if not self.downs.size:
            return "a beat"
        bar = int(np.searchsorted(self.downs, t + 1e-6))  # 1-based bar number
        if bar == 0:
            return "a beat before the first bar"
        start = self.downs[bar - 1]
        k = int(np.sum((self.beats >= start - 1e-6) & (self.beats < t - 1e-6))) + 1
        return (
            f"the {_ORDINAL.get(k, f'{k}th')} beat of bar {bar}"
            if k > 1
            else f"the first beat of bar {bar}"
        )

    def inner(self, a: float, b: float) -> np.ndarray:
        return self.beats[(self.beats > a + ON_BEAT_S) & (self.beats < b - ON_BEAT_S)]

    def bar_s(self) -> Optional[float]:
        return float(np.median(np.diff(self.downs))) if self.downs.size > 1 else None


def explain(
    entries: Sequence[Any],
    *,
    analysis: Any,
    song_duration: float,
    clips: Mapping[str, Mapping[str, Any]],
    alignments: Mapping[str, Any] = {},
    envelope_of: Callable[[str], Any] = lambda clip_id: None,
    selection: Mapping[str, Any] = {},
    grid_note: Optional[str] = None,
    window: Optional[tuple[float, float]] = None,
    scope: Optional[tuple[float, float]] = None,
) -> dict:
    """The post-mortem of an edit: ``{summary, times, cuts: [...]}``.

    ``entries`` are the edit's validated :class:`~muvid.footage.edl.EdlEntry` cuts;
    ``analysis`` the song's (extended) beat grid and sections; ``clips`` maps a clip
    id to ``{name, kind ('video'|'still'), role}``; ``alignments`` the clip
    placements (for synced cuts); ``envelope_of(clip_id)`` a video's picture signal
    (:class:`muvid.footage.music_cut.Envelope`) or ``None``; ``selection`` how the
    edit was made (``pace``, ``style``, ``strategy``, ``fallback`` / ``cause`` when
    the ``weighted`` strategy fell back, and ``recut_by_hand``). ``window`` (song seconds)
    keeps only the cuts that overlap it; the summary is of the whole edit — or of
    ``scope``, the part of the song a trimmed edit covers (its ``span``), so the
    black outside it is not counted as shots.
    """
    grid = _Grid(analysis.beats, analysis.downbeats)
    parts = tuple(getattr(analysis, "parts", ()) or ())
    bar_s = grid.bar_s()
    sections = list(getattr(analysis, "sections", ()) or ())
    section_starts = {round(s.start, 2): s.label for s in sections[1:]}
    shown: dict[str, list[tuple[float, float, float]]] = {}  # clip -> (from, to, at)
    cuts = []
    for i, e in enumerate(entries):
        cuts.append(
            _explain_cut(
                i,
                e,
                prev=entries[i - 1] if i else None,
                grid=grid,
                bar_s=bar_s,
                section_starts=section_starts,
                clips=clips,
                alignments=alignments,
                envelope_of=envelope_of,
                shown=shown,
            )
        )

    def within(cs, span):
        if span is None:
            return cs
        lo, hi = span
        return [c for c in cs if c["end_s"] > lo and c["start_s"] < hi]

    # one pace per song only where each song chose its own style: a joined song cut
    # as one (videos synced to it) took ONE style from the joint tempo
    tempos = selection.get(STYLE_TEMPOS)
    if not tempos:
        by_song = parts and selection.get(SONG_BY_SONG)
        tempos = (
            [x.tempo_bpm for x in parts]
            if by_song
            else [getattr(analysis, "tempo_bpm", None)]
        )
        by_hand = selection.get(RECUT_BY_HAND)  # fades added by hand prove nothing
        if not (by_song or by_hand or _style_shows(tempos[0], entries)):
            # saved before its tempo was recorded, and the song's pace may have been
            # measured (a joined song) or set (``set_beat_grid``) another way since: do
            # not name a style the cuts contradict
            tempos = [None]
    in_scope = within(cuts, scope)
    length = (scope[1] - scope[0]) if scope is not None else song_duration
    summary, summary_times = _summary(
        in_scope,
        sections,
        length,
        selection,
        grid_note,
        tempos,
        songs=[(x.start, x.end) for x in parts],
    )
    cuts = within(in_scope, window)
    return {"summary": summary, "times": summary_times, "cuts": cuts}


def _style_shows(tempo, entries) -> bool:
    """Whether the edit's cuts look like the style ``tempo`` would have picked: fades
    somewhere for a slow song, none for a faster one."""
    from muvid.footage.music_cut import SLOW_TEMPO_BPM

    if not tempo:
        return False
    fades = any(getattr(e, "transition", None) is not None for e in entries)
    return fades == (tempo < SLOW_TEMPO_BPM)


def _explain_cut(
    i, e, *, prev, grid, bar_s, section_starts, clips, alignments, envelope_of, shown
):
    from muvid.footage.edl import blend_lead, clip_in_of, clip_rate_of

    start, end = float(e.song_start), float(e.song_end)
    length = end - start
    row = clips.get(e.clip_id or "", {})
    name = row.get("name") or e.clip_id or ""
    kind = (
        "black"
        if not e.clip_id
        else ("photo" if row.get("kind") == "still" else "video")
    )
    times: list[dict] = []
    flags: list[str] = []
    said: list[str] = []

    def t(x: float) -> str:
        times.append({"label": clock(x), "s": round(float(x), 3)})
        return clock(x)

    # 1. where, and on what — and 2. how the picture changes
    beat, off = grid.nearest(start)
    synced = kind == "video" and getattr(e, "source_in", None) is None
    t_in = getattr(e, "transition", None)
    fade = t_in.duration_s if t_in is not None else 0.0
    lead = blend_lead(t_in) if t_in is not None else 0.0
    fade_start = start - lead
    section = section_starts.get(round(start, 2))
    where = f" — where the song's {section} starts" if section else ""
    if i == 0:
        said.append(f"The video opens at {t(start)}.")
    elif synced:
        # A synced cut sits where its strategy put it among the videos of the song;
        # whether that is on a beat is a fact, not a fault.
        on = (
            f" on {grid.name(beat)}"
            if beat is not None and abs(off) <= ON_BEAT_S
            else ""
        )
        how = f"A fade of about {_span_words(fade)} into" if fade > 0 else "A cut to"
        said.append(f"{how} another camera at {t(start)}{on}{where}.")
    elif fade > 0:
        fbeat, foff = grid.nearest(fade_start)
        if fbeat is not None and abs(foff) <= ON_BEAT_S:
            said.append(
                f"A fade of about {_span_words(fade)} starts on {grid.name(fbeat)} at {t(fade_start)}{where}, "
                f"so the new picture is fully in by {t(start + (fade - lead))}."
            )
        elif beat is not None and abs(off) <= ON_BEAT_S:
            flags.append("straddles_the_beat")
            said.append(
                f"This change is centred on {grid.name(beat)} at {t(start)}{where}: it is a fade of about "
                f"{_span_words(fade)}, so the picture starts changing {_span_words(lead)} before the beat "
                f"(at {t(fade_start)}) and finishes {_span_words(fade - lead)} after."
            )
        else:
            flags.append("off_the_beat")
            said.append(
                f"A fade of about {_span_words(fade)} starts at {t(fade_start)}, not on a beat{where}."
            )
    elif beat is not None and abs(off) <= ON_BEAT_S:
        said.append(f"A hard cut on {grid.name(beat)} at {t(start)}{where}.")
    else:
        flags.append("off_the_beat")
        near = (
            f" — the nearest beat is {_span_words(abs(off))} {'earlier' if off > 0 else 'later'}"
            if beat is not None and abs(off) < 2.0
            else " — there is no beat near it"
        )
        said.append(f"A hard cut at {t(start)}, not on a beat{near}.")

    # 3. what picture, and why that stretch
    from_s, rate = None, getattr(e, "rate", 1.0)
    if kind == "black":
        said.append("Nothing was there to show, so the screen is black.")
    elif kind == "photo":
        move = _MOVES.get(
            (getattr(e, "look_spec", None) or {}).get("name", ""), "is held"
        )
        said.append(f"The photo {name} {move}.")
    elif getattr(e, "source_in", None) is None:
        a = alignments.get(e.clip_id)
        if a is not None:
            from_s = clip_in_of(e, a)  # through the placement's clock (muvid#18)
            rate = clip_rate_of(e, a)
        said.append(
            f"{name or 'This video'} plays where it was filmed: its own sound has the song in it here."
            if name
            else "A video that is no longer in the project."
        )
    else:
        from_s = float(e.source_in) + getattr(e, "slip_s", 0.0)
        # a part somebody picked has no rationale of the cutter's to give (muvid#342),
        # and neither has one the cutter did not choose (a swap, a saved edit, an
        # editor move: muvid#357); only the cutter's own pick is explained by beats
        if getattr(e, "source_in_by_hand", False):
            why = ", the part you chose"
        elif getattr(e, "source_in_by_cutter", False):
            why = _why_stretch(e, grid, envelope_of, from_s)
        else:
            why = ""

        said.append(f"It shows {name} from {clock(from_s)} into the clip{why}.")
    if from_s is not None and kind == "video":
        to_s = from_s + length * rate
        for a0, a1, at in shown.get(e.clip_id, []):
            overlap = max(0.0, min(to_s, a1) - max(from_s, a0))
            if overlap > REPEAT_FRACTION * max(1e-6, to_s - from_s):
                flags.append("repeated_stretch")
                said.append(f"Most of this stretch was already shown at {t(at)}.")
                break
        shown.setdefault(e.clip_id, []).append((from_s, to_s, start))

    # 4. what is worth a look
    if synced and e.clip_id in alignments:
        weak = _only_weak_footage(e, clips=clips, alignments=alignments)
        if weak:
            flags.append("only_weak_footage")
            where = " and ".join(
                "this part of the song"
                if _is_whole(w, start, end)
                else f"the song from {t(w.song_start)} to {t(w.song_end)}"
                for w in weak
            )
            why = " and ".join(dict.fromkeys(_weak_words(w) for w in weak))
            said.append(
                f"No other video covers {where} in sync muvid trusts, so this one is "
                f"shown there, though {why}."
            )
    long_limit = max(LONG_HOLD_S, (bar_s or 0.0) * LONG_HOLD_BARS)
    if kind != "black" and length > long_limit:
        flags.append("long_hold")
        said.append(
            f"It holds for {_span_words(length)}, much longer than most shots here."
        )

    return {
        "index": i,
        "start_s": round(start, 3),
        "end_s": round(end, 3),
        "clip_id": e.clip_id or None,
        "free": getattr(e, "source_in", None) is not None,
        "picture": {
            "kind": kind,
            "name": name or None,
            "from_s": None if from_s is None else round(from_s, 3),
        },
        "transition": (
            {
                "kind": "fade",
                "length_s": round(fade, 3),
                "starts_s": round(fade_start, 3),
                "ends_s": round(start + fade - lead, 3),
            }
            if fade > 0
            else {"kind": "cut"}
        ),
        "on_beat_s": None if beat is None else round(beat, 3),
        "off_beat_ms": None if beat is None else int(round(off * 1000)),
        "flags": flags,
        "text": " ".join(said),
        "times": times,
    }


def _only_weak_footage(e, *, clips, alignments):
    """:func:`muvid.footage.edl.only_weak_footage` against every other SYNCED clip."""
    from muvid.footage.edl import only_weak_footage

    others = [
        b
        for cid, b in alignments.items()
        if cid in clips and (clips[cid].get("role") or "synced") == "synced"
    ]
    return only_weak_footage(e, alignments[e.clip_id], others)


def _is_whole(w, start: float, end: float) -> bool:
    return abs(w.song_start - start) < 1e-3 and abs(w.song_end - end) < 1e-3


#: How a failed trust measure reads.
_MEASURE_WORDS = {
    "support": "support {v:.2f}: too little of it agreed on where it goes",
    "margin": "margin {v:.2f}: another place in the song fits it about as well",
    "confidence": "confidence {v:.2f}: the match is faint",
}


def _weak_words(w) -> str:
    """Why one weak stretch is weak, in plain words."""
    from muvid.footage.edl import UNVOUCHED_STRETCH

    if w.why != UNVOUCHED_STRETCH:
        return "its sound could not be heard matching the song there"
    failed = [(k, v) for k, v in w.measure.items() if k != "threshold"]
    detail = (
        f" ({_MEASURE_WORDS[failed[0][0]].format(v=failed[0][1])})"
        if failed and failed[0][1] is not None
        else ""
    )
    return f"muvid couldn't tell where this video belongs in the song{detail}"


def _why_stretch(e, grid, envelope_of, from_s: float) -> str:
    """Why this stretch of the video: its picture changes on the beats inside the cut."""
    env = envelope_of(e.clip_id)
    inner = grid.inner(float(e.song_start), float(e.song_end))
    if env is None or getattr(env, "hits", None) is None or not np.size(env.hits):
        return ", chosen to vary the pictures"
    if not inner.size:
        return ", a short stretch between two beats"
    hits = np.nan_to_num(np.asarray(env.hits, dtype=float))
    typical = float(np.mean(hits)) + 1e-9
    k = 0
    for b in inner:
        j = int(
            round((from_s + (b - e.song_start) * getattr(e, "rate", 1.0)) / env.hop_s)
        )
        lo, hi = max(0, j - 1), min(hits.size, j + 2)
        if hi > lo and float(np.max(hits[lo:hi])) >= HIT_FACTOR * typical:
            k += 1
    m = int(inner.size)
    if k == 0:
        return f", though its picture does not change sharply on any of the {m} beats inside this cut"
    return f", chosen because its picture changes on {k} of the {m} beat{'s' if m > 1 else ''} inside this cut"


def _paces_said(tempos, styles=()) -> str:
    """Why the song's style was picked, from its pace — one clause per song of a
    joined song, each of which picked its own.

    >>> _paces_said([72.0])
    'The song is about 72 beats a minute, so Reelee picked fades, for a slower song.'
    >>> _paces_said([72.0, 150.0])  # doctest: +NORMALIZE_WHITESPACE
    'Song 1 is about 72 beats a minute, so Reelee picked fades, for a slower song;
    song 2 is about 150 beats a minute, so Reelee picked hard cuts on the beat.'
    """
    from muvid.footage.music_cut import SLOW_TEMPO_BPM

    def because(tempo, style):
        slow = style == "ballad_dissolve" if style else tempo < SLOW_TEMPO_BPM
        picked = "fades, for a slower song" if slow else "hard cuts on the beat"
        return f"is about {round(tempo)} beats a minute, so Reelee picked {picked}"

    styles = list(styles) if len(styles) == len(tempos) else [None] * len(tempos)
    if len(tempos) == 1:
        return f"The song {because(tempos[0], styles[0])}."
    said = "; ".join(
        f"song {i} {because(x, s)}" for i, (x, s) in enumerate(zip(tempos, styles), 1)
    )
    return said[0].upper() + said[1:] + "."


def _summary(cuts, sections, song_duration, selection, grid_note, tempos, *, songs=()):
    """The edit in a few sentences. ``songs`` are the ``(start, end)`` of each song of a
    joined song (``()`` for one song): its shape is judged song by song."""

    times: list[dict] = []

    def t(x):
        times.append({"label": clock(x), "s": round(float(x), 3)})
        return clock(x)

    shown = [c for c in cuts if c["picture"]["kind"] != "black"]
    n = len(cuts)
    fades = sum(1 for c in cuts if c["transition"]["kind"] == "fade")
    straddle = sum(1 for c in cuts if "straddles_the_beat" in c["flags"])
    off = sum(1 for c in cuts if "off_the_beat" in c["flags"])
    said = [
        f"{n} shots over the {clock(song_duration)} song: {fades} fades and {n - fades} hard cuts."
    ]
    if straddle:
        said.append(
            f"{straddle} of the fades are centred on their beat, so the picture starts changing a little before it — "
            "choose fades that start on the beat, or hard cuts, to put every change on the beat."
        )
    if off:
        said.append(f"{off} change{'s are' if off > 1 else ' is'} not on a beat.")
    elif not straddle and any(c.get("free") for c in cuts):
        said.append("Every change to the music starts on a beat.")
    weak = [c for c in cuts if "only_weak_footage" in c["flags"]]
    if weak:
        at = ", ".join(t(c["start_s"]) for c in weak)
        said.append(
            f"{len(weak)} shot{'s' if len(weak) > 1 else ''} (at {at}) "
            f"{'show' if len(weak) > 1 else 'shows'} footage muvid can't vouch is in sync, "
            "because no other video covers that part of the song — check "
            f"{'those' if len(weak) > 1 else 'it'} first."
        )
    fallback = selection.get("fallback")
    if fallback and selection.get("strategy") == "weighted":
        # what `select_score.selection_notice` recorded: the score-driven cut could not
        # run, so the edit is not the one the scores chose (muvid#184), said in words
        # rather than internal ids (muvid#207)
        # the words live beside their sources (muvid#217): the causes with the DP
        # that emits them, the strategy's title on the strategy registry
        from muvid.footage.select_score import FALLBACK_CAUSES
        from muvid.footage.strategy import strategy_title

        cause = FALLBACK_CAUSES.get(selection.get("cause") or "", "")
        said.append(
            "The videos could not be chosen by their scores"
            + (f" ({cause})" if cause else "")
            + f", so the simpler rule “{strategy_title(fallback)}” chose them "
            "instead — these cuts do not follow the scores."
        )
    elif selection.get("cause") == "dwell_relaxed":
        from muvid.footage.select_score import RUN_CAUSES

        words = RUN_CAUSES["dwell_relaxed"]
        said.append(words[0].upper() + words[1:] + ".")
    style = selection.get("style") or ""
    pace = selection.get("pace") or ""
    chose = []
    if style:
        chose.append({"cuts": "hard cuts", "fades": "fades"}.get(style, style))
    if pace:
        chose.append({"driving": "lively"}.get(pace, pace) + " pace")
    if selection.get("cut_on") == "accents":
        chose.append("cuts on the song's strongest hits")
    if chose:
        said.append(f"You chose {' and '.join(chose)}.")
    elif all(tempos) and selection.get("strategy") and any(c.get("free") for c in cuts):
        said.append(_paces_said(tempos, selection.get(STYLES_PICKED) or ()))
    eps = 1e-6
    stretches = (
        [
            (
                f"Song {i}",
                [x for x in sections if a - eps <= x.start and x.end <= b + eps],
                b - a,
            )
            for i, (a, b) in enumerate(songs, 1)
        ]
        if songs
        else [("The song", sections, song_duration)]
    )
    for who, secs, length in stretches:
        if not secs:
            continue
        big = max(secs, key=lambda s: s.end - s.start)
        if (big.end - big.start) > ONE_STRETCH_SHARE * length:
            said.append(
                f"{who} was heard as one long stretch from {t(big.start)} to {t(big.end)}, so the pace hardly "
                "changes — when the song's shape is found better, quiet parts will get fewer cuts and loud parts more."
            )
    if grid_note:
        said.append(grid_note[0].upper() + grid_note[1:] + ".")
    if shown:
        longest = max(shown, key=lambda c: c["end_s"] - c["start_s"])
        said.append(
            f"The longest shot holds {_span_words(longest['end_s'] - longest['start_s'])}, from {t(longest['start_s'])}."
        )
    return " ".join(said), times
