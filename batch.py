"""One folder run: convert to UTF-8, sync, rename to match the videos, move beside them.

Kept free of Tk so the GUI stays a thin shell and every step can be tested.
"""

from __future__ import annotations

import shutil
import threading
from collections.abc import Callable
from concurrent.futures import Future, wait
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path

from extract_english import (
    choose_english_track,
    extract_english_srt,
    list_subtitle_tracks,
)
from local_nllb import LocalModelError, require_model
from rename_subtitles import (
    collect_subtitles,
    collect_videos,
    pair_files,
    plan_renames,
    same_show,
)
from srt_io import convert_to_utf8, load_srt, write_srt
from sync_align import sample_texts, synchronize, translate_hebrew

Log = Callable[[str], None]
Progress = Callable[[float], None]  # fraction of the current step, 0..1


@dataclass(slots=True)
class Job:
    video: Path
    subtitle: Path  # as found in the subtitle folder
    renamed: Path  # same folder, named after the video
    error: str = ""  # set when a step fails; later steps then leave the file alone
    notes: list[str] = field(default_factory=list)  # worth checking by eye


@dataclass(slots=True)
class Plan:
    jobs: list[Job]
    unpaired: list[str]  # files left out, with the reason, for the closing summary

    def summary(self) -> str:
        """Every file left behind or worth a look; "" when all went as planned."""
        failed = [job for job in self.jobs if job.error]
        checks = [job for job in self.jobs if job.notes and not job.error]
        parts = []
        if self.unpaired:
            parts.append(
                f"{len(self.unpaired)} file(s) had no partner and were not processed:\n"
                + "\n".join(self.unpaired)
            )
        if failed:
            parts.append(
                f"{len(failed)} subtitle(s) were left in the subtitle folder:\n"
                + "\n".join(
                    f"{job.video.name}: {'; '.join([job.error, *job.notes])}"
                    for job in failed
                )
            )
        if checks:
            parts.append(
                f"{len(checks)} subtitle(s) were placed but are worth a look:\n"
                + "\n".join(
                    f"{job.video.name}: {'; '.join(job.notes)}" for job in checks
                )
            )
        return "\n\n".join(parts)


def plan(video_dir: Path, subtitle_dir: Path, log: Log) -> Plan:
    """Pair and name every file up front, so a bad folder fails before any change."""
    videos = collect_videos(video_dir)
    subtitles = collect_subtitles(subtitle_dir)
    log(f"Found {len(videos)} video files and {len(subtitles)} subtitle files")
    if not subtitles:
        raise ValueError("No .srt files in the subtitle folder")
    pairs = pair_files(videos, subtitles)
    if not pairs:
        raise ValueError("No subtitle has the episode number of any video")
    renames = plan_renames(pairs, subtitle_dir)
    jobs = [
        Job(video, subtitle, renamed)
        for (video, subtitle), (_, renamed) in zip(pairs, renames, strict=True)
    ]
    paired = {path for pair in pairs for path in pair}
    unpaired = [
        f"{video.name}: no subtitle with its episode number"
        for video in videos
        if video not in paired
    ] + [
        f"{sub.name}: no video with its episode number, left in the subtitle folder"
        for sub in subtitles
        if sub not in paired
    ]
    for line in unpaired:
        log(f"⚠ {line}")
    if unpaired:
        # Then the episode number is the only link, so a stray file from another
        # show (a Downloads folder) pairs with whatever shares its number. Not an
        # error: names are written too many ways (Law.and.Order.SVU) to refuse on,
        # and a sync of another show's text finds no matches and leaves it behind.
        # With every file paired, names aren't compared: localised titles are fine.
        for job in jobs:
            if not same_show(job.video, job.subtitle):
                job.notes.append(f"show name differs: '{job.subtitle.name}'")
                log(f"⚠ {job.video.name}: {job.notes[-1]}")
    return Plan(jobs, unpaired)


def convert(jobs: list[Job], log: Log, progress: Progress) -> None:
    converted = failed = 0
    for number, job in enumerate(jobs, 1):
        try:
            detected = convert_to_utf8(job.subtitle)
        except (OSError, UnicodeError) as error:
            # Unreadable text must not be synced or moved next to the video.
            job.error = f"not converted: {error}"
            log(f"✗ Failed to convert '{job.subtitle.name}': {error}")
            failed += 1
        else:
            if detected is None:
                log(f"✓ '{job.subtitle.name}' is already UTF-8")
            else:
                converted += 1
                log(
                    f"→ Converted '{job.subtitle.name}' from {detected.encoding} "
                    "to UTF-8"
                )
                if detected.backup:
                    job.notes.append(
                        f"{detected.replaced} unreadable byte(s) became �; the "
                        f"original is kept as '{detected.backup.name}' in the "
                        "subtitle folder"
                    )
                    log(f"⚠ {job.notes[-1]}")
        progress(number / len(jobs))
    log(f"UTF-8 Conversion Summary: {converted} converted, {failed} failed")


def _in_background(function: Callable, *args: object) -> Future:
    # A daemon thread, unlike ThreadPoolExecutor's, never keeps the app alive
    # after its window is closed.
    future: Future = Future()

    def run() -> None:
        try:
            future.set_result(function(*args))
        except BaseException as error:  # noqa: BLE001 - re-raised by result()
            future.set_exception(error)

    threading.Thread(target=run, daemon=True).start()
    return future


def sync(jobs: list[Job], log: Log, progress: Progress) -> None:
    for number, job in enumerate(jobs, 1):
        log(f"[{number}/{len(jobs)}] '{job.subtitle.name}' → '{job.video.name}'")
        try:
            # ffprobe first (seconds): a video without a usable English text
            # track fails here, before any translating.
            track = choose_english_track(list_subtitle_tracks(job.video))
        except Exception as error:  # noqa: BLE001 - one bad video must not stop the batch
            job.error = f"not synced: {error}"
            log(f"  ✗ Not synced, left in the subtitle folder: {error}")
            progress(number / len(jobs))
            continue
        # Reading the English track takes ffmpeg through the whole video (over a
        # minute for a 4K film on the NAS) and is I/O; translating is CPU. So
        # translate the sampled Hebrew lines while ffmpeg reads; synchronize()
        # then finds them in the translation cache.
        extraction = _in_background(extract_english_srt, job.video, None, track)
        try:
            hebrew = load_srt(job.subtitle)
            log("  Translating sampled lines while the English track is read...")
            translate_hebrew(sample_texts(hebrew)[1])
            english_path, track = extraction.result()
            log(f"  Matching against {track.title or track.language}...")
            synced, model = synchronize(
                hebrew,
                load_srt(english_path),
                notify=lambda message: log(f"  {message}"),
            )
            write_srt(job.subtitle, synced)
        except LocalModelError as error:
            # It fails the same way for every video: stop syncing, but let the
            # episodes already synced be renamed and moved, and list the rest.
            for rest in jobs[number - 1 :]:
                rest.error = f"not synced: {error}"
            log(f"  ✗ Stopped syncing; the rest stays in the subtitle folder: {error}")
            break
        except Exception as error:  # noqa: BLE001 - one bad video must not stop the batch
            job.error = f"not synced: {error}"
            log(f"  ✗ Not synced, left in the subtitle folder: {error}")
        else:
            log(
                f"  ✓ Shifted by {model.offset_ms / 1000:+.3f}s "
                f"(scale={model.scale:.8f}) from {len(model.anchors)} matched "
                f"lines, uncertainty ±{model.offset_error_ms:.0f}ms"
            )
            for note in model.notes():
                job.notes.append(note)
                log(f"  ⚠ {note}")
        finally:
            wait([extraction])  # one video read at a time, even after a failure
        progress(number / len(jobs))


def rename(jobs: list[Job], log: Log, progress: Progress) -> None:
    for number, job in enumerate(jobs, 1):
        if job.subtitle.name == job.renamed.name:
            log(f"✓ '{job.subtitle.name}' already has the right name")
        elif job.renamed.exists():  # appeared since planning; rename would clobber it
            job.error = f"not renamed: '{job.renamed.name}' already exists"
            log(f"✗ {job.error}")
        else:
            try:
                job.subtitle.rename(job.renamed)
            except OSError as error:
                job.error = f"not renamed: {error}"
                log(f"✗ Error renaming '{job.subtitle.name}': {error}")
            else:
                log(f"→ Renamed '{job.subtitle.name}' to '{job.renamed.name}'")
        progress(number / len(jobs))


def move(jobs: list[Job], log: Log, progress: Progress, video_dir: Path) -> None:
    for number, job in enumerate(jobs, 1):
        destination = video_dir / job.renamed.name
        replacing = destination.exists()
        # Keep the first file ever replaced (a release's own sidecar, or a subtitle
        # placed by hand): later SubPro results can be made again, it can't.
        # Players ignore the .bak extension.
        backup = destination.with_name(f"{destination.name}.bak")
        keep = replacing and not backup.exists()
        # Copy beside the destination, then rename over it: works across devices
        # (local → NAS) and never removes the old subtitle before the new one is
        # fully in place.
        partial_copy = destination.with_name(f".{destination.name}.part")
        try:
            shutil.copyfile(job.renamed, partial_copy)
            if keep:
                shutil.copyfile(destination, backup)
            partial_copy.replace(destination)
            job.renamed.unlink()
        except OSError as error:
            job.error = f"not moved: {error}"
            log(f"✗ Error moving '{job.renamed.name}': {error}")
        else:
            if keep:
                log(
                    f"⚠ Replaced '{destination.name}', the old one is kept as "
                    f"'{backup.name}'"
                )
            elif replacing:
                log(f"→ Replaced '{destination.name}' ('{backup.name}' is older)")
            else:
                log(f"→ Moved '{destination.name}' into the video folder")
        finally:
            partial_copy.unlink(missing_ok=True)
        progress(number / len(jobs))


def run(
    video_dir: Path,
    subtitle_dir: Path,
    sync_enabled: bool,
    log: Log,
    progress: Progress,
) -> Plan:
    """Run every step; return the plan, failed jobs with `error` set.

    Raises ValueError, with nothing changed on disk, when the folders can't be paired.
    `progress` here receives the fraction of the whole run.
    """
    if sync_enabled:
        require_model()  # before anything on disk changes
    result = plan(video_dir, subtitle_dir, log)
    jobs = result.jobs
    steps: list[tuple[str, Callable[[list[Job], Log, Progress], None]]] = [
        ("Converting subtitles to UTF-8", convert)
    ]
    if sync_enabled:
        steps.append(("Syncing subtitles to embedded English", sync))
    steps.append(("Renaming subtitles to match video files", rename))
    if video_dir.resolve() != subtitle_dir.resolve():
        steps.append(
            (
                "Moving subtitles into the video folder",
                partial(move, video_dir=video_dir),
            )
        )
    for index, (title, step) in enumerate(steps):
        log(f"\nStep {index + 1}: {title}...")
        step(
            [job for job in jobs if not job.error],
            log,
            lambda fraction, index=index: progress((index + fraction) / len(steps)),
        )
    progress(1.0)
    failed = sum(1 for job in jobs if job.error)
    log(f"\nDone: {len(jobs) - failed} finished, {failed} left in the subtitle folder")
    return result
