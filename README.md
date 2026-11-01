# SubPro

SubPro converts SRT files to UTF-8, synchronizes Hebrew subtitles to the
English subtitle track embedded in a video, and renames the result to match
the video.

## What a GUI run does

1. Pairs every subtitle with a video before changing any file. When the names
   carry episode numbers (`S01E02`, `1x02`) pairing is strict and either side
   may be a subset: videos without a subtitle and subtitles without a video
   (a season pack ahead of the downloads) are left alone, and the closing
   summary lists every one of them. When some files are left without a
   partner, a pair whose show names differ (`Other.Show.S01E02.srt` on
   `The.Show.S01E02.mkv`) is flagged in the summary too; accents, shorter or
   longer forms (`Office` / `The.Office.US`) and non-Latin titles don't count
   as different. Two subtitles for one episode, or a mix of numbered and
   unnumbered subtitles, stop the run.
   Without episode numbers, subtitles pair with videos in name order and there
   must be exactly one per video.
2. Converts each subtitle to UTF-8. Hebrew in the legacy cp1255 encoding is
   read line by line, so one stray byte or a UTF-8 credits line can't turn the
   rest of the file into Cyrillic. A byte that no encoding defines becomes �;
   the original file is then kept as `<name>.srt.orig` in the subtitle folder
   and the closing summary says so.
3. Optionally syncs it to the video's English text track. A track flagged or
   titled "forced" (signs and foreign-language lines only) is used only when
   the video has no other English text track. Matching uses 220 lines spread
   over the film, then every line near the start, the end and any line that
   misses the fit by 5 s or more. If a stretch of lines agrees on a shift of
   its own (a release with a longer opening or an extra scene), that stretch
   is moved by its own shift and the closing summary names it so you can
   check it, along with any lines between it and the rest that match neither
   (a translator credit, a scene the video lacks). A subtitle that can't be
   placed reliably is not synced and stays in the subtitle folder (already
   converted to UTF-8). Without the translation model the run stops before
   any file changes; if the model fails to load midway, syncing stops there,
   episodes already synced are still renamed and moved, and the rest stay in
   the subtitle folder.
4. Renames it to `<video name>.srt` and moves it next to the video. If a
   subtitle with that name is already there, the first one ever replaced is
   kept as `<video name>.srt.bak`.

A file that fails any step stays in the subtitle folder, and the closing
summary says why.

## Local setup

```bash
./run_subpro.sh
```

The launcher creates `.venv` and installs Python dependencies when necessary.
The translation model is installed separately:

```bash
.venv/bin/python install_model.py
```

The model is stored in `models/nllb-200-3.3B-ct2-int8/` inside this project.
It is the pinned `OpenNMT/nllb-200-3.3B-ct2-int8` CTranslate2 conversion of
Meta's NLLB-200 3.3B model. Model files are excluded from Git.

Translation and synchronization are fully local after installation. There are
no translation API calls or rate limits. The model loads into RAM only while a
new subtitle is being translated, unloads afterward, and repeat translations
are read from `~/.cache/subpro/`.

`ffmpeg` and `ffprobe` must be available on `PATH` to extract embedded English
subtitle tracks.

## Command line

```bash
.venv/bin/python sync_subtitles.py VIDEO.mkv HEBREW.srt --report 30
```

The source SRT is overwritten in place so the filename keeps matching the video.
Use `--output FILE.srt` to write the synced result elsewhere instead.

## Tests

```bash
.venv/bin/python -m unittest test_sync
```

The tests need no model, video or ffmpeg.

## Model provenance

- Repository: `OpenNMT/nllb-200-3.3B-ct2-int8`
- Pinned revision: `28d998cc8548ad62f4f98cf8860928c3af99b97b`
- NLLB license: CC-BY-NC-4.0
- CTranslate2: MIT

The installer downloads only a fixed allowlist of model and tokenizer files
from that exact revision. Runtime model loading uses local files only and does
not execute remote model code.
