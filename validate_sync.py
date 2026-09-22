#!/usr/bin/env python3
"""Measure automatic synchronization against a known-good Hebrew SRT."""

from __future__ import annotations

import argparse
import re
from collections import defaultdict
from pathlib import Path
from statistics import median

from srt_io import Cue, load_srt
from sync_align import normalize_text, synchronize


def _comparison_errors(synchronized: list[Cue], ground_truth: list[Cue]) -> list[int]:
    truth_by_text: dict[str, list[Cue]] = defaultdict(list)
    for cue in ground_truth:
        truth_by_text[normalize_text(cue.text)].append(cue)
    return sorted(
        abs(cue.start_ms - truth_by_text[normalize_text(cue.text)][0].start_ms)
        for cue in synchronized
        if len(truth_by_text[normalize_text(cue.text)]) == 1
    )


def _one_line(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("unsynced_hebrew", type=Path)
    parser.add_argument("english", type=Path)
    parser.add_argument("ground_truth_hebrew", type=Path)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--pairs", type=int, default=30)
    args = parser.parse_args()

    source = load_srt(args.unsynced_hebrew)
    english = load_srt(args.english)
    truth = load_srt(args.ground_truth_hebrew)
    synchronized, model = synchronize(source, english)
    errors = _comparison_errors(synchronized, truth)
    if not errors:
        raise RuntimeError("No unique Hebrew cues could be compared with ground truth")
    p95 = errors[min(len(errors) - 1, int(len(errors) * 0.95))]
    print(
        f"anchors={len(model.anchors)} scale={model.scale:.8f} "
        f"offset={model.offset_ms / 1000:+.3f}s "
        f"uncertainty=±{model.offset_error_ms:.0f}ms "
        f"residual_median={model.median_residual_ms:.0f}ms "
        f"residual_p95={model.p95_residual_ms:.0f}ms "
        f"truth_median={median(errors):.0f}ms truth_p95={p95}ms "
        f"truth_max={max(errors)}ms compared={len(errors)}"
    )

    if args.report:
        anchors = list(model.anchors)
        count = min(args.pairs, len(anchors))
        positions = sorted(
            {round(i * (len(anchors) - 1) / max(1, count - 1)) for i in range(count)}
        )
        lines = [
            "# Proposed Hebrew ↔ English anchor pairs",
            "",
            (
                f"Model: scale={model.scale:.8f}, "
                f"offset={model.offset_ms / 1000:+.3f}s, "
                f"anchors={len(anchors)}"
            ),
            "",
            f"Ground-truth error: median={median(errors):.0f}ms, p95={p95}ms",
            "",
        ]
        for number, position in enumerate(positions, 1):
            match = anchors[position]
            hebrew = source[match.hebrew_index]
            target = english[match.english_index]
            lines.extend(
                [
                    f"## Pair {number} — score {match.score:.0f}",
                    f"- HE ({hebrew.start_ms / 1000:.3f}s): {_one_line(hebrew.text)}",
                    f"- NLLB: {_one_line(match.translation)}",
                    f"- EN ({target.start_ms / 1000:.3f}s): {_one_line(target.text)}",
                    "- Correct: [ ] yes  [ ] no",
                    "",
                ]
            )
        args.report.write_text("\n".join(lines), encoding="utf-8")


if __name__ == "__main__":
    main()
