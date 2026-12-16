"""The media file types a footage project may store, by extension: one list.

A stored file's extension steers which demuxer ffmpeg picks, and a caller chooses
it (a link's path, an uploaded file's name). A ``.m3u8`` is read as an HLS playlist,
which opens the local files and URLs it names, so a caller who could pick that
extension could make a render read another project's media or fetch around the SSRF
guard. Every place that names a stored or fetched media file keeps an extension
only when it is in :data:`MEDIA_SUFFIXES` (``service._ext_of``,
``workspace._safe_ext``, the MCP transport's ``_url_ext``). Stdlib only: the
workspace imports it.
"""

from __future__ import annotations

__all__ = ["STILL_SUFFIXES", "AUDIO_SUFFIXES", "VIDEO_SUFFIXES", "MEDIA_SUFFIXES"]

#: The file types taken as a photo rather than a video (lower-case, with the dot).
STILL_SUFFIXES = (
    ".jpg",
    ".jpeg",
    ".png",
    ".webp",
    ".bmp",
    ".tif",
    ".tiff",
    ".heic",
    ".heif",
)
#: The file types a song may be stored as (lower-case, with the dot).
AUDIO_SUFFIXES = (
    ".mp3",
    ".wav",
    ".m4a",
    ".aac",
    ".flac",
    ".ogg",
    ".oga",
    ".opus",
    ".aif",
    ".aiff",
    ".wma",
    ".mka",
)
#: The file types a video may be stored as (lower-case, with the dot).
VIDEO_SUFFIXES = (
    ".mp4",
    ".mov",
    ".m4v",
    ".webm",
    ".avi",
    ".mkv",
    ".mpg",
    ".mpeg",
    ".3gp",
    ".mts",
    ".m2ts",
    ".ts",
)
#: Every extension a fetched or uploaded media file may keep (see the module
#: docstring); outside it, the next candidate (or none) is used instead.
MEDIA_SUFFIXES = frozenset(AUDIO_SUFFIXES + VIDEO_SUFFIXES + STILL_SUFFIXES)
