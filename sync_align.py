"""Cross-language subtitle alignment and linear timing correction."""

from __future__ import annotations

import hashlib
import json
import os
import random
import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from statistics import median, stdev

from rapidfuzz.fuzz import token_set_ratio

from local_nllb import BACKEND_ID, translate_hebrew_local
from srt_io import Cue


class SyncError(RuntimeError):
    """The subtitles can't be placed reliably; callers leave the file untouched."""


# HTML-style tags plus ASS override codes like {\an8} that ffmpeg keeps in SRT.
_TAG = re.compile(r"<[^>]*>|\{[^}]*\}")
_BRACKETED = re.compile(r"\[[^\]]*]|\([^)]*\)")
_WORDS = re.compile(r"[^\w']+", re.UNICODE)


@dataclass(frozen=True, slots=True)
class Match:
    hebrew_index: int
    english_index: int
    score: float
    translation: str


def _clock(ms: int) -> str:
    return f"{ms // 60_000}:{ms // 1000 % 60:02d}"


@dataclass(frozen=True, slots=True)
class Segment:
    """A stretch of the subtitle whose matches agree on a shift of their own.

    That is what a release with a longer or shorter opening, or one scene more or
    less, looks like: its lines still match, but miss the main fit by one amount.
    """

    start_ms: int  # Hebrew times of the first and last agreeing match
    end_ms: int
    shift_ms: float  # on top of the main fit
    matches: int

    def describe(self) -> str:
        return (
            f"lines {_clock(self.start_ms)}-{_clock(self.end_ms)} moved "
            f"{self.shift_ms / 1000:+.1f}s more than the rest ({self.matches} "
            "matches agree; probably a different cut of the video)"
        )


@dataclass(frozen=True, slots=True)
class SyncModel:
    scale: float
    offset_ms: float
    anchors: tuple[Match, ...]
    median_residual_ms: float
    p95_residual_ms: float
    offset_error_ms: float
    segments: tuple[Segment, ...] = ()
    # Hebrew start times of lines between a segment and the nearest main-fit
    # anchor. No match ties them to either side (a translator credit, a scene
    # this video lacks, or a line the alignment left out), so they keep the main
    # fit, and may belong to the moved stretch instead.
    unsure_ms: tuple[int, ...] = ()

    def notes(self) -> list[str]:
        """What a person should check by eye; empty for an ordinary sync."""
        notes = [segment.describe() for segment in self.segments]
        if times := self.unsure_ms:
            notes.append(
                f"{len(times)} line(s) at {_clock(min(times))}-{_clock(max(times))}, "
                "between a moved stretch and the rest, match neither; they keep "
                "the main shift"
            )
        return notes

    def place(self, cue: Cue) -> Cue:
        extra = next(
            (
                s.shift_ms
                for s in self.segments
                if s.start_ms <= cue.start_ms <= s.end_ms
            ),
            0.0,
        )
        return cue.shifted(self.scale, self.offset_ms + extra)


# Independently authored subtitles place cue boundaries a few hundred milliseconds
# apart even when perfectly in sync, so accuracy comes from averaging many anchors
# rather than from any single one being exact.
SAMPLED_TRANSLATION_COUNT = 220
MAX_ANCHOR_SPREAD_MS = 900.0
MAX_OFFSET_ERROR_MS = 120.0
# A release with an extra or missing scene still matches its lines, but they all
# miss the fitted shift by about the same amount. Random mismatches miss by
# scattered amounts, and lines with no English counterpart (a foreign-language
# scene) produce no match at all, so neither looks like this. Such a stretch gets
# its own shift (a Segment) instead of being placed by the main fit.
MIN_CUT_MATCHES = 4
MIN_CUT_SHIFT_MS = 5000.0
MAX_CUT_STRAYS = 1
# Sampling sees one line in every len(dialogue)/220, so a short stretch would hold
# too few sampled matches to count, and its edges would fall between samples.
# After the sampled fit, every line near a match that misses it by
# MIN_CUT_SHIFT_MS or more, and near either end of the file (where releases
# differ most: openings, logos, credits), is translated too, in DENSE_SAMPLE_GAPS
# sampling gaps on each side.
DENSE_SAMPLE_GAPS = 2


def normalize_text(text: str) -> str:
    text = _TAG.sub(" ", text)
    text = _BRACKETED.sub(" ", text)
    return " ".join(_WORDS.sub(" ", text).lower().split())


def is_dialogue(cue: Cue) -> bool:
    cleaned = normalize_text(cue.text)
    if not cleaned:
        return False
    original = _TAG.sub("", cue.text).strip()
    return not re.fullmatch(r"[\s♪♫#*~\-–—.]+", original)


def _translation_cache_path(texts: list[str]) -> Path:
    payload = BACKEND_ID + "\0" + "\0".join(texts)
    digest = hashlib.sha256(payload.encode()).hexdigest()[:24]
    cache = Path.home() / ".cache" / "subpro"
    cache.mkdir(parents=True, exist_ok=True)
    return cache / f"he-en-{digest}.json"


def sample_indices(count: int, limit: int | None) -> list[int]:
    """Pick evenly spread positions so anchors still cover the whole runtime."""
    if limit is None or count <= limit:
        return list(range(count))
    return sorted({round(i * (count - 1) / (limit - 1)) for i in range(limit)})


def translate_hebrew(texts: list[str]) -> list[str]:
    """Translate locally with NLLB and cache the result for repeatable sync runs."""
    cache_path = _translation_cache_path(texts)
    try:
        cached = json.loads(cache_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):  # missing, or truncated by an interrupted run
        cached = None
    if isinstance(cached, list) and len(cached) == len(texts):
        return [str(item) for item in cached]

    translated = translate_hebrew_local(texts)
    # Write then rename so an interrupted run can't leave a half-written cache.
    temporary = cache_path.with_name(f"{cache_path.name}.{os.getpid()}.tmp")
    temporary.write_text(
        json.dumps(translated, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    temporary.replace(cache_path)
    return translated


def sample_texts(
    hebrew: list[Cue], max_translations: int | None = SAMPLED_TRANSLATION_COUNT
) -> tuple[list[int], list[str]]:
    """The Hebrew cues align_cues translates, and the text it sends the translator.

    Translating these ahead of time fills the cache align_cues then reads.
    """
    dialogue = [i for i, cue in enumerate(hebrew) if is_dialogue(cue)]
    sampled = [dialogue[p] for p in sample_indices(len(dialogue), max_translations)]
    return sampled, [normalize_text(hebrew[i].text) for i in sampled]


def align_cues(
    hebrew: list[Cue],
    english: list[Cue],
    translator: Callable[[list[str]], list[str]] = translate_hebrew,
    max_translations: int | None = SAMPLED_TRANSLATION_COUNT,
    indices: list[int] | None = None,
) -> list[Match]:
    """Globally align translated Hebrew with English, allowing unmatched cues.

    Aligns the spread sample, or exactly the Hebrew cues in `indices` (ascending).
    """
    english_dialogue = [(i, cue) for i, cue in enumerate(english) if is_dialogue(cue)]
    if indices is None:
        sampled, texts = sample_texts(hebrew, max_translations)
    else:
        sampled = indices
        texts = [normalize_text(hebrew[i].text) for i in indices]
    translations = translator(texts)
    normalized_translations = [normalize_text(text) for text in translations]
    normalized_english = [normalize_text(cue.text) for _, cue in english_dialogue]
    n, m = len(sampled), len(english_dialogue)
    gap = -9.0

    previous = [j * gap for j in range(m + 1)]
    directions = [bytearray(m + 1) for _ in range(n + 1)]
    for j in range(1, m + 1):
        directions[0][j] = 2

    for i in range(1, n + 1):
        current = [i * gap] + [0.0] * m
        directions[i][0] = 1
        translated = normalized_translations[i - 1]
        for j in range(1, m + 1):
            similarity = token_set_ratio(translated, normalized_english[j - 1])
            diagonal = previous[j - 1] + similarity - 50.0
            up = previous[j] + gap
            left = current[j - 1] + gap
            best = max(diagonal, up, left)
            current[j] = best
            directions[i][j] = 0 if best == diagonal else (1 if best == up else 2)
        previous = current

    matches: list[Match] = []
    i, j = n, m
    while i and j:
        direction = directions[i][j]
        if direction == 0:
            score = float(
                token_set_ratio(
                    normalized_translations[i - 1], normalized_english[j - 1]
                )
            )
            if score >= 55:
                matches.append(
                    Match(
                        hebrew_index=sampled[i - 1],
                        english_index=english_dialogue[j - 1][0],
                        score=score,
                        translation=translations[i - 1],
                    )
                )
            i -= 1
            j -= 1
        elif direction == 1:
            i -= 1
        else:
            j -= 1
    matches.reverse()
    return matches


def _linear_fit(points: list[tuple[float, float]]) -> tuple[float, float]:
    mean_x = sum(x for x, _ in points) / len(points)
    mean_y = sum(y for _, y in points) / len(points)
    denominator = sum((x - mean_x) ** 2 for x, _ in points)
    if denominator == 0:
        return 1.0, mean_y - mean_x
    scale = sum((x - mean_x) * (y - mean_y) for x, y in points) / denominator
    return scale, mean_y - scale * mean_x


def fit_timing_model(
    hebrew: list[Cue],
    english: list[Cue],
    matches: list[Match],
    tolerance_ms: int = 1600,
) -> SyncModel:
    if len(matches) < 8:
        raise SyncError(f"Too few reliable subtitle matches ({len(matches)}; need 8)")
    points = [
        (
            float(hebrew[match.hebrew_index].start_ms),
            float(english[match.english_index].start_ms),
        )
        for match in matches
    ]
    rng = random.Random(0)
    best: list[int] = []
    for _ in range(min(2000, len(points) * 20)):
        first, second = rng.sample(range(len(points)), 2)
        x1, y1 = points[first]
        x2, y2 = points[second]
        if abs(x2 - x1) < 60_000:
            continue
        scale = (y2 - y1) / (x2 - x1)
        if not 0.90 <= scale <= 1.10:
            continue
        offset = y1 - scale * x1
        inliers = [
            i
            for i, (x, y) in enumerate(points)
            if abs(y - (scale * x + offset)) <= tolerance_ms
        ]
        if len(inliers) > len(best):
            best = inliers
    if len(best) < 8:
        raise SyncError("Could not find a consistent timing transform")

    # Tighten the inlier set around the transform, scaled to how precisely this pair
    # of subtitle files agrees, so both same-source and independently authored
    # subtitles keep their genuine anchors.
    for _ in range(4):
        scale, offset = _linear_fit([points[i] for i in best])
        signed = [points[i][1] - (scale * points[i][0] + offset) for i in best]
        centre = median(signed)
        spread = 1.4826 * median([abs(value - centre) for value in signed])
        limit = max(250.0, min(float(tolerance_ms), 3.0 * spread))
        refined = [
            i
            for i, (x, y) in enumerate(points)
            if abs(y - (scale * x + offset)) <= limit
        ]
        if len(refined) < 8 or refined == best:
            break
        best = refined
    scale, offset = _linear_fit([points[i] for i in best])
    segments, segment_points = _off_segments(
        points, set(best), scale, offset, tolerance_ms
    )
    duration = max(cue.start_ms for cue in hebrew)
    # A different opening is placed by its segment, so it counts as covered.
    anchor_times = [points[i][0] for i in (*best, *segment_points)]
    if min(anchor_times) > duration * 0.25 or max(anchor_times) < duration * 0.75:
        raise SyncError("Reliable anchors do not cover both the start and end")

    residuals = sorted(
        abs(points[i][1] - (scale * points[i][0] + offset)) for i in best
    )
    median_residual = median(residuals)
    p95_residual = residuals[min(len(residuals) - 1, int(len(residuals) * 0.95))]
    offset_error = (
        stdev(residuals) / len(residuals) ** 0.5 if len(residuals) > 1 else residuals[0]
    )
    if median_residual > MAX_ANCHOR_SPREAD_MS:
        raise SyncError(
            "Subtitle matches do not follow one consistent timing shift "
            f"(median disagreement={median_residual:.0f}ms)"
        )
    if offset_error > MAX_OFFSET_ERROR_MS:
        raise SyncError(
            "Not enough agreeing anchors to place the subtitles precisely "
            f"(timing uncertainty={offset_error:.0f}ms from {len(residuals)} anchors)"
        )
    anchors = tuple(matches[i] for i in best)
    return SyncModel(
        scale=scale,
        offset_ms=offset,
        anchors=anchors,
        median_residual_ms=median_residual,
        p95_residual_ms=p95_residual,
        offset_error_ms=offset_error,
        segments=segments,
    )


def _off_segments(
    points: list[tuple[float, float]],
    inliers: set[int],
    scale: float,
    offset: float,
    tolerance_ms: int,
) -> tuple[tuple[Segment, ...], list[int]]:
    """Runs of matches that agree on a shift far from the fitted one.

    A run may step over MAX_CUT_STRAYS consecutive matches that don't agree: the
    global alignment sometimes pairs a short line ("Yes.") with a neighbouring
    cue, and one such mis-pair must not split a different cut into pieces too
    short to count. Returns the segments and the indices of their agreeing points.
    """
    residuals = [y - (scale * x + offset) for x, y in points]

    def far(index: int) -> bool:
        return index not in inliers and abs(residuals[index]) >= MIN_CUT_SHIFT_MS

    segments: list[Segment] = []
    members: list[int] = []
    start = 0
    while start < len(points):
        if not far(start):
            start += 1
            continue
        run, strays, index = [start], 0, start + 1
        while index < len(points) and strays <= MAX_CUT_STRAYS:
            shift = median(residuals[i] for i in run)
            if far(index) and abs(residuals[index] - shift) <= tolerance_ms:
                run.append(index)
                strays = 0
            else:
                strays += 1
            index += 1
        if len(run) < MIN_CUT_MATCHES:
            start += 1
            continue
        segments.append(
            Segment(
                start_ms=round(points[run[0]][0]),
                end_ms=round(points[run[-1]][0]),
                shift_ms=median(residuals[i] for i in run),
                matches=len(run),
            )
        )
        members.extend(run)
        start = run[-1] + 1  # the strays after it may start the next run
    return tuple(segments), members


def _dense_indices(
    hebrew: list[Cue], english: list[Cue], matches: list[Match], model: SyncModel
) -> list[int]:
    """Every dialogue line near a far-off sampled match or an end of the file.

    Empty when every line was already translated.
    """
    dialogue = [i for i, cue in enumerate(hebrew) if is_dialogue(cue)]
    if len(dialogue) <= SAMPLED_TRANSLATION_COUNT:
        return []
    reach = DENSE_SAMPLE_GAPS * -(
        -(len(dialogue) - 1) // (SAMPLED_TRANSLATION_COUNT - 1)
    )
    position = {cue: p for p, cue in enumerate(dialogue)}
    centres = [0, len(dialogue) - 1] + [
        position[match.hebrew_index]
        for match in matches
        if abs(
            english[match.english_index].start_ms
            - (model.scale * hebrew[match.hebrew_index].start_ms + model.offset_ms)
        )
        >= MIN_CUT_SHIFT_MS
    ]
    return sorted(
        {
            dialogue[p]
            for centre in centres
            for p in range(
                max(0, centre - reach), min(len(dialogue), centre + reach + 1)
            )
        }
    )


def _unsure_lines(hebrew: list[Cue], model: SyncModel) -> tuple[int, ...]:
    """Start times of cues between a segment and the nearest main-fit anchor."""
    anchors = [hebrew[match.hebrew_index].start_ms for match in model.anchors]
    unsure = []
    for segment in model.segments:
        before = max((t for t in anchors if t < segment.start_ms), default=-1)
        after = min((t for t in anchors if t > segment.end_ms), default=float("inf"))
        unsure += [
            cue.start_ms
            for cue in hebrew
            if (
                before < cue.start_ms < segment.start_ms
                or segment.end_ms < cue.start_ms < after
            )
            and not any(s.start_ms <= cue.start_ms <= s.end_ms for s in model.segments)
        ]
    return tuple(sorted(set(unsure)))


def synchronize(
    hebrew: list[Cue],
    english: list[Cue],
    translator: Callable[[list[str]], list[str]] = translate_hebrew,
    notify: Callable[[str], None] = lambda message: None,
) -> tuple[list[Cue], SyncModel]:
    """Sync from a spread sample of cues, falling back to translating every cue."""
    known: dict[str, str] = {}

    def remembered(texts: list[str]) -> list[str]:
        # Later passes send only lines not yet translated. The first pass sends
        # the sample exactly as sample_texts() lists it, so it hits the cache
        # entry the batch filled while ffmpeg was reading.
        missing = [text for text in texts if text not in known]
        if missing:
            known.update(zip(missing, translator(missing), strict=True))
        return [known[text] for text in texts]

    dialogue_count = sum(1 for cue in hebrew if is_dialogue(cue))
    try:
        matches = align_cues(hebrew, english, remembered)
        model = fit_timing_model(hebrew, english, matches)
    except SyncError:  # not model or translation failures: retrying can't fix those
        if dialogue_count <= SAMPLED_TRANSLATION_COUNT:
            raise
        notify(
            f"Sample was not enough; translating all {dialogue_count} lines "
            "(this can take several minutes)..."
        )
        matches = align_cues(hebrew, english, remembered, max_translations=None)
        model = fit_timing_model(hebrew, english, matches)
    else:
        if dense := _dense_indices(hebrew, english, matches, model):
            indices = sorted({*sample_texts(hebrew)[0], *dense})
            matches = align_cues(hebrew, english, remembered, indices=indices)
            try:
                model = fit_timing_model(hebrew, english, matches)
            except SyncError:  # the sampled fit stands; extra lines only refine it
                pass
    if model.segments:
        model = replace(model, unsure_ms=_unsure_lines(hebrew, model))
    return [model.place(cue) for cue in hebrew], model
