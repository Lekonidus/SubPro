#!/usr/bin/env python3
"""Download the pinned, pre-converted NLLB model used by SubPro."""

from __future__ import annotations

from huggingface_hub import snapshot_download

from local_nllb import MODEL_DIR, MODEL_REPOSITORY, MODEL_REVISION

MODEL_FILES = (
    "README.md",
    "config.json",
    "generation_config.json",
    "model.bin",
    "shared_vocabulary.json",
    "special_tokens_map.json",
    "tokenizer.json",
    "tokenizer_config.json",
)


def main() -> None:
    MODEL_DIR.parent.mkdir(parents=True, exist_ok=True)
    print(f"Installing {MODEL_REPOSITORY}@{MODEL_REVISION[:12]} into {MODEL_DIR}")
    snapshot_download(
        repo_id=MODEL_REPOSITORY,
        revision=MODEL_REVISION,
        local_dir=MODEL_DIR,
        allow_patterns=list(MODEL_FILES),
    )
    missing = [name for name in MODEL_FILES if not (MODEL_DIR / name).is_file()]
    if missing:
        raise RuntimeError(
            f"Model download is incomplete; missing: {', '.join(missing)}"
        )
    print("Local NLLB model is ready.")


if __name__ == "__main__":
    main()
