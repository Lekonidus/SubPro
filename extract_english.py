"""Select and extract an English SRT stream from a video."""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

TEXT_SUBTITLE_CODECS = {
    "ass",
    "jacosub",
    "microdvd",
    "mov_text",
    "mpl2",
    "pjs",
    "realtext",
    "sami",
    "ssa",
    "subrip",
    "subviewer",
    "subviewer1",
    "text",
    "webvtt",
}


@dataclass(frozen=True, slots=True)
class SubtitleTrack:
    stream_index: int
    language: str
    title: str
    codec: str


class SubtitleExtractionError(RuntimeError):
    pass


def _require(program: str) -> str:
    path = shutil.which(program)
    if not path:
        raise SubtitleExtractionError(f"Required program '{program}' was not found")
    return path


def list_subtitle_tracks(video: str | Path) -> list[SubtitleTrack]:
    command = [
        _require("ffprobe"),
        "-v",
        "error",
        "-select_streams",
        "s",
        "-show_entries",
        "stream=index,codec_name:stream_tags=language,title",
        "-of",
        "json",
        str(video),
    ]
    result = subprocess.run(command, capture_output=True, text=True, check=True)
    tracks = []
    for stream in json.loads(result.stdout).get("streams", []):
        tags = stream.get("tags", {})
        tracks.append(
            SubtitleTrack(
                stream_index=int(stream["index"]),
                language=tags.get("language", "").lower(),
                title=tags.get("title", ""),
                codec=stream.get("codec_name", ""),
            )
        )
    return tracks


def choose_english_track(tracks: list[SubtitleTrack]) -> SubtitleTrack:
    english = [
        track
        for track in tracks
        if track.language.split("-")[0] in {"eng", "en", "english"}
        or "english" in track.title.lower()
    ]
    if not english:
        raise SubtitleExtractionError("The video has no English subtitle stream")
    text_tracks = [track for track in english if track.codec in TEXT_SUBTITLE_CODECS]
    if not text_tracks:
        codecs = ", ".join(sorted({track.codec or "unknown" for track in english}))
        raise SubtitleExtractionError(
            "The video only has bitmap English subtitles "
            f"({codecs}); SubPro needs an embedded text subtitle track"
        )

    def rank(track: SubtitleTrack) -> tuple[int, int, int, int]:
        title = track.title.lower()
        return (
            0 if track.codec == "subrip" else 1,
            1 if "forced" in title else 0,
            0 if any(word in title for word in ("sdh", "full", "complete")) else 1,
            track.stream_index,
        )

    return min(text_tracks, key=rank)


def extract_english_srt(
    video: str | Path, output: str | Path | None = None
) -> tuple[Path, SubtitleTrack]:
    video = Path(video)
    track = choose_english_track(list_subtitle_tracks(video))
    if output is None:
        cache_dir = Path(tempfile.gettempdir()) / "subpro"
        cache_dir.mkdir(exist_ok=True)
        stat = video.stat()
        output = cache_dir / f"{video.stem}.{stat.st_size}.{stat.st_mtime_ns}.eng.srt"
    output = Path(output)
    if output.is_file() and output.stat().st_size:
        return output, track

    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_suffix(output.suffix + ".part")
    command = [
        _require("ffmpeg"),
        "-nostdin",
        "-v",
        "error",
        "-y",
        "-i",
        str(video),
        "-map",
        f"0:{track.stream_index}",
        "-c:s",
        "srt",
        "-f",
        "srt",
        str(temporary),
    ]
    try:
        subprocess.run(command, check=True)
        if not temporary.is_file() or temporary.stat().st_size == 0:
            raise SubtitleExtractionError("ffmpeg produced an empty subtitle file")
        temporary.replace(output)
    except subprocess.CalledProcessError as error:
        raise SubtitleExtractionError(
            f"ffmpeg could not extract English subtitles: {error}"
        ) from error
    finally:
        temporary.unlink(missing_ok=True)
    return output, track
