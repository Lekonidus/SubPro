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
if ! .venv/bin/python -c 'import chardet, ctranslate2, huggingface_hub, rapidfuzz, tokenizers' 2>/dev/null; then
  .venv/bin/pip install -r requirements.txt
fi
exec .venv/bin/python subtitle_processor_gui.py "$@"
