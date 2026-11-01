#!/usr/bin/env python3
"""Convert .srt subtitle files to UTF-8."""

from __future__ import annotations

import argparse
from pathlib import Path

from srt_io import convert_to_utf8 as _convert


def convert_to_utf8(file_path: Path) -> None:
    try:
        detected = _convert(file_path)
    except (OSError, UnicodeError) as error:
        print(f"✗ Failed to convert '{file_path}': {error}")
        return
    if detected is None:
        print(f"✓ '{file_path}' is already in UTF-8.")
    elif detected.backup:
        print(
            f"⚠ Converted '{file_path}' from {detected.encoding} to UTF-8; the "
            f"original is kept as '{detected.backup.name}'."
        )
    else:
        print(f"→ Converted '{file_path}' from {detected.encoding} to UTF-8.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Convert .srt files to UTF-8.")
    parser.add_argument(
        "path",
        type=Path,
        help="Path to a .srt file or a directory containing .srt files",
    )
    args = parser.parse_args()
    path: Path = args.path.expanduser().resolve()

    if path.is_file() and path.suffix.lower() == ".srt":
        convert_to_utf8(path)
    elif path.is_dir():
        srt_files = sorted(path.glob("*.srt")) + sorted(path.glob("*.SRT"))
        # Deduplicate case-insensitive matches on case-sensitive filesystems
        seen: set[Path] = set()
        for srt in srt_files:
            resolved = srt.resolve()
            if resolved in seen:
                continue
            seen.add(resolved)
            convert_to_utf8(srt)
        if not seen:
            print(f"No .srt files found in '{path}'.")
    else:
        print("Invalid path. Please provide a .srt file or a directory.")


if __name__ == "__main__":
    main()
