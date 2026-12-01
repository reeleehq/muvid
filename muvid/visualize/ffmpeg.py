"""Low-level ffmpeg/ffprobe primitives shared across :mod:`muvid.visualize`.

Thin, dependency-free wrappers around the ``ffmpeg``/``ffprobe`` binaries that
``muvid.visualize`` assumes on the PATH: running a command with a readable
error, probing duration and streams, checking that an optional filter was
compiled in, decoding raw PCM for an analysis pass, and measuring loudness
(EBU R128) for two-pass normalization.

Nothing here knows about music or a destination platform — it is the shared
substrate under :mod:`muvid.visualize.canvas`, :mod:`muvid.visualize.visuals`,
:mod:`muvid.visualize.reactive`, and :mod:`muvid.visualize.video`.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import threading
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Iterator

# The AAC priming compensation (muvid#379, #385) lives in the stdlib-only `muvid.aac`
# so a module can import it without loading muvid.visualize; re-exported here beside
# the other ffmpeg primitives every renderer already imports.
from muvid.aac import AAC_PRIMING_SAMPLES, AAC_SAMPLE_RATE, aac_priming_filter  # noqa: F401

PathLike = str | Path

#: Env var bounding a single ffmpeg invocation's wall-clock (seconds). Unset =
#: no timeout (the historical behaviour). A long-running host (the reelee MCP
#: connector renders synchronously over HTTP) sets this so an oversized or
#: adversarial input can't pin a worker indefinitely — a belt-and-braces bound
#: on top of the caller's own input-duration cap.
FFMPEG_TIMEOUT_ENV_VAR = "MUVID_FFMPEG_TIMEOUT_S"


#: Env vars naming the binaries (muvid#380). Unset = the ``ffmpeg`` / ``ffprobe`` on PATH,
#: so nothing changes. A seam rather than a PATH edit because the HDR-capable ffmpeg a
#: machine already holds (imageio-ffmpeg's bundled one) is often not the one every OTHER
#: tool in the process should start using.
FFMPEG_ENV_VAR = "MUVID_FFMPEG"
FFPROBE_ENV_VAR = "MUVID_FFPROBE"
_BINARY_ENV_VARS = {"ffmpeg": FFMPEG_ENV_VAR, "ffprobe": FFPROBE_ENV_VAR}


def binary(tool: str = "ffmpeg") -> str:
    """The command that runs ``tool`` (``"ffmpeg"`` or ``"ffprobe"``): its env override
    (:data:`FFMPEG_ENV_VAR`, :data:`FFPROBE_ENV_VAR`), else the bare name on PATH."""
    return os.environ.get(_BINARY_ENV_VARS.get(tool, ""), "").strip() or tool


def _ffmpeg_timeout() -> float | None:
    """The per-invocation ffmpeg timeout from ``$MUVID_FFMPEG_TIMEOUT_S`` (or ``None``)."""
    raw = os.environ.get(FFMPEG_TIMEOUT_ENV_VAR)
    if not raw:
        return None
    try:
        value = float(raw)
    except ValueError:
        return None
    return value if value > 0 else None


#: Loudness targets, in the units EBU R128 / ffmpeg ``loudnorm`` uses.
#: The defaults match what YouTube normalizes playback to, so a track mastered
#: here is neither turned down nor left quiet relative to the rest of a playlist.
DEFAULT_LOUDNESS_I = -14.0  # integrated loudness, LUFS
DEFAULT_LOUDNESS_TP = -1.0  # true peak, dBTP
DEFAULT_LOUDNESS_LRA = 11.0  # loudness range, LU


class FfmpegError(RuntimeError):
    """An ffmpeg/ffprobe invocation failed, or a needed tool/filter is absent."""


@dataclass(frozen=True)
class Loudness:
    """An EBU R128 loudness target, plus the measurement of a specific track.

    ``measured`` is the ``loudnorm`` analysis pass output (``None`` until
    :func:`measure_loudness` has run). Carrying both lets :meth:`filter_spec`
    emit the accurate two-pass filter when a measurement exists and fall back
    to the (less accurate) single-pass form when it does not.
    """

    integrated: float = DEFAULT_LOUDNESS_I
    true_peak: float = DEFAULT_LOUDNESS_TP
    lra: float = DEFAULT_LOUDNESS_LRA
    measured: dict | None = None

    def filter_spec(self) -> str:
        """The ``loudnorm`` filter string for this target."""
        base = f"loudnorm=I={self.integrated}:TP={self.true_peak}:LRA={self.lra}"
        if not self.measured:
            return base
        m = self.measured
        return (
            f"{base}"
            f":measured_I={m['input_i']}"
            f":measured_TP={m['input_tp']}"
            f":measured_LRA={m['input_lra']}"
            f":measured_thresh={m['input_thresh']}"
            f":offset={m['target_offset']}"
            ":linear=true:print_format=summary"
        )


def require_ffmpeg(*tools: str) -> None:
    """Raise a helpful :class:`FfmpegError` if any of ``tools`` is not on PATH.

    Args:
        *tools: Binaries to require (defaults to ``ffmpeg`` and ``ffprobe``).

    Raises:
        FfmpegError: With per-platform install instructions.
    """
    missing = [
        binary(t)
        for t in (tools or ("ffmpeg", "ffprobe"))
        if shutil.which(binary(t)) is None
    ]
    if missing:
        raise FfmpegError(
            f"{', '.join(missing)} not found on PATH. muvid's media rendering needs "
            "ffmpeg (which ships ffprobe); to use one that is not on PATH set "
            f"{FFMPEG_ENV_VAR} / {FFPROBE_ENV_VAR}. Install it with:\n"
            "  macOS:          brew install ffmpeg\n"
            "  Debian/Ubuntu:  sudo apt-get install ffmpeg\n"
            "  Windows:        winget install ffmpeg\n"
            "See https://ffmpeg.org/download.html"
        )


def _run_bounded(cmd: list[str], *, text: bool = True) -> subprocess.CompletedProcess:
    """Run an ffmpeg/ffprobe ``cmd`` (capturing output), bounded by the timeout.

    EVERY ffmpeg/ffprobe spawn that may decode caller-supplied media goes through here,
    so ``$MUVID_FFMPEG_TIMEOUT_S`` bounds them all consistently: a metadata-spoofing or
    decode-bomb input can't pin a worker past the timeout on the synchronous render path
    (the loudnorm analysis pass and ffprobe are full/partial decodes, not just the mux).

    Args:
        cmd: The full command line.
        text: Decode the captured output as text. Pass ``False`` when ffmpeg is
            piping raw samples rather than a report (see :func:`decode_pcm`) —
            decoding PCM as text would corrupt it.
    """
    try:
        return subprocess.run(
            cmd, capture_output=True, text=text, timeout=_ffmpeg_timeout()
        )
    except subprocess.TimeoutExpired as e:
        raise FfmpegError(
            f"{cmd[0]} timed out after {e.timeout:g}s "
            f"(bound by ${FFMPEG_TIMEOUT_ENV_VAR}).\n\ncommand: {shlex.join(cmd)}"
        ) from e


def run_ffmpeg(
    args: list[str], *, overwrite: bool = True
) -> subprocess.CompletedProcess:
    """Run ``ffmpeg`` with ``args``, raising a readable error on failure.

    Args:
        args: Arguments after the global flags (inputs, filters, output).
        overwrite: Pass ``-y`` (overwrite the output without prompting).

    Returns:
        The completed process.

    Raises:
        FfmpegError: ffmpeg exited non-zero; the message carries the tail of
            stderr and the full command, which is what you actually need to
            debug a filtergraph.
    """
    require_ffmpeg("ffmpeg")
    cmd = [binary("ffmpeg"), "-hide_banner", "-loglevel", "error"]
    if overwrite:
        cmd.append("-y")
    cmd += [str(a) for a in args]
    proc = _run_bounded(cmd)
    if proc.returncode != 0:
        tail = "\n".join((proc.stderr or "").strip().splitlines()[-15:])
        raise FfmpegError(
            f"ffmpeg exited {proc.returncode}.\n\n{tail}\n\ncommand: {shlex.join(cmd)}"
        )
    return proc


def probe(media: PathLike) -> dict:
    """Return ``ffprobe``'s ``format`` + ``streams`` JSON for ``media``."""
    require_ffmpeg("ffprobe")
    proc = _run_bounded(
        [
            binary("ffprobe"),
            "-v",
            "error",
            "-show_format",
            "-show_streams",
            "-of",
            "json",
            str(media),
        ]
    )
    if proc.returncode != 0:
        raise FfmpegError(f"ffprobe could not read {media!s}: {proc.stderr.strip()}")
    return json.loads(proc.stdout)


def media_duration(media: PathLike) -> float:
    """Duration of ``media`` in seconds.

    Falls back to the longest stream duration when the container has none.

    Raises:
        FfmpegError: The duration could not be determined.
    """
    info = probe(media)
    duration = info.get("format", {}).get("duration")
    if duration is None:
        durations = [
            float(s["duration"]) for s in info.get("streams", []) if s.get("duration")
        ]
        duration = max(durations) if durations else None
    if duration is None:
        raise FfmpegError(f"Could not determine the duration of {media!s}.")
    return float(duration)


def picture_duration(media: PathLike) -> "float | None":
    """Duration of ``media``'s first VIDEO stream in seconds, or ``None`` when none can
    be told.

    Not :func:`media_duration`: that is the container's, normally its longest stream,
    and a phone video's audio track is often shorter or longer than its picture. A cut
    that reads only the picture (``-an``) is bounded by this one (muvid#322). Matroska
    and WebM give a stream no ``duration`` of its own, so the stream's ``DURATION`` tag
    (``HH:MM:SS.ffffff``) and then ``nb_frames / r_frame_rate`` stand in; cover art
    (``attached_pic``) is not a picture track."""
    streams = probe(media).get("streams", [])
    video = next(
        (
            s
            for s in streams
            if s.get("codec_type") == "video"
            and not s.get("disposition", {}).get("attached_pic")
        ),
        None,
    )
    return None if video is None else _stream_seconds(video)


def _stream_seconds(stream: dict) -> "float | None":
    """A stream's length in seconds from whichever field this container fills in."""
    try:
        if stream.get("duration"):
            return float(stream["duration"])
        tag = (stream.get("tags") or {}).get("DURATION")
        if tag:
            h, m, sec = tag.split(":")
            return int(h) * 3600 + int(m) * 60 + float(sec)
        num, _, den = str(stream.get("r_frame_rate", "")).partition("/")
        if stream.get("nb_frames") and float(num) > 0:
            return int(stream["nb_frames"]) * float(den or 1) / float(num)
    except (TypeError, ValueError, ZeroDivisionError):
        pass
    return None


#: Sample format the raw-PCM decode emits: little-endian 32-bit float, which is
#: exactly ``numpy.float32``'s memory layout, so an analysis pass can read the
#: bytes straight into an array with no conversion step.
PCM_SAMPLE_FORMAT = "f32le"


def decode_pcm(audio: PathLike, *, sample_rate: int, channels: int = 1) -> bytes:
    """Decode ``audio`` to raw :data:`PCM_SAMPLE_FORMAT` samples on stdout.

    Analysis passes (loudness envelopes, onset detection) want *samples*, not a
    container. This is the single place muvid turns a media file into raw PCM,
    so ``$MUVID_FFMPEG_TIMEOUT_S`` bounds that decode like every other one.

    Args:
        audio: The media file to decode.
        sample_rate: Resample to this rate. Analysis rarely needs full quality,
            and a low rate keeps a long track's decode cheap.
        channels: Downmix to this many channels (1 = mono).

    Returns:
        The raw PCM bytes — empty when ffmpeg could not decode ``audio``.
        Returning empty rather than raising lets a caller treat "no usable
        audio" as "no effect" (see :func:`muvid.visualize.reactive.flash_filter`).
    """
    require_ffmpeg("ffmpeg")
    proc = _run_bounded(
        [
            binary("ffmpeg"),
            "-v",
            "error",
            "-i",
            str(audio),
            "-ac",
            str(channels),
            "-ar",
            str(sample_rate),
            "-f",
            PCM_SAMPLE_FORMAT,
            "-",
        ],
        text=False,
    )
    return proc.stdout or b""


#: Seconds of raw PCM each chunk of :func:`stream_pcm` holds.
PCM_STREAM_CHUNK_S = 10.0
#: How much of a failed decode's stderr an error quotes.
_STDERR_TAIL_BYTES = 2000


def stream_pcm(
    audio: PathLike,
    *,
    sample_rate: int,
    channels: int,
    chunk_s: float = PCM_STREAM_CHUNK_S,
) -> Iterator[bytes]:
    """Decode ``audio`` to raw :data:`PCM_SAMPLE_FORMAT` samples, yielded ``chunk_s`` at
    a time — :func:`decode_pcm`'s streaming twin, for a pass that must not hold a whole
    track (a loudness meter, muvid#219).

    Bounded by ``$MUVID_FFMPEG_TIMEOUT_S`` like every other decode (:func:`_run_bounded`):
    the whole decode, not each read — a watchdog kills ffmpeg when it runs out, and the
    generator raises :class:`FfmpegError`. A failed decode raises too, with ffmpeg's
    message; unlike :func:`decode_pcm` there is no "no effect" to fall back on. Closing
    the generator early stops ffmpeg.
    """
    require_ffmpeg("ffmpeg")
    cmd = [
        binary("ffmpeg"), "-v", "error", "-nostdin", "-i", str(audio),
        "-ac", str(channels), "-ar", str(sample_rate), "-f", PCM_SAMPLE_FORMAT, "-",
    ]  # fmt: skip
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    stderr = bytearray()

    def drain() -> None:  # a full stderr pipe would stall ffmpeg, and the read with it
        for line in proc.stderr:
            stderr.extend(line)
            del stderr[:-_STDERR_TAIL_BYTES]

    timeout = _ffmpeg_timeout()
    timed_out = threading.Event()
    watchdog = threading.Timer(timeout, lambda: (timed_out.set(), proc.kill()))
    reader = threading.Thread(target=drain, daemon=True)
    reader.start()
    if timeout:
        watchdog.start()
    frame = channels * 4
    step = max(1, int(chunk_s * sample_rate)) * frame
    try:
        while data := proc.stdout.read(step):
            usable = len(data) - len(data) % frame  # a decode killed mid-sample
            if usable:
                yield data[:usable]
        returncode = proc.wait()
    finally:
        watchdog.cancel()
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        reader.join(timeout=5)
    if timed_out.is_set() and returncode != 0:  # fired after a clean finish: no
        raise FfmpegError(
            f"ffmpeg timed out after {timeout:g}s decoding {audio!s} "
            f"(bound by ${FFMPEG_TIMEOUT_ENV_VAR}).\n\ncommand: {shlex.join(cmd)}"
        )
    if returncode != 0:
        raise FfmpegError(
            f"ffmpeg could not decode {audio!s} (exit {returncode}).\n"
            f"{stderr.decode(errors='replace').strip()}"
        )


@lru_cache(maxsize=8)
def filters_of(ffmpeg: str) -> frozenset[str]:
    """The filter names the ``ffmpeg`` binary has (cached per binary, so an env override
    is read for what it is and never answered with another build's filters)."""
    proc = _run_bounded([ffmpeg, "-hide_banner", "-filters"])
    names = set()
    for line in proc.stdout.splitlines():
        parts = line.split()
        # Lines look like: " T.. showcqt   A->V   Convert input audio to a CQT..."
        if len(parts) >= 2 and not line.startswith("Filters:"):
            names.add(parts[1])
    return frozenset(names)


def _available_filters() -> frozenset[str]:
    require_ffmpeg("ffmpeg")
    return filters_of(binary("ffmpeg"))


def find_ffmpeg_with(*filters: str) -> str | None:
    """An ffmpeg on this machine that has every one of ``filters``, else ``None``.

    Looks only where an ffmpeg is already installed for another reason —
    ``imageio-ffmpeg``'s bundled binary — and never imports it eagerly (it is in no
    extra of muvid's). Used to turn "this ffmpeg lacks zscale" into "this one has it".
    """
    try:
        from imageio_ffmpeg import get_ffmpeg_exe

        exe = get_ffmpeg_exe()
        have = filters_of(exe)
    except Exception:  # noqa: BLE001 — a probe: absent or broken means "none found"
        return None
    return exe if all(f in have for f in filters) else None


def has_filter(name: str) -> bool:
    """Whether this ffmpeg build has the ``name`` filter compiled in."""
    return name in _available_filters()


def require_filter(name: str, *, needed_for: str) -> None:
    """Raise unless this ffmpeg build has the ``name`` filter.

    Filters like ``drawtext`` (libfreetype) and ``showcqt`` (libfftw/avfilter
    extras) are build-time options, so a working ffmpeg is not enough — the
    specific filter has to be there.

    Raises:
        FfmpegError: Naming the filter, the feature that needs it, and the fix.
    """
    if not has_filter(name):
        raise FfmpegError(
            f"This ffmpeg build has no {name!r} filter, which {needed_for} needs. "
            "Install a full-featured build. Debian/Ubuntu: 'sudo apt-get install "
            "ffmpeg' (its package pulls in libass and libfreetype). macOS: Homebrew "
            "slimmed 'ffmpeg' in Jan 2026 — it no longer has libass or drawtext; "
            "use 'brew install ffmpeg-full' (keg-only: prepend "
            "/opt/homebrew/opt/ffmpeg-full/bin to PATH) or 'ffmpeg@6'. "
            "Run 'ffmpeg -filters' to see what your build supports."
        )


def apply_loudness(audio: PathLike, loudness: Loudness, out: PathLike) -> Path:
    """Write ``audio`` brought to ``loudness`` (loudnorm pass 2) as a wav at ``out``.

    A step of its own, never a link in a render's filtergraph: ``loudnorm`` emits
    its output late, and a render whose picture ends (``trim``, ``-frames:v``,
    ``-t``) stopped the graph before that tail was flushed, so a normalized song
    lost its last 65-130 ms (muvid#393). Run alone, it flushes at its own EOF and
    the song is whole. 32-bit float, so nothing is clipped or requantized on the
    way to the AAC encoder; at :data:`AAC_SAMPLE_RATE`, because ``loudnorm``
    otherwise hands on its internal 192 kHz; stereo, which is what the delivery
    encode downmixes to after the loudness pass anyway.
    """
    out = Path(out)
    run_ffmpeg(
        [
            "-i",
            str(audio),
            "-map",
            "0:a:0",
            "-af",
            loudness.filter_spec(),
            "-ar",
            str(AAC_SAMPLE_RATE),
            # stereo now, as the encode will be anyway: a 5.1 source kept its six
            # float channels, about 1 GB for 15 minutes (muvid#393's review)
            "-ac",
            "2",
            "-c:a",
            "pcm_f32le",
            str(out),
        ]
    )
    return out


def measure_loudness(audio: PathLike, target: Loudness | None = None) -> Loudness:
    """Analyse ``audio`` (loudnorm pass 1) and return ``target`` with the result.

    Two-pass ``loudnorm`` is the only accurate way to hit a loudness target:
    pass 1 measures the program loudness, pass 2 applies a *linear* gain from
    that measurement. Single-pass loudnorm is a dynamic normalizer and will
    both miss the target and squash the dynamics of music.

    Args:
        audio: The audio (or video) file to measure.
        target: The loudness target; a default one is used when omitted.

    Returns:
        A new :class:`Loudness` with ``measured`` populated.
    """
    target = target or Loudness()
    require_ffmpeg("ffmpeg")
    proc = _run_bounded(
        [
            binary("ffmpeg"),
            "-hide_banner",
            "-i",
            str(audio),
            "-af",
            f"loudnorm=I={target.integrated}:TP={target.true_peak}"
            f":LRA={target.lra}:print_format=json",
            "-f",
            "null",
            "-",
        ]
    )
    measured = _last_json_object(proc.stderr or "")
    if measured is None:
        raise FfmpegError(
            f"Could not measure the loudness of {audio!s}.\n"
            f"{(proc.stderr or '').strip()[-500:]}"
        )
    return Loudness(
        integrated=target.integrated,
        true_peak=target.true_peak,
        lra=target.lra,
        measured=measured,
    )


def _last_json_object(text: str) -> dict | None:
    """Extract the last ``{...}`` block from ffmpeg's stderr (loudnorm's report)."""
    start = text.rfind("{")
    end = text.rfind("}")
    if start == -1 or end == -1 or end < start:
        return None
    try:
        return json.loads(text[start : end + 1])
    except json.JSONDecodeError:
        return None
