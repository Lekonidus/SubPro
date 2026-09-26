"""Small, dependency-light SRT reader and writer."""

from __future__ import annotations

import os
import re
import tempfile
from dataclasses import dataclass, replace
from pathlib import Path

import chardet

_TIMESTAMP = re.compile(
    r"(\d{1,2}):(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*"
    r"(\d{1,2}):(\d{2}):(\d{2})[,.](\d{3})(.*)"
)


@dataclass(frozen=True, slots=True)
class Cue:
    index: int
    start_ms: int
    end_ms: int
    text: str
    settings: str = ""

    def shifted(self, scale: float, offset_ms: float) -> Cue:
        start = max(0, round(scale * self.start_ms + offset_ms))
        end = max(start + 1, round(scale * self.end_ms + offset_ms))
        return replace(self, start_ms=start, end_ms=end)


def _to_ms(values: tuple[str, ...]) -> int:
    hours, minutes, seconds, millis = map(int, values)
    return ((hours * 60 + minutes) * 60 + seconds) * 1000 + millis


_HEBREW_LETTER = re.compile(r"[א-ת]")
_HEBREW_WORD = re.compile(r"[א-ת]{2,}")
_HEBREW_ENCODINGS = {"iso-8859-8", "iso8859-8", "iso-8859-8-i", "windows-1255"}


def _looks_hebrew(text: str) -> bool:
    # Real Hebrew letters come in words; accented Latin decoded as cp1255 gives
    # isolated letters between ASCII ones ("Déjà" -> "Dיjא").
    letters = len(_HEBREW_LETTER.findall(text))
    in_words = sum(len(word) for word in _HEBREW_WORD.findall(text))
    return letters > 0 and in_words >= 0.8 * letters


def detect_encoding(data: bytes) -> str:
    if data.startswith(b"\xef\xbb\xbf"):
        return "utf-8-sig"
    try:
        data.decode("utf-8")
        return "utf-8"
    except UnicodeDecodeError:
        pass
    # chardet guesses near-randomly on short files (KZ1048, MacCyrillic, ...) and
    # labels Hebrew as ISO-8859-8, which lacks the …, “” and nikud that cp1255
    # subtitles use, so prefer cp1255 whenever the text is plausibly Hebrew.
    guess = (chardet.detect(data).get("encoding") or "").lower()
    try:
        text = data.decode("cp1255")
    except UnicodeDecodeError:
        return guess or "cp1255"
    if not guess or guess in _HEBREW_ENCODINGS or _looks_hebrew(text):
        return "cp1255"
    return guess


def convert_to_utf8(path: str | Path) -> str | None:
    """Rewrite a file as UTF-8; return its old encoding, or None if already UTF-8."""
    path = Path(path)
    data = path.read_bytes()
    encoding = detect_encoding(data)
    if encoding == "utf-8":
        return None
    # Decode before opening for write so a failed decode never truncates the file.
    path.write_text(data.decode(encoding), encoding="utf-8", newline="")
    return encoding


def parse_srt(text: str) -> list[Cue]:
    text = text.replace("\r\n", "\n").replace("\r", "\n").lstrip("\ufeff")
    cues: list[Cue] = []
    for block in re.split(r"\n[ \t]*\n", text.strip()):
        lines = block.splitlines()
        timing_index = next((i for i, line in enumerate(lines) if "-->" in line), None)
        if timing_index is None:
            continue
        match = _TIMESTAMP.fullmatch(lines[timing_index].strip())
        if not match:
            continue
        try:
            index = int(lines[0].strip()) if timing_index else len(cues) + 1
        except ValueError:
            index = len(cues) + 1
        cues.append(
            Cue(
                index=index,
                start_ms=_to_ms(match.groups()[:4]),
                end_ms=_to_ms(match.groups()[4:8]),
                text="\n".join(lines[timing_index + 1 :]).strip(),
                settings=match.group(9).strip(),
            )
        )
    return cues


def load_srt(path: str | Path) -> list[Cue]:
    data = Path(path).read_bytes()
    return parse_srt(data.decode(detect_encoding(data), errors="replace"))


def _timestamp(milliseconds: int) -> str:
    milliseconds = max(0, milliseconds)
    hours, remainder = divmod(milliseconds, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    seconds, millis = divmod(remainder, 1000)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d},{millis:03d}"


def render_srt(cues: list[Cue]) -> str:
    blocks = []
    for index, cue in enumerate(cues, 1):
        settings = f" {cue.settings}" if cue.settings else ""
        blocks.append(
            f"{index}\n{_timestamp(cue.start_ms)} --> {_timestamp(cue.end_ms)}"
            f"{settings}\n{cue.text}"
        )
    return "\n\n".join(blocks) + ("\n" if blocks else "")


def write_srt(path: str | Path, cues: list[Cue]) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Temporary files are created private, so keep whatever the media player and
    # library already rely on instead of tightening permissions on every write.
    mode = path.stat().st_mode & 0o777 if path.exists() else None
    temporary_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as temporary:
            temporary.write(render_srt(cues))
            temporary.flush()
            temporary_name = temporary.name
        if mode is None:
            umask = os.umask(0)
            os.umask(umask)
            mode = 0o666 & ~umask
        os.chmod(temporary_name, mode)
        Path(temporary_name).replace(path)
    finally:
        if temporary_name:
            Path(temporary_name).unlink(missing_ok=True)
