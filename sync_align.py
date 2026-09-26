"""Cross-language subtitle alignment and linear timing correction."""

from __future__ import annotations

import hashlib
import json
import os
import random
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from statistics import median, stdev

from rapidfuzz.fuzz import token_set_ratio

from local_nllb import BACKEND_ID, translate_hebrew_local
from srt_io import Cue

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


@dataclass(frozen=True, slots=True)
class SyncModel:
    scale: float
    offset_ms: float
    anchors: tuple[Match, ...]
    median_residual_ms: float
    p95_residual_ms: float
    offset_error_ms: float


# Independently authored subtitles place cue boundaries a few hundred milliseconds
# apart even when perfectly in sync, so accuracy comes from averaging many anchors
# rather than from any single one being exact.
SAMPLED_TRANSLATION_COUNT = 220
MAX_ANCHOR_SPREAD_MS = 900.0
MAX_OFFSET_ERROR_MS = 120.0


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


def align_cues(
    hebrew: list[Cue],
    english: list[Cue],
    translator: Callable[[list[str]], list[str]] = translate_hebrew,
    max_translations: int | None = SAMPLED_TRANSLATION_COUNT,
) -> list[Match]:
    """Globally align translated Hebrew with English, allowing unmatched cues."""
    english_dialogue = [(i, cue) for i, cue in enumerate(english) if is_dialogue(cue)]
    hebrew_dialogue = [i for i, cue in enumerate(hebrew) if is_dialogue(cue)]
    sampled = [
        hebrew_dialogue[position]
        for position in sample_indices(len(hebrew_dialogue), max_translations)
    ]
    translations = translator([normalize_text(hebrew[i].text) for i in sampled])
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
        raise RuntimeError(
            f"Too few reliable subtitle matches ({len(matches)}; need 8)"
        )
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
        raise RuntimeError("Could not find a consistent timing transform")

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
    duration = max(cue.start_ms for cue in hebrew)
    anchor_times = [hebrew[matches[i].hebrew_index].start_ms for i in best]
    if min(anchor_times) > duration * 0.25 or max(anchor_times) < duration * 0.75:
        raise RuntimeError("Reliable anchors do not cover both the start and end")

    residuals = sorted(
        abs(points[i][1] - (scale * points[i][0] + offset)) for i in best
    )
    median_residual = median(residuals)
    p95_residual = residuals[min(len(residuals) - 1, int(len(residuals) * 0.95))]
    offset_error = (
        stdev(residuals) / len(residuals) ** 0.5 if len(residuals) > 1 else residuals[0]
    )
    if median_residual > MAX_ANCHOR_SPREAD_MS:
        raise RuntimeError(
            "Subtitle matches do not follow one consistent timing shift "
            f"(median disagreement={median_residual:.0f}ms)"
        )
    if offset_error > MAX_OFFSET_ERROR_MS:
        raise RuntimeError(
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
    )


def synchronize(
    hebrew: list[Cue],
    english: list[Cue],
    translator: Callable[[list[str]], list[str]] = translate_hebrew,
    notify: Callable[[str], None] = lambda message: None,
) -> tuple[list[Cue], SyncModel]:
    """Sync from a spread sample of cues, falling back to translating every cue."""
    dialogue_count = sum(1 for cue in hebrew if is_dialogue(cue))
    try:
        matches = align_cues(hebrew, english, translator)
        model = fit_timing_model(hebrew, english, matches)
    except RuntimeError:
        if dialogue_count <= SAMPLED_TRANSLATION_COUNT:
            raise
        notify(
            f"Sample was not enough; translating all {dialogue_count} lines "
            "(this can take several minutes)..."
        )
        matches = align_cues(hebrew, english, translator, max_translations=None)
        model = fit_timing_model(hebrew, english, matches)
    return [cue.shifted(model.scale, model.offset_ms) for cue in hebrew], model
