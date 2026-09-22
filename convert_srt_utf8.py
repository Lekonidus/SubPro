#!/usr/bin/env python3
"""Convert .srt subtitle files to UTF-8."""

from __future__ import annotations

import argparse
from pathlib import Path

import chardet

UTF8_ALIASES = {"utf-8", "utf8", "ascii"}


def detect_encoding(file_path: Path) -> str | None:
    raw_data = file_path.read_bytes()
    result = chardet.detect(raw_data)
    encoding = result.get("encoding")
    return encoding.lower() if encoding else None


def convert_to_utf8(file_path: Path) -> None:
    detected = detect_encoding(file_path)

    if detected in UTF8_ALIASES:
        print(f"✓ '{file_path}' is already in UTF-8.")
        return

    if not detected:
        print(f"✗ Could not detect encoding for '{file_path}'.")
        return

    try:
        content = file_path.read_text(encoding=detected)
        file_path.write_text(content, encoding="utf-8")
        print(f"→ Converted '{file_path}' from {detected} to UTF-8.")
    except (OSError, UnicodeError) as error:
        print(f"✗ Failed to convert '{file_path}': {error}")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Convert .srt files to UTF-8 using chardet."
    )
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
