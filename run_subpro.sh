#!/usr/bin/env bash
# Launch SubPro GUI
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"
if [[ ! -d .venv ]]; then
  python3 -m venv .venv
fi
if ! .venv/bin/python -c 'import chardet, ctranslate2, huggingface_hub, rapidfuzz, tokenizers' 2>/dev/null; then
  .venv/bin/pip install -r requirements.txt
fi
exec .venv/bin/python subtitle_processor_gui.py "$@"
