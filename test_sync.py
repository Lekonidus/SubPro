"""Regression tests for the subtitle synchronization core."""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

import sync_align
from extract_english import (
    SubtitleExtractionError,
    SubtitleTrack,
    choose_english_track,
)
from rename_subtitles import pair_files, plan_renames
from srt_io import (
    Cue,
    convert_to_utf8,
    detect_encoding,
    parse_srt,
    render_srt,
    write_srt,
)
from sync_align import (
    SAMPLED_TRANSLATION_COUNT,
    normalize_text,
    sample_indices,
    synchronize,
)

_CUE = "1\r\n00:00:01,000 --> 00:00:02,000\r\n"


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

    def test_detects_cp1255_where_chardet_guesses_wrong(self) -> None:
        # chardet reads these as KZ1048 and ISO-8859-8 (which drops … and “”).
        for text in ("שלום\n", "אני בסדר גמור, תודה רבה לך… “בסדר”\n"):
            self.assertEqual(detect_encoding((_CUE + text).encode("cp1255")), "cp1255")
        self.assertEqual(detect_encoding((_CUE + "שלום").encode()), "utf-8")
        self.assertEqual(detect_encoding(("\ufeff" + _CUE).encode()), "utf-8-sig")

    def test_accented_latin_is_not_mistaken_for_hebrew(self) -> None:
        data = (_CUE + "Déjà vu, café crème, très élégant.\n").encode("latin-1")
        self.assertNotEqual(detect_encoding(data), "cp1255")

    def test_convert_to_utf8_keeps_text_and_line_endings(self) -> None:
        text = _CUE + "לך… “בסדר”\r\n"
        with TemporaryDirectory() as directory:
            path = Path(directory) / "movie.srt"
            path.write_bytes(text.encode("cp1255"))
            self.assertEqual(convert_to_utf8(path), "cp1255")
            self.assertEqual(path.read_bytes(), text.encode("utf-8"))
            self.assertIsNone(convert_to_utf8(path))

    def test_rename_plan_refuses_to_overwrite(self) -> None:
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            subs = [folder / "a.srt", folder / "X.srt"]
            for sub in subs:
                sub.write_text("x")

            def plan(*videos: str) -> list[tuple[Path, Path]]:
                pairs = list(zip([folder / video for video in videos], subs))
                return plan_renames(pairs, folder)

            with self.assertRaisesRegex(ValueError, "overwrite.*X.srt"):
                plan("X.mkv", "Y.mkv")
            with self.assertRaisesRegex(ValueError, "share.*movie.srt"):
                plan("movie.mkv", "movie.mp4")
            self.assertEqual(plan("a.mkv", "X.mp4"), list(zip(subs, subs)))

    def test_pairs_by_episode_number_across_naming_styles(self) -> None:
        videos = [Path(f"Show.S01E{n:02d}.1080p.mkv") for n in (1, 2, 10)]
        subs = [
            Path("show.s01e10.heb.srt"),
            Path("Show 1x02.srt"),
            Path("SHOW.S1E1.srt"),
        ]
        self.assertEqual(
            [sub.name for _, sub in pair_files(videos, subs)],
            ["SHOW.S1E1.srt", "Show 1x02.srt", "show.s01e10.heb.srt"],
        )
        with self.assertRaisesRegex(ValueError, "S01E03"):
            pair_files(videos, subs[:2] + [Path("Show.S01E03.srt")])
        with self.assertRaisesRegex(ValueError, "3 video.*2 subtitle"):
            pair_files(videos, subs[:2])

    def test_pairs_without_episode_numbers_in_natural_order(self) -> None:
        videos = [Path(f"Episode {n}.mkv") for n in (1, 2, 10)]
        subs = [Path("episode 10.srt"), Path("Episode 2.srt"), Path("episode 1.srt")]
        self.assertEqual(
            [sub.name for _, sub in pair_files(videos, subs)],
            ["episode 1.srt", "Episode 2.srt", "episode 10.srt"],
        )

    def test_parser_keeps_text_from_malformed_files(self) -> None:
        source = (
            "1\n00:00:01,000 --> 00:00:02,000\nline a\n\nline b\n\n"
            "2\n00:00:03,000 --> 00:00:04,000\nX\n"  # no blank line before 3
            "3\n00:00:05,000 --> 00:00:06,000\nY\n\n"
            "4\n00:00:07,5 --> 00:00:08,000\n42\n"
        )
        cues = parse_srt(source)
        self.assertEqual([cue.text for cue in cues], ["line a\nline b", "X", "Y", "42"])
        self.assertEqual(cues[3].start_ms, 7500)
        with self.assertRaisesRegex(ValueError, "line 2"):
            parse_srt("1\n00:00:01 --> 00:00:02\nhello\n")

    def test_ass_override_codes_are_not_dialogue_text(self) -> None:
        self.assertEqual(normalize_text("{\\an8}<i>Hello</i> there"), "hello there")

    def test_corrupt_translation_cache_is_retranslated(self) -> None:
        with TemporaryDirectory() as directory:
            cache = Path(directory) / "he-en-test.json"
            cache.write_text('["half-writ', encoding="utf-8")
            with (
                mock.patch.object(
                    sync_align, "_translation_cache_path", return_value=cache
                ),
                mock.patch.object(
                    sync_align, "translate_hebrew_local", return_value=["hi"]
                ),
            ):
                self.assertEqual(sync_align.translate_hebrew(["שלום"]), ["hi"])
            self.assertEqual(json.loads(cache.read_text(encoding="utf-8")), ["hi"])
            self.assertEqual(
                [item.name for item in Path(directory).iterdir()], [cache.name]
            )


if __name__ == "__main__":
    unittest.main()
