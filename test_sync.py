"""Regression tests for the subtitle synchronization core."""

from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from extract_english import (
    SubtitleExtractionError,
    SubtitleTrack,
    choose_english_track,
)
from srt_io import Cue, parse_srt, render_srt, write_srt
from sync_align import SAMPLED_TRANSLATION_COUNT, sample_indices, synchronize


class SubtitleSyncTests(unittest.TestCase):
    def test_srt_round_trip_preserves_text_and_settings(self) -> None:
        source = (
            "7\r\n00:01:02,003 --> 00:01:04,500 align:start\r\n<i>שלום</i>\r\nעולם\r\n"
        )
        cues = parse_srt(source)
        self.assertEqual(cues[0].text, "<i>שלום</i>\nעולם")
        self.assertEqual(cues[0].settings, "align:start")
        round_tripped = parse_srt(render_srt(cues))[0]
        self.assertEqual(round_tripped.index, 1)
        self.assertEqual(round_tripped.start_ms, cues[0].start_ms)
        self.assertEqual(round_tripped.end_ms, cues[0].end_ms)
        self.assertEqual(round_tripped.text, cues[0].text)
        self.assertEqual(round_tripped.settings, cues[0].settings)

    def test_prefers_full_english_over_forced(self) -> None:
        tracks = [
            SubtitleTrack(2, "eng", "English [Forced]", "subrip"),
            SubtitleTrack(3, "eng", "English [SDH]", "subrip"),
        ]
        self.assertEqual(choose_english_track(tracks).stream_index, 3)

    def test_prefers_text_track_over_bitmap_sdh(self) -> None:
        tracks = [
            SubtitleTrack(2, "eng", "English [SDH]", "dvd_subtitle"),
            SubtitleTrack(3, "eng", "", "subrip"),
        ]
        self.assertEqual(choose_english_track(tracks).stream_index, 3)

    def test_rejects_bitmap_only_english_tracks(self) -> None:
        tracks = [SubtitleTrack(2, "eng", "English [SDH]", "hdmv_pgs_subtitle")]
        with self.assertRaisesRegex(SubtitleExtractionError, "bitmap"):
            choose_english_track(tracks)

    def test_rewrite_replaces_file_without_leaving_temporaries(self) -> None:
        with TemporaryDirectory() as directory:
            path = Path(directory) / "movie.srt"
            write_srt(path, [Cue(1, 1000, 2000, "שלום")])
            write_srt(path, [Cue(1, 5000, 6000, "שלום")])
            self.assertIn("00:00:05,000", path.read_text(encoding="utf-8"))
            self.assertEqual(
                [item.name for item in Path(directory).iterdir()], ["movie.srt"]
            )

    def test_rewrite_keeps_existing_file_permissions(self) -> None:
        with TemporaryDirectory() as directory:
            path = Path(directory) / "episode.srt"
            write_srt(path, [Cue(1, 1000, 2000, "שלום")])
            path.chmod(0o644)
            write_srt(path, [Cue(1, 2000, 3000, "שלום")])
            self.assertEqual(path.stat().st_mode & 0o777, 0o644)

    def test_alignment_skips_extras_and_recovers_linear_drift(self) -> None:
        scale, offset = 1.001, 5800
        words = [
            "alpha",
            "bravo",
            "charlie",
            "delta",
            "echo",
            "foxtrot",
            "golf",
            "hotel",
            "india",
            "juliet",
            "kilo",
            "lima",
        ]
        hebrew = [
            Cue(i + 1, i * 120_000, i * 120_000 + 2000, f"מילה {i}")
            for i in range(len(words))
        ]
        hebrew.insert(2, Cue(99, 130_000, 132_000, "קרדיט מתרגם"))
        english = [Cue(1, 1000, 2000, "[music]")]
        for i, word in enumerate(words):
            start = round(scale * (i * 120_000) + offset)
            english.append(Cue(i + 2, start, start + 2000, word))
            if i == 5:
                english.append(Cue(90, start + 3000, start + 4000, "[door closes]"))

        def translator(texts: list[str]) -> list[str]:
            result = []
            word_index = 0
            for text in texts:
                if "קרדיט" in text:
                    result.append("translator credit")
                else:
                    result.append(words[word_index])
                    word_index += 1
            return result

        synchronized, model = synchronize(hebrew, english, translator)
        self.assertAlmostEqual(model.scale, scale, places=5)
        self.assertAlmostEqual(model.offset_ms, offset, delta=5)
        self.assertEqual(len(model.anchors), len(words))
        self.assertEqual(synchronized[-1].start_ms, english[-1].start_ms)

    def test_accepts_independently_authored_cue_boundaries(self) -> None:
        """Fansubs disagree by a few hundred ms per line, yet the shift is recoverable."""
        offset = 12_800
        jitter = [-450, 380, -120, 260, -330, 410, -80, 190, -260, 340, -400, 150]
        words = [f"line{index}" for index in range(len(jitter))]
        hebrew = [
            Cue(index + 1, index * 250_000, index * 250_000 + 2000, f"שורה {index}")
            for index in range(len(words))
        ]
        english = [
            Cue(
                index + 1,
                index * 250_000 + offset + shift,
                index * 250_000 + offset + shift + 2000,
                words[index],
            )
            for index, shift in enumerate(jitter)
        ]

        synchronized, model = synchronize(hebrew, english, lambda texts: list(words))
        self.assertAlmostEqual(model.offset_ms, offset, delta=150)
        self.assertGreater(model.median_residual_ms, 100)
        self.assertLess(model.offset_error_ms, 120)
        self.assertAlmostEqual(
            synchronized[0].start_ms, hebrew[0].start_ms + offset, delta=200
        )

    def test_sampling_spreads_across_whole_runtime(self) -> None:
        self.assertEqual(sample_indices(5, 10), [0, 1, 2, 3, 4])
        sampled = sample_indices(900, SAMPLED_TRANSLATION_COUNT)
        self.assertEqual(len(sampled), SAMPLED_TRANSLATION_COUNT)
        self.assertEqual(sampled[0], 0)
        self.assertEqual(sampled[-1], 899)


if __name__ == "__main__":
    unittest.main()
