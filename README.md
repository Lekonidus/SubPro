# SubPro

SubPro converts SRT files to UTF-8, synchronizes Hebrew subtitles to the
English subtitle track embedded in a video, and renames the result to match
the video.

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

## Model provenance

- Repository: `OpenNMT/nllb-200-3.3B-ct2-int8`
- Pinned revision: `28d998cc8548ad62f4f98cf8860928c3af99b97b`
- NLLB license: CC-BY-NC-4.0
- CTranslate2: MIT

The installer downloads only a fixed allowlist of model and tokenizer files
from that exact revision. Runtime model loading uses local files only and does
not execute remote model code.
