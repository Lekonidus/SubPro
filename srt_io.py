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


_UNDECODED = re.compile(r"[\udc80-\udcff]")


def _decode_cp1255(line: bytes) -> str:
    """cp1255 as Windows and browsers read it; U+FFFD for bytes it leaves undefined.

    Python's cp1255 codec lacks 0xCA, which Windows-1255 (and the WHATWG encoding
    standard) map to U+05BA HEBREW POINT HOLAM HASER FOR VAV, a vowel point used
    in subtitles with nikud (songs, children's shows).
    """
    text = line.decode("cp1255", errors="surrogateescape").replace("\udcca", "\u05ba")
    return _UNDECODED.sub("\ufffd", text)


def _decode_lines(data: bytes) -> tuple[str, int, bool]:
    """Decode each line as UTF-8 when it is valid UTF-8, else as cp1255.

    Returns the text, how many bytes cp1255 could not decode (replaced with
    U+FFFD) and whether any line was UTF-8 with non-ASCII text in it.
    A file-wide decode would let one stray byte, or a UTF-8 credits line pasted
    above a cp1255 body, hand the whole file to chardet's guess (MacCyrillic,
    KZ1048, ...), which turns every Hebrew letter into Cyrillic.
    """
    lines = []
    unreadable = 0
    utf8_lines = False
    for line in data.splitlines(keepends=True):
        try:
            text = line.decode("utf-8")
            utf8_lines = utf8_lines or not line.isascii()
        except UnicodeDecodeError:
            text = _decode_cp1255(line)
            unreadable += text.count("\ufffd")
        lines.append(text)
    return "".join(lines), unreadable, utf8_lines


def decode_subtitle(data: bytes) -> tuple[str, str]:
    """Return the text and a label for the encoding it was read as.

    Raises UnicodeError when the bytes are neither UTF-8, nor plausibly Hebrew,
    nor decodable as chardet's guess, so callers leave the file untouched.
    """
    if data.startswith(b"\xef\xbb\xbf"):
        return data.decode("utf-8-sig"), "utf-8-sig"
    try:
        return data.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        pass
    # chardet guesses near-randomly on short files (KZ1048, MacCyrillic, ...) and
    # labels Hebrew as ISO-8859-8, which lacks the …, “” and nikud that cp1255
    # subtitles use, so prefer cp1255 whenever the text is plausibly Hebrew.
    text, unreadable, utf8_lines = _decode_lines(data)
    guess = (chardet.detect(data).get("encoding") or "").lower()
    # Cyrillic or Greek read as cp1255 also forms Hebrew-looking words, but hits
    # the bytes cp1255 leaves undefined on almost every line; real Hebrew rarely does.
    high = sum(byte >= 0x80 for byte in data)
    mostly_readable = unreadable <= max(2, high // 100)
    if not guess or guess in _HEBREW_ENCODINGS or (
        mostly_readable and _looks_hebrew(text)
    ):
        label = "cp1255"
        if utf8_lines:
            label += " mixed with UTF-8 lines"
        if unreadable:
            label += f", {unreadable} unreadable byte(s) replaced with �"
        return text, label
    try:
        return data.decode(guess), guess
    except (LookupError, UnicodeError) as error:
        # chardet 5/6 can name codecs Python lacks (EUC-TW, ISO-2022-CN).
        raise UnicodeError(
            f"unknown text encoding (chardet guessed {guess})"
        ) from error


@dataclass(frozen=True, slots=True)
class Conversion:
    encoding: str  # what the file was read as, e.g. "cp1255"
    replaced: int = 0  # bytes no encoding could read, now U+FFFD (�)
    backup: Path | None = None  # the original bytes, kept whenever replaced > 0


def convert_to_utf8(path: str | Path) -> Conversion | None:
    """Rewrite a file as UTF-8; None if it already is.

    When some bytes can't be read, the original is first copied to
    `<name>.orig` (never overwritten), so the repair can be redone by hand.
    """
    path = Path(path)
    data = path.read_bytes()
    text, encoding = decode_subtitle(data)
    if encoding == "utf-8":
        return None
    replaced = text.count("\ufffd")
    backup = None
    if replaced:
        backup = path.with_name(f"{path.name}.orig")
        if not backup.exists():
            backup.write_bytes(data)
    _replace_text(path, text, newline="")
    return Conversion(encoding, replaced, backup)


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
    text, _ = decode_subtitle(Path(path).read_bytes())
    return parse_srt(text)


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
