#!/usr/bin/env python3
"""Rename .srt files to match video filenames (sorted order)."""

from __future__ import annotations

import argparse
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

    if len(video_files) != len(subtitle_files):
        print(
            "❌ Error: Number of video files does not match number of subtitle files."
        )
        print("Aborting rename operation.")
        return

    for video, sub in zip(video_files, subtitle_files):
        new_name = video.stem + ".srt"
        new_path = subtitle_folder / new_name

        print(f"Renaming '{sub.name}' → '{new_name}'")
        try:
            if sub.name != new_name:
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
