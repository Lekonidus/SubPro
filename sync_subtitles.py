#!/usr/bin/env python3
"""Synchronize a Hebrew SRT to an English track embedded in a video."""

from __future__ import annotations

import argparse
from pathlib import Path

from extract_english import extract_english_srt
from srt_io import load_srt, write_srt
from sync_align import SyncModel, synchronize


def sync_file(
    video: str | Path,
    hebrew_srt: str | Path,
    output: str | Path | None = None,
    english_srt: str | Path | None = None,
) -> SyncModel:
    hebrew_srt = Path(hebrew_srt)
    if english_srt is None:
        english_srt, _ = extract_english_srt(video)
    output = Path(output) if output else hebrew_srt
    synchronized, model = synchronize(load_srt(hebrew_srt), load_srt(english_srt))
    write_srt(output, synchronized)
    return model


def _format_ms(value: float) -> str:
    return f"{value / 1000:+.3f}s"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("video", type=Path)
    parser.add_argument("hebrew_srt", type=Path)
    parser.add_argument("--english-srt", type=Path)
    parser.add_argument(
        "--output", type=Path, help="Default: overwrite the input subtitle in place"
    )
    parser.add_argument("--report", type=int, default=0, metavar="COUNT")
    args = parser.parse_args()

    english_path = args.english_srt
    track = None
    if english_path is None:
        english_path, track = extract_english_srt(args.video)
    hebrew = load_srt(args.hebrew_srt)
    english = load_srt(english_path)
    synchronized, model = synchronize(hebrew, english)

    if args.report:
        anchors = list(model.anchors)
        count = min(args.report, len(anchors))
        picks = sorted(
            {round(i * (len(anchors) - 1) / max(1, count - 1)) for i in range(count)}
        )
        for number, position in enumerate(picks, 1):
            match = anchors[position]
            source = hebrew[match.hebrew_index]
            target = english[match.english_index]
            print(f"\n[{number}] score={match.score:.0f}")
            print(f"HE: {source.text.replace(chr(10), ' / ')}")
            print(f"Translation: {match.translation}")
            print(f"EN: {target.text.replace(chr(10), ' / ')}")
            print(
                f"Times: {_format_ms(source.start_ms)} -> {_format_ms(target.start_ms)}"
            )

    output = args.output or args.hebrew_srt
    write_srt(output, synchronized)
    track_name = f" ({track.title})" if track else ""
    print(
        f"\nSynced with {len(model.anchors)} anchors{track_name}: "
        f"scale={model.scale:.8f}, offset={_format_ms(model.offset_ms)}, "
        f"uncertainty=±{model.offset_error_ms:.0f}ms, "
        f"median residual={model.median_residual_ms:.0f}ms, "
        f"p95={model.p95_residual_ms:.0f}ms"
    )
    print(f"Wrote: {output}")


if __name__ == "__main__":
    main()
