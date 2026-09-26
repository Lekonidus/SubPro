#!/usr/bin/env python3
"""Rename .srt files to match video filenames (by episode number, else name order)."""

from __future__ import annotations

import argparse
import re
from pathlib import Path

VIDEO_EXTENSIONS = (
    ".m4v",
    ".mkv",
    ".mp4",
    ".avi",
    ".mov",
    ".wmv",
    ".flv",
    ".webm",
    ".mpeg",
    ".mpg",
)


def collect_videos(folder: Path) -> list[Path]:
    return sorted(
        f
        for f in folder.iterdir()
        if f.is_file() and f.suffix.lower() in VIDEO_EXTENSIONS
    )


def collect_subtitles(folder: Path) -> list[Path]:
    return sorted(
        f for f in folder.iterdir() if f.is_file() and f.suffix.lower() == ".srt"
    )


_EPISODE = re.compile(r"(?i)s(\d{1,2})[ ._-]*e(\d{1,3})|\b(\d{1,2})x(\d{2,3})\b")


def episode_key(path: Path) -> tuple[int, int] | None:
    """Season and episode from names like S01E02, s1.e2 or 1x02."""
    match = _EPISODE.search(path.stem)
    if not match:
        return None
    season, episode = (match[1], match[2]) if match[1] else (match[3], match[4])
    return int(season), int(episode)


def natural_key(path: Path) -> list[int | str]:
    """Sort 'Episode 2' before 'Episode 10', ignoring case."""
    return [
        int(part) if part.isdigit() else part.lower()
        for part in re.split(r"(\d+)", path.stem)
    ]


def pair_files(
    video_files: list[Path], subtitle_files: list[Path]
) -> list[tuple[Path, Path]]:
    """Pair each video with its subtitle.

    Uses season/episode numbers when every file has a distinct one, so differently
    named releases still line up; otherwise falls back to natural name order.
    """
    if len(video_files) != len(subtitle_files):
        raise ValueError(
            f"Found {len(video_files)} video file(s) but "
            f"{len(subtitle_files)} subtitle file(s)"
        )
    videos = {episode_key(video): video for video in video_files}
    subtitles = {episode_key(sub): sub for sub in subtitle_files}
    if (
        None not in videos
        and None not in subtitles
        and len(videos) == len(video_files)
        and len(subtitles) == len(subtitle_files)
    ):
        if videos.keys() != subtitles.keys():

            def names(keys: set) -> str:
                return ", ".join(f"S{s:02d}E{e:02d}" for s, e in sorted(keys))

            raise ValueError(
                "Episode numbers don't match: videos without a subtitle: "
                f"{names(videos.keys() - subtitles.keys())}; subtitles without "
                f"a video: {names(subtitles.keys() - videos.keys())}"
            )
        return [(videos[key], subtitles[key]) for key in sorted(videos)]
    return list(
        zip(
            sorted(video_files, key=natural_key),
            sorted(subtitle_files, key=natural_key),
        )
    )


def plan_renames(
    pairs: list[tuple[Path, Path]], subtitle_folder: Path
) -> list[tuple[Path, Path]]:
    """Map (video, subtitle) pairs to renames, refusing any that would overwrite.

    Path.rename silently replaces an existing target on Linux, so check every
    target up front and rename nothing if one would clobber another subtitle.
    """
    renames = [(sub, subtitle_folder / f"{video.stem}.srt") for video, sub in pairs]
    targets = [target.name for _, target in renames]
    duplicates = sorted({name for name in targets if targets.count(name) > 1})
    if duplicates:
        raise ValueError(
            "Several videos would share the subtitle name: " + ", ".join(duplicates)
        )
    conflicts = [
        target.name
        for sub, target in renames
        if sub.name != target.name and target.exists()
    ]
    if conflicts:
        raise ValueError(
            "Renaming would overwrite existing file(s): " + ", ".join(conflicts)
        )
    return renames


def rename_subtitles(video_folder: Path, subtitle_folder: Path) -> None:
    video_folder = video_folder.expanduser().resolve()
    subtitle_folder = subtitle_folder.expanduser().resolve()

    print(f"Using video folder: {video_folder}")
    print(f"Using subtitle folder: {subtitle_folder}")

    video_files = collect_videos(video_folder)
    subtitle_files = collect_subtitles(subtitle_folder)

    print(
        f"\nFound {len(video_files)} video file(s) and {len(subtitle_files)} subtitle file(s)."
    )

    try:
        renames = plan_renames(pair_files(video_files, subtitle_files), subtitle_folder)
    except ValueError as error:
        print(f"❌ Error: {error}")
        print("Aborting rename operation.")
        return

    for sub, new_path in renames:
        print(f"Renaming '{sub.name}' → '{new_path.name}'")
        try:
            if sub.name != new_path.name:
                sub.rename(new_path)
        except OSError as error:
            print(f"⚠️ Error renaming '{sub.name}': {error}")

    print("\n✅ Renaming complete.")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Rename subtitle files to match video filenames."
    )
    parser.add_argument(
        "video_folder",
        type=Path,
        nargs="?",
        help="Folder containing video files",
    )
    parser.add_argument(
        "subtitle_folder",
        type=Path,
        nargs="?",
        help="Folder containing .srt files",
    )
    args = parser.parse_args()

    video_folder = args.video_folder
    subtitle_folder = args.subtitle_folder

    if video_folder is None:
        video_folder = Path(input("Video folder path: ").strip())
    if subtitle_folder is None:
        subtitle_folder = Path(input("Subtitle folder path: ").strip())

    if not video_folder.expanduser().is_dir():
        print(f"❌ Video folder does not exist: {video_folder}")
        return
    if not subtitle_folder.expanduser().is_dir():
        print(f"❌ Subtitle folder does not exist: {subtitle_folder}")
        return

    rename_subtitles(video_folder, subtitle_folder)


if __name__ == "__main__":
    main()
