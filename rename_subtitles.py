#!/usr/bin/env python3
"""Rename .srt files to match video filenames (by episode number, else name order)."""

from __future__ import annotations

import argparse
import re
import unicodedata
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


def _names(paths: list[Path]) -> str:
    return ", ".join(path.name for path in paths)


def _show_name(path: Path) -> str:
    """Latin letters and digits before the episode number.

    The.Office.S01E02 → theoffice; Shōgun (2024) - S01E03 → shogun2024. A name in
    another script (a Hebrew title) gives "", which means "can't tell".
    """
    match = _EPISODE.search(path.stem)
    prefix = path.stem[: match.start()] if match else path.stem
    plain = unicodedata.normalize("NFKD", prefix.lower())
    if any(
        char.isalpha() and not char.isascii()
        for char in plain
        if not unicodedata.combining(char)
    ):
        return ""
    return "".join(char for char in plain if char.isascii() and char.isalnum())


def same_show(video: Path, subtitle: Path) -> bool:
    """False only when both names are readable and neither contains the other.

    A bare "S01E02.srt" carries no name, and "Office" vs "The.Office.US" are the
    same show written shorter or longer.
    """
    a, b = _show_name(video), _show_name(subtitle)
    return not a or not b or a in b or b in a


def pair_files(
    video_files: list[Path], subtitle_files: list[Path]
) -> list[tuple[Path, Path]]:
    """Pair each subtitle with its video.

    When every video has its own season/episode number and the subtitles use
    episode numbers too, pair strictly by number: differently named releases
    still line up, and either side may be a subset (a season pack against the
    episodes downloaded so far, or a re-run for a few episodes); whatever has
    no partner is left out. Otherwise fall back to natural name order, which
    needs exactly one subtitle per video.
    """
    videos = {episode_key(video): video for video in video_files}
    keyed = [sub for sub in subtitle_files if episode_key(sub) is not None]
    if keyed and None not in videos and len(videos) == len(video_files):
        # Mixing numbered and unnumbered subtitles, or two subtitles for one
        # episode, has no safe pairing; name order would attach wrong files.
        unnumbered = [sub for sub in subtitle_files if episode_key(sub) is None]
        if unnumbered:
            raise ValueError("No season/episode number in: " + _names(unnumbered))
        by_key: dict[tuple[int, int], list[Path]] = {}
        for sub in subtitle_files:
            by_key.setdefault(episode_key(sub), []).append(sub)
        duplicates = [subs for subs in by_key.values() if len(subs) > 1]
        if duplicates:
            raise ValueError(
                "Several subtitles for one episode: "
                + "; ".join(_names(subs) for subs in duplicates)
            )
        # Subtitles for episodes not downloaded yet (a season pack) wait for them.
        return [
            (videos[key], by_key[key][0]) for key in sorted(by_key) if key in videos
        ]
    if len(video_files) != len(subtitle_files):
        raise ValueError(
            f"Found {len(video_files)} video file(s) but "
            f"{len(subtitle_files)} subtitle file(s)"
        )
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
        pairs = pair_files(video_files, subtitle_files)
        renames = plan_renames(pairs, subtitle_folder)
    except ValueError as error:
        print(f"❌ Error: {error}")
        print("Aborting rename operation.")
        return

    partial = len(pairs) != len(video_files) or len(pairs) != len(subtitle_files)
    for video, sub in pairs:
        if partial and not same_show(video, sub):
            print(f"⚠️ Show name differs: '{sub.name}' → '{video.name}'")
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
