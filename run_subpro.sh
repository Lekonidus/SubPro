#!/usr/bin/env bash
# Launch SubPro GUI
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"
if [[ ! -d .venv ]]; then
  # Standalone Pythons (mise, uv) bundle a Tk without font support, which
  # renders the GUI in a bitmap font with missing symbols; prefer the distro's.
  PYTHON=python3
  if /usr/bin/python3 -c 'import tkinter' 2>/dev/null; then
    PYTHON=/usr/bin/python3
  fi
  "$PYTHON" -m venv .venv
fi
# Install when requirements.txt changed since the last install (a probe of a
# hand-kept import list misses an added dependency), or when the venv can't
# import them (after a Python upgrade the packages, pip included, sit in the old
# lib/python3.X, so pip is restored first).
if ! .venv/bin/python -c 'import chardet, ctranslate2, huggingface_hub, rapidfuzz, tokenizers' 2>/dev/null \
  || [[ requirements.txt -nt .venv/.requirements-installed ]]; then
  .venv/bin/python -m pip --version >/dev/null 2>&1 || .venv/bin/python -m ensurepip --upgrade
  .venv/bin/python -m pip install -r requirements.txt
  touch .venv/.requirements-installed
fi
exec .venv/bin/python subtitle_processor_gui.py "$@"
