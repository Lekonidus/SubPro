"""Small, dependency-light SRT reader and writer."""

from __future__ import annotations

import os
import re
import tempfile
from dataclasses import dataclass, replace
from pathlib import Path

import chardet

_TIMESTAMP = re.compile(
    r"(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})\s*-->\s*"
    r"(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})(.*)"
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
    # A short fraction is still a fraction of a second: ",5" and ",50" are 500ms.
    hours, minutes, seconds = map(int, values[:3])
    millis = int(values[3].ljust(3, "0"))
    return ((hours * 60 + minutes) * 60 + seconds) * 1000 + millis


_HEBREW_LETTER = re.compile(r"[\u05d0-\u05ea]")
_HEBREW_WORD = re.compile(r"[\u05d0-\u05ea]{2,}")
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
    _replace_text(path, data.decode(encoding), newline="")
    return encoding


def _is_index(line: str) -> bool:
    return line.isascii() and line.isdigit()


def parse_srt(text: str) -> list[Cue]:
    """Parse SRT line by line so malformed files lose no text.

    Handles blank lines inside a cue and cues with no blank line between them.
    Raises ValueError on an unreadable timing line instead of dropping the cue,
    because callers overwrite the source file with what this returns.
    """
    text = text.replace("\r\n", "\n").replace("\r", "\n").lstrip("\ufeff")
    cues: list[Cue] = []
    timing: re.Match[str] | None = None
    index = 0
    lines: list[str] = []

    def finish() -> None:
        if timing is not None:
            cues.append(
                Cue(
                    index=index,
                    start_ms=_to_ms(timing.groups()[:4]),
                    end_ms=_to_ms(timing.groups()[4:8]),
                    text="\n".join(line for line in lines if line.strip()).strip(),
                    settings=timing.group(9).strip(),
                )
            )

    for number, raw in enumerate(text.split("\n"), 1):
        line = raw.rstrip()
        match = _TIMESTAMP.fullmatch(line.strip())
        if match is None:
            if "-->" in line:
                raise ValueError(
                    f"Unreadable subtitle timing on line {number}: {line!r}"
                )
            lines.append(line)
            continue
        while lines and not lines[-1].strip():
            lines.pop()
        # The number just above a timing line is that cue's index, even when the
        # file forgot the blank line separating it from the previous cue's text.
        next_index = len(cues) + (2 if timing else 1)
        if lines and _is_index(lines[-1].strip()):
            next_index = int(lines.pop().strip())
        finish()
        timing, index, lines = match, next_index, []
    finish()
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


def _replace_text(path: Path, text: str, newline: str | None) -> None:
    """Write text beside path, then rename over it so readers never see half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    # Temporary files are created private, so keep whatever the media player and
    # library already rely on instead of tightening permissions on every write.
    mode = path.stat().st_mode & 0o777 if path.exists() else None
    temporary_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline=newline,
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as temporary:
            temporary.write(text)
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


def write_srt(path: str | Path, cues: list[Cue]) -> None:
    _replace_text(Path(path), render_srt(cues), newline="\n")
