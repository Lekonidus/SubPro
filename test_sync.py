"""Regression tests for the subtitle synchronization core."""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

import batch
import sync_align
from extract_english import (
    SubtitleExtractionError,
    SubtitleTrack,
    choose_english_track,
)
from local_nllb import LocalModelError, translate_hebrew_local
from rename_subtitles import pair_files, plan_renames, same_show
from srt_io import (
    Conversion,
    Cue,
    convert_to_utf8,
    decode_subtitle,
    parse_srt,
    render_srt,
    write_srt,
)
from sync_align import (
    SAMPLED_TRANSLATION_COUNT,
    SyncModel,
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

    def test_skips_track_flagged_forced_in_the_container(self) -> None:
        tracks = [
            SubtitleTrack(2, "eng", "English", "subrip", forced=True),
            SubtitleTrack(3, "eng", "English", "subrip"),
        ]
        self.assertEqual(choose_english_track(tracks).stream_index, 3)
        # A full track in another text codec beats a forced SubRip one.
        tracks = [
            SubtitleTrack(2, "eng", "English", "subrip", forced=True),
            SubtitleTrack(3, "eng", "English", "ass"),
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

    @staticmethod
    def _pair(count: int, gap_ms: int, shifts: list[int], english_text=None):
        words = [f"line{index}" for index in range(count)]
        hebrew = [
            Cue(index + 1, index * gap_ms, index * gap_ms + 2000, f"שורה {index}")
            for index in range(count)
        ]
        english = [
            Cue(cue.index, cue.start_ms + shift, cue.end_ms + shift, word)
            for cue, shift, word in zip(
                hebrew, shifts, english_text or words, strict=True
            )
        ]
        # The stub translator turns "שורה N" back into "lineN".
        return hebrew, english, lambda texts: [f"line{t.split()[-1]}" for t in texts]

    def test_places_a_different_cut_with_its_own_shift(self) -> None:
        """The first lines come from a release with a 30 s longer opening."""
        for changed in (4, 6, 8, 12):
            with self.subTest(changed=changed):
                hebrew, english, translator = self._pair(
                    40, 60_000, [35_000] * changed + [5_000] * (40 - changed)
                )
                synced, model = synchronize(hebrew, english, translator)
                self.assertEqual(
                    [cue.start_ms for cue in synced], [cue.start_ms for cue in english]
                )
                (segment,) = model.segments
                self.assertEqual((segment.matches, segment.shift_ms), (changed, 30_000))
                self.assertIn("lines 0:00-", segment.describe())
                self.assertIn("+30.0s more than the rest", segment.describe())

    def test_one_mispaired_line_does_not_split_a_different_cut(self) -> None:
        # The alignment paired one line of the stretch with its neighbour's cue,
        # 3 s away from the rest of the stretch.
        for changed, stray in ((6, 2), (8, 3)):
            with self.subTest(changed=changed, stray=stray):
                shifts = [35_000] * changed + [5_000] * (40 - changed)
                shifts[stray] = 32_000
                hebrew, english, translator = self._pair(40, 60_000, shifts)
                synced, model = synchronize(hebrew, english, translator)
                (segment,) = model.segments
                self.assertEqual(
                    (segment.matches, segment.shift_ms), (changed - 1, 30_000)
                )
                self.assertEqual(segment.start_ms, 0)
                expected = [cue.start_ms for cue in english]
                expected[stray] += 3_000  # placed with the stretch, not by its mis-pair
                self.assertEqual([cue.start_ms for cue in synced], expected)

    def test_flags_unmatched_lines_between_a_moved_stretch_and_the_rest(self) -> None:
        # The Hebrew release has a scene the video lacks: 3 lines with no English
        # match between a stretch 30 s off and the main part.
        text = [f"line{index}" for index in range(40)]
        shifts = [35_000] * 8 + [5_000] * 32
        for index in (8, 9, 10):
            text[index] = "[no English]"
        hebrew, english, translator = self._pair(40, 20_000, shifts, text)
        _, model = synchronize(hebrew, english, translator)
        self.assertEqual(len(model.segments), 1)
        self.assertEqual(model.unsure_ms, (160_000, 180_000, 200_000))
        self.assertIn("3 line(s) at 2:40-3:20, between a moved", model.notes()[-1])
        # An ordinary sync has nothing to report.
        hebrew, english, translator = self._pair(40, 20_000, [5_000] * 40)
        self.assertEqual(synchronize(hebrew, english, translator)[1].notes(), [])

    def test_different_cut_is_not_retried_with_a_full_translation(self) -> None:
        hebrew, english, translator = self._pair(
            300, 10_000, [35_000] * 30 + [5_000] * 270
        )
        calls: list[int] = []

        def counting(texts: list[str]) -> list[str]:
            calls.append(len(texts))
            return translator(texts)

        _, model = synchronize(hebrew, english, counting)
        # The sample, then only the lines around the stretch and the file's ends.
        self.assertEqual(calls[0], SAMPLED_TRANSLATION_COUNT)
        self.assertEqual(len(calls), 2)
        self.assertLess(calls[1], 300 - SAMPLED_TRANSLATION_COUNT)
        self.assertEqual([s.shift_ms for s in model.segments], [30_000])

    def test_short_different_cut_in_a_full_length_film(self) -> None:
        """1400 lines: sampling sees about one line in six."""
        cases = {
            # The first 4, 6 or 8 lines come from a longer opening.
            "opening 4": (4, None),
            "opening 6": (6, None),
            "opening 8": (8, None),
            # A translator credit with no English counterpart, then 59 lines
            # from a longer opening: its edges fall between sampled lines.
            "credit, then 59": (60, 0),
        }
        for name, (changed, credit) in cases.items():
            with self.subTest(name):
                text = [f"line{index}" for index in range(1400)]
                if credit is not None:
                    text[credit] = "[no English]"
                hebrew, english, translator = self._pair(
                    1400, 4_000, [35_000] * changed + [5_000] * (1400 - changed), text
                )
                calls: list[int] = []

                def counting(texts, calls=calls, translator=translator):
                    calls.append(len(texts))
                    return translator(texts)

                synced, model = synchronize(hebrew, english, counting)
                moved = [i for i in range(changed) if i != credit]
                self.assertEqual(
                    [synced[i].start_ms for i in moved],
                    [english[i].start_ms for i in moved],
                )
                self.assertEqual(synced[changed].start_ms, english[changed].start_ms)
                (segment,) = model.segments
                self.assertEqual(segment.shift_ms, 30_000)
                # The credit belongs to neither side and is named; nothing else is.
                self.assertEqual(model.unsure_ms, () if credit is None else (0,))
                self.assertEqual(calls[0], SAMPLED_TRANSLATION_COUNT)
                self.assertLess(sum(calls), 400)  # far from translating all 1400

    def test_accepts_a_long_stretch_with_no_english_counterpart(self) -> None:
        # A foreign-language scene: English SDH only says [speaking Italian].
        text = [
            "[speaking Italian]" if 15 <= index < 35 else f"line{index}"
            for index in range(60)
        ]
        hebrew, english, translator = self._pair(60, 60_000, [5_000] * 60, text)
        synchronized, model = synchronize(hebrew, english, translator)
        self.assertAlmostEqual(model.offset_ms, 5_000, delta=1)
        self.assertEqual(model.segments, ())
        self.assertEqual(synchronized[20].start_ms, hebrew[20].start_ms + 5_000)

    def test_missing_model_is_not_retried_as_a_bad_sample(self) -> None:
        hebrew = [
            Cue(index + 1, index * 1000, index * 1000 + 500, f"שורה {index}")
            for index in range(SAMPLED_TRANSLATION_COUNT + 1)
        ]
        calls: list[int] = []
        notes: list[str] = []

        def translator(texts: list[str]) -> list[str]:
            calls.append(len(texts))
            raise LocalModelError("model missing")

        with self.assertRaises(LocalModelError):
            synchronize(hebrew, [], translator, notify=notes.append)
        self.assertEqual((calls, notes), ([SAMPLED_TRANSLATION_COUNT], []))

    def test_sampling_spreads_across_whole_runtime(self) -> None:
        self.assertEqual(sample_indices(5, 10), [0, 1, 2, 3, 4])
        sampled = sample_indices(900, SAMPLED_TRANSLATION_COUNT)
        self.assertEqual(len(sampled), SAMPLED_TRANSLATION_COUNT)
        self.assertEqual(sampled[0], 0)
        self.assertEqual(sampled[-1], 899)

    def test_detects_cp1255_where_chardet_guesses_wrong(self) -> None:
        # chardet reads these as KZ1048 and ISO-8859-8 (which drops … and “”).
        for text in ("שלום\n", "אני בסדר גמור, תודה רבה לך… “בסדר”\n"):
            self.assertEqual(
                decode_subtitle((_CUE + text).encode("cp1255")), (_CUE + text, "cp1255")
            )
        self.assertEqual(decode_subtitle((_CUE + "שלום").encode())[1], "utf-8")
        self.assertEqual(decode_subtitle(("\ufeff" + _CUE).encode())[1], "utf-8-sig")

    def test_one_stray_byte_or_utf8_line_keeps_the_hebrew(self) -> None:
        # Either used to hand the whole file to chardet: Cyrillic, or “” lost.
        body = "".join(_CUE + "שלום, מה שלומך? “כן” …\r\n\r\n" for _ in range(40))
        for stray in (b"\xff", b"\x81"):
            text, label = decode_subtitle(body.encode("cp1255") + stray)
            self.assertEqual(text, body + "\ufffd")
            self.assertIn("1 unreadable byte", label)
        # 0xCA is a vowel point (holam haser) that Python's cp1255 lacks.
        text, label = decode_subtitle(body.encode("cp1255") + b"\xca")
        self.assertEqual((text, label), (body + "\u05ba", "cp1255"))
        credits = "Synced by “Sub” é\r\n"
        text, label = decode_subtitle(credits.encode() + body.encode("cp1255"))
        self.assertEqual(
            (text, label), (credits + body, "cp1255 mixed with UTF-8 lines")
        )

    def test_accented_latin_is_not_mistaken_for_hebrew(self) -> None:
        data = (_CUE + "Déjà vu, café crème, très élégant.\n").encode("latin-1")
        self.assertNotEqual(decode_subtitle(data)[1], "cp1255")

    def test_cyrillic_and_greek_are_not_mistaken_for_hebrew(self) -> None:
        # Both form Hebrew-looking words in cp1255 but hit its undefined bytes.
        for encoding, line in (
            ("cp1251", "Привет, как дела? Я не знаю, что сказать тебе сейчас.\r\n\r\n"),
            ("cp1253", "Γεια σου, τι κάνεις; Δεν ξέρω τι να σου πω τώρα.\r\n\r\n"),
        ):
            data = ((_CUE + line) * 30).encode(encoding)
            self.assertNotIn("cp1255", decode_subtitle(data)[1])

    def test_convert_to_utf8_keeps_text_and_line_endings(self) -> None:
        text = _CUE + "לך… “בסדר”\r\n"
        with TemporaryDirectory() as directory:
            path = Path(directory) / "movie.srt"
            path.write_bytes(text.encode("cp1255"))
            self.assertEqual(convert_to_utf8(path), Conversion("cp1255"))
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
        # A season pack ahead of the downloads: E03 has no video yet.
        self.assertEqual(
            [
                sub.name
                for _, sub in pair_files(videos, [*subs, Path("Show.S01E03.srt")])
            ],
            ["SHOW.S1E1.srt", "Show 1x02.srt", "show.s01e10.heb.srt"],
        )
        # The rest of the season (or episodes done in an earlier run) is left out.
        self.assertEqual(
            [(video.name, sub.name) for video, sub in pair_files(videos, subs[1:])],
            [
                ("Show.S01E01.1080p.mkv", "SHOW.S1E1.srt"),
                ("Show.S01E02.1080p.mkv", "Show 1x02.srt"),
            ],
        )

    def test_pairing_refuses_episode_numbers_it_cannot_trust(self) -> None:
        videos = [Path(f"Show.S01E0{n}.mkv") for n in (1, 2)]
        # Name order used to give E02's video to the second E01 subtitle.
        with self.assertRaisesRegex(ValueError, "Several subtitles for one episode"):
            pair_files(videos, [Path("Show.S01E01.srt"), Path("Show.S01E01.HI.srt")])
        with self.assertRaisesRegex(ValueError, "number in: Show Episode 2.srt"):
            pair_files(videos, [Path("Show.S01E01.srt"), Path("Show Episode 2.srt")])

    def test_show_name_check(self) -> None:
        def same(video: str, subtitle: str) -> bool:
            return same_show(Path(video), Path(subtitle))

        self.assertFalse(same("The.Show.S01E02.1080p.mkv", "Other.Show.S01E02.srt"))
        # Shorter or longer forms, accents, another script, or no name at all.
        for video, subtitle in [
            ("The.Show.S01E01.mkv", "show.s01e01.heb.srt"),
            ("The.Show.S01E02.mkv", "S01E02.srt"),
            ("The.Show.S01E03.mkv", "The Show US 1x03.srt"),
            ("Shōgun (2024) - S01E03 - Tomorrow.mkv", "Shogun.2024.S01E03.WEB.srt"),
            ("Pokémon (1997) - S01E01.mkv", "Pokemon.S01E01.srt"),
            ("Shogun.S01E03.mkv", "שוגון.S01E03.srt"),
        ]:
            with self.subTest(subtitle=subtitle):
                self.assertTrue(same(video, subtitle))

    def test_pairs_without_episode_numbers_in_natural_order(self) -> None:
        videos = [Path(f"Episode {n}.mkv") for n in (1, 2, 10)]
        subs = [Path("episode 10.srt"), Path("Episode 2.srt"), Path("episode 1.srt")]
        self.assertEqual(
            [sub.name for _, sub in pair_files(videos, subs)],
            ["episode 1.srt", "Episode 2.srt", "episode 10.srt"],
        )
        with self.assertRaisesRegex(ValueError, "3 video.*2 subtitle"):
            pair_files(videos, subs[:2])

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


class BatchTests(unittest.TestCase):
    """The GUI's folder run, with extraction and translation stubbed out."""

    def setUp(self) -> None:
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.videos, self.subs = root / "videos", root / "subs"
        self.videos.mkdir()
        self.subs.mkdir()
        self.log: list[str] = []
        self.progress: list[float] = []
        self.require_model = lambda: None
        self.translator = list

    def run_batch(self) -> batch.Plan:
        english = self.subs.parent / "english.srt"
        english.write_text(render_srt([Cue(1, 1000, 2000, "hi")]), encoding="utf-8")
        track = SubtitleTrack(3, "eng", "English", "subrip")
        self.translated: list[int] = []

        def probe(video: Path) -> list[SubtitleTrack]:
            if "E02" in video.name:
                raise SubtitleExtractionError("no English track")
            return [track]

        def extract(video: Path, output, chosen) -> tuple[Path, SubtitleTrack]:
            return english, chosen

        def translate(texts: list[str]) -> list[str]:
            self.translated.append(len(texts))
            return self.translator(texts)

        def fake_sync(hebrew, english_cues, notify):
            model = SyncModel(1.0, 1000.0, (), 0.0, 0.0, 0.0)
            return [cue.shifted(1.0, 1000) for cue in hebrew], model

        with (
            mock.patch.object(batch, "require_model", self.require_model),
            mock.patch.object(batch, "list_subtitle_tracks", side_effect=probe),
            mock.patch.object(batch, "extract_english_srt", side_effect=extract),
            mock.patch.object(batch, "synchronize", side_effect=fake_sync),
            mock.patch.object(batch, "translate_hebrew", side_effect=translate),
        ):
            return batch.run(
                self.videos, self.subs, True, self.log.append, self.progress.append
            )

    def test_partial_season_skips_and_replaces_per_file(self) -> None:
        for n in (1, 2, 3):
            (self.videos / f"Show.S01E0{n}.mkv").touch()
        (self.videos / "Show.S01E01.srt").write_text("old subtitle")
        source = (_CUE + "שלום\r\n").encode("cp1255")
        # E05 is from a season pack whose video hasn't downloaded yet.
        for n in (1, 2, 5):
            (self.subs / f"show.s01e0{n}.heb.srt").write_bytes(source)

        result = self.run_batch()

        self.assertEqual([bool(job.error) for job in result.jobs], [False, True])
        moved = (self.videos / "Show.S01E01.srt").read_text(encoding="utf-8")
        self.assertIn("00:00:02,000 --> 00:00:03,000", moved)
        self.assertIn("שלום", moved)
        # The failed episode stays, unsynced, under its own name; E05 untouched.
        self.assertEqual(
            sorted(path.name for path in self.subs.iterdir()),
            ["show.s01e02.heb.srt", "show.s01e05.heb.srt"],
        )
        self.assertEqual((self.subs / "show.s01e05.heb.srt").read_bytes(), source)
        self.assertIn(
            "00:00:01,000", (self.subs / "show.s01e02.heb.srt").read_text("utf-8")
        )
        self.assertFalse((self.videos / "Show.S01E03.srt").exists())
        summary = result.summary()
        self.assertIn("Show.S01E03.mkv: no subtitle", summary)
        self.assertIn("show.s01e05.heb.srt: no video", summary)
        self.assertIn("Show.S01E02.mkv: not synced: no English track", summary)
        self.assertTrue(
            any("kept as 'Show.S01E01.srt.bak'" in line for line in self.log)
        )
        self.assertEqual(
            (self.videos / "Show.S01E01.srt.bak").read_text(), "old subtitle"
        )
        self.assertEqual(self.progress, sorted(self.progress))
        self.assertEqual(self.progress[-1], 1.0)
        # E02 failed at ffprobe, before anything was translated for it.
        self.assertEqual(self.translated, [1])

    def test_misnumbered_subtitle_is_named_in_the_summary(self) -> None:
        # Equal counts, but the release numbered E03 as E04 (and E04's video has
        # another show's name). Nothing may be dropped quietly.
        for n in (1, 3):
            (self.videos / f"Show.S01E0{n}.mkv").touch()
        (self.videos / "Other.S01E05.mkv").touch()
        for n in (1, 4, 5):
            (self.subs / f"Show.S01E0{n}.srt").write_bytes((_CUE + "שלום\r\n").encode())

        summary = self.run_batch().summary()
        self.assertIn("2 file(s) had no partner", summary)
        self.assertIn("Show.S01E03.mkv: no subtitle", summary)
        self.assertIn("Show.S01E04.srt: no video", summary)
        self.assertIn("Other.S01E05.mkv: show name differs: 'Show.S01E05.srt'", summary)
        self.assertTrue((self.subs / "Show.S01E04.srt").exists())

    def test_damaged_model_files_are_model_errors(self) -> None:
        with TemporaryDirectory() as directory:
            model = Path(directory)
            (model / "model.bin").write_bytes(b"")
            with self.assertRaisesRegex(LocalModelError, "missing tokenizer.json"):
                translate_hebrew_local(["שלום"], model_dir=model)
            (model / "tokenizer.json").write_text("{truncated")
            with self.assertRaisesRegex(LocalModelError, "Could not load"):
                translate_hebrew_local(["שלום"], model_dir=model)

    def test_missing_model_stops_the_run_before_any_change(self) -> None:
        (self.videos / "Show.S01E01.mkv").touch()
        source = (_CUE + "שלום\r\n").encode("cp1255")
        (self.subs / "Show.S01E01.srt").write_bytes(source)

        def missing() -> None:
            raise LocalModelError("model missing")

        self.require_model = missing
        with self.assertRaisesRegex(LocalModelError, "model missing"):
            self.run_batch()
        self.assertEqual((self.subs / "Show.S01E01.srt").read_bytes(), source)

    def test_model_failure_mid_run_stops_instead_of_repeating(self) -> None:
        for n in (1, 3):
            (self.videos / f"Show.S01E0{n}.mkv").touch()
            (self.subs / f"Show.S01E0{n}.srt").write_bytes((_CUE + "שלום\r\n").encode())

        (self.videos / "Show.S01E05.mkv").touch()
        (self.subs / "Show.S01E05.srt").write_bytes((_CUE + "שלום\r\n").encode())

        def broken(texts: list[str]) -> list[str]:
            if self.translated[1:]:  # the second episode on (e.g. out of RAM)
                raise LocalModelError("model.bin is damaged")
            return texts

        self.translator = broken
        summary = self.run_batch().summary()
        self.assertEqual(self.translated, [1, 1])  # the third episode was not tried
        # The episode synced before the failure is still renamed and moved.
        self.assertTrue((self.videos / "Show.S01E01.srt").exists())
        self.assertEqual(
            sorted(path.name for path in self.subs.iterdir()),
            ["Show.S01E03.srt", "Show.S01E05.srt"],
        )
        self.assertIn("Show.S01E03.mkv: not synced: model.bin is damaged", summary)
        self.assertIn("Show.S01E05.mkv: not synced: model.bin is damaged", summary)

    def test_unreadable_bytes_keep_the_original_and_reach_the_summary(self) -> None:
        (self.videos / "Show.S01E01.mkv").touch()
        source = (_CUE + "שלום\r\n").encode("cp1255") + b"\xff\r\n"
        (self.subs / "Show.S01E01.srt").write_bytes(source)

        summary = self.run_batch().summary()
        self.assertIn("worth a look", summary)
        self.assertIn("1 unreadable byte(s) became �", summary)
        self.assertEqual((self.subs / "Show.S01E01.srt.orig").read_bytes(), source)
        self.assertTrue((self.videos / "Show.S01E01.srt").exists())

    def test_unpairable_folders_fail_before_any_change(self) -> None:
        for name in ("Movie A.mkv", "Movie B.mkv"):
            (self.videos / name).touch()
        source = (_CUE + "שלום\r\n").encode("cp1255")
        (self.subs / "movie.srt").write_bytes(source)

        with self.assertRaisesRegex(ValueError, "2 video.*1 subtitle"):
            self.run_batch()
        self.assertEqual((self.subs / "movie.srt").read_bytes(), source)


if __name__ == "__main__":
    unittest.main()
