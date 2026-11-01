"""Offline Hebrew-to-English translation with a project-local NLLB model."""

from __future__ import annotations

import gc
import os
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent
MODEL_DIR = PROJECT_ROOT / "models" / "nllb-200-3.3B-ct2-int8"
MODEL_REPOSITORY = "OpenNMT/nllb-200-3.3B-ct2-int8"
MODEL_REVISION = "28d998cc8548ad62f4f98cf8860928c3af99b97b"
BACKEND_ID = f"tokenizers-greedy-v2:{MODEL_REPOSITORY}@{MODEL_REVISION}"
SOURCE_LANGUAGE = "heb_Hebr"
TARGET_LANGUAGE = "eng_Latn"


class LocalModelError(RuntimeError):
    pass


def require_model(model_dir: Path = MODEL_DIR) -> None:
    missing = [
        name
        for name in ("model.bin", "tokenizer.json")
        if not (model_dir / name).is_file()
    ]
    if missing:
        raise LocalModelError(
            f"Local translation model is incomplete at {model_dir} (missing "
            f"{', '.join(missing)}). Run: .venv/bin/python install_model.py"
        )


def translate_hebrew_local(
    texts: list[str],
    *,
    model_dir: Path = MODEL_DIR,
    beam_size: int = 1,
) -> list[str]:
    # Greedy decoding measures identical sync accuracy to beam search here, because
    # alignment only needs enough word overlap to match lines, and it is ~5x faster.
    """Translate all texts locally, loading and releasing the model for this call."""
    require_model(model_dir)

    try:
        import ctranslate2
        from tokenizers import Tokenizer
    except ModuleNotFoundError as error:
        raise LocalModelError(
            "Local translation dependencies are missing; run "
            ".venv/bin/pip install -r requirements.txt"
        ) from error

    try:
        tokenizer = Tokenizer.from_file(str(model_dir / "tokenizer.json"))
        translator = ctranslate2.Translator(
            str(model_dir),
            device="cpu",
            compute_type="int8",
            inter_threads=1,
            intra_threads=os.cpu_count() or 8,
        )
    except Exception as error:  # noqa: BLE001 - a damaged download or too little RAM
        # Fails the same way for every video, so it stops a batch run.
        raise LocalModelError(
            f"Could not load the translation model at {model_dir}: {error}. "
            "If the download was interrupted, run: .venv/bin/python install_model.py"
        ) from error

    translated: list[str] = []
    try:
        for start in range(0, len(texts), 64):
            batch = texts[start : start + 64]
            nonempty = [(index, text) for index, text in enumerate(batch) if text]
            batch_result = [""] * len(batch)
            if nonempty:
                source_tokens = [
                    [
                        SOURCE_LANGUAGE,
                        *tokenizer.encode(text, add_special_tokens=False).tokens[:253],
                        "</s>",
                    ]
                    for _, text in nonempty
                ]
                results = translator.translate_batch(
                    source_tokens,
                    target_prefix=[[TARGET_LANGUAGE]] * len(source_tokens),
                    beam_size=beam_size,
                    patience=1,
                    max_decoding_length=256,
                    max_batch_size=4096,
                    batch_type="tokens",
                )
                for (index, _), result in zip(nonempty, results):
                    target_tokens = result.hypotheses[0]
                    if target_tokens and target_tokens[0] == TARGET_LANGUAGE:
                        target_tokens = target_tokens[1:]
                    unknown_id = tokenizer.token_to_id("<unk>")
                    target_ids = [
                        token_id
                        for token in target_tokens
                        if (token_id := tokenizer.token_to_id(token)) is not None
                    ]
                    if not target_ids and unknown_id is not None:
                        target_ids = [unknown_id]
                    batch_result[index] = tokenizer.decode(
                        target_ids, skip_special_tokens=True
                    ).strip()
            translated.extend(batch_result)
    finally:
        translator.unload_model(to_cpu=False)
        del translator
        del tokenizer
        gc.collect()
    return translated
