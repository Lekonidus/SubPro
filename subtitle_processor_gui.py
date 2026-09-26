#!/usr/bin/env python3
"""SubPro — Subtitle UTF-8 converter & renamer (GUI)."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import tomllib

# Prefer the project venv. mise/system python may share the same binary path
# as .venv/bin/python, so compare sys.prefix — not the resolved executable.
_ROOT = Path(__file__).resolve().parent
_VENV_DIR = _ROOT / ".venv"
_VENV_PYTHON = _VENV_DIR / "bin" / "python"
if _VENV_PYTHON.exists() and Path(sys.prefix).resolve() != _VENV_DIR.resolve():
    os.execv(str(_VENV_PYTHON), [str(_VENV_PYTHON), *sys.argv])

import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

try:
    from extract_english import extract_english_srt
    from rename_subtitles import (
        collect_subtitles,
        collect_videos,
        pair_files,
        plan_renames,
    )
    from srt_io import convert_to_utf8, load_srt, write_srt
    from sync_align import synchronize
except ModuleNotFoundError:
    sys.stderr.write(
        "A SubPro dependency is missing. From the SubPro folder run:\n"
        "  python3 -m venv .venv && .venv/bin/pip install -r requirements.txt\n"
        "Or launch with: ./run_subpro.sh\n"
    )
    sys.exit(1)


# Fallback when not running on Omarchy: a plain dark palette with the same keys.
DEFAULT_PALETTE = {
    "accent": "#7aa2f7",
    "selection": "#2e3c64",
    "muted": "#565f89",
    "background": "#1a1b26",
    "dark_background": "#16161e",
    "lighter_background": "#24283b",
    "foreground": "#c0caf5",
    "dark_foreground": "#a9b1d6",
    "bright_foreground": "#e0e6ff",
    "red": "#f7768e",
    "green": "#9ece6a",
    "cyan": "#7dcfff",
    "bright_yellow": "#e0af68",
}
OMARCHY_COLORS = Path.home() / ".local/state/omarchy/current/theme/colors.toml"


def load_palette() -> dict[str, str]:
    """Colors of the active Omarchy theme, falling back to a default dark palette."""
    palette = dict(DEFAULT_PALETTE)
    try:
        theme = tomllib.loads(OMARCHY_COLORS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return palette
    palette.update({key: value for key, value in theme.items() if key in palette})
    return palette


def load_font_family() -> str:
    try:
        result = subprocess.run(
            ["omarchy", "font", "current"],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return "monospace"
    return result.stdout.strip() or "monospace"


def apply_theme(root: tk.Tk) -> dict[str, str]:
    """Style Tk/ttk like the rest of the Omarchy desktop: flat, dark, monospace."""
    c = load_palette()
    family = load_font_family()
    c["font"] = family
    font = (family, 10)

    root.configure(background=c["background"])
    # Classic Tk widgets, including the folder picker and message boxes.
    for pattern, value in {
        "*Font": font,
        "*Background": c["background"],
        "*Foreground": c["foreground"],
        "*activeBackground": c["selection"],
        "*activeForeground": c["bright_foreground"],
        "*selectBackground": c["selection"],
        "*selectForeground": c["bright_foreground"],
        "*insertBackground": c["foreground"],
        "*highlightColor": c["accent"],
        "*highlightBackground": c["background"],
        "*troughColor": c["dark_background"],
        "*Entry.Background": c["dark_background"],
        "*Listbox.Background": c["dark_background"],
        "*Text.Background": c["dark_background"],
        "*Button.relief": "flat",
    }.items():
        root.option_add(pattern, value)

    style = ttk.Style(root)
    style.theme_use("clam")
    flat = {
        "bordercolor": c["muted"],
        "lightcolor": c["background"],
        "darkcolor": c["background"],
    }
    style.configure(
        ".",
        background=c["background"],
        foreground=c["foreground"],
        fieldbackground=c["dark_background"],
        font=font,
        troughcolor=c["dark_background"],
        focuscolor=c["accent"],
        selectbackground=c["selection"],
        selectforeground=c["bright_foreground"],
        **flat,
    )
    style.configure(
        "TLabelframe",
        background=c["background"],
        relief="solid",
        borderwidth=1,
        bordercolor=c["muted"],
    )
    style.configure(
        "TLabelframe.Label",
        background=c["background"],
        foreground=c["accent"],
        font=(family, 10, "bold"),
    )
    style.configure(
        "TEntry",
        fieldbackground=c["dark_background"],
        foreground=c["foreground"],
        insertcolor=c["foreground"],
        padding=6,
        **flat,
    )
    style.map(
        "TEntry",
        bordercolor=[("focus", c["accent"])],
        lightcolor=[("focus", c["accent"])],
    )
    style.configure(
        "TButton",
        background=c["lighter_background"],
        foreground=c["foreground"],
        padding=(14, 6),
        relief="flat",
        **flat,
    )
    style.map(
        "TButton",
        background=[
            ("disabled", c["background"]),
            ("pressed", c["accent"]),
            ("active", c["selection"]),
        ],
        foreground=[("disabled", c["muted"]), ("pressed", c["dark_background"])],
        bordercolor=[("focus", c["accent"])],
    )
    style.configure(
        "Accent.TButton",
        background=c["accent"],
        foreground=c["dark_background"],
        font=(family, 10, "bold"),
        bordercolor=c["accent"],
        lightcolor=c["accent"],
        darkcolor=c["accent"],
    )
    style.map(
        "Accent.TButton",
        background=[
            ("disabled", c["lighter_background"]),
            ("pressed", c["selection"]),
            ("active", c["bright_foreground"]),
        ],
        foreground=[("disabled", c["muted"])],
    )
    style.configure(
        "TCheckbutton",
        background=c["background"],
        foreground=c["foreground"],
        indicatorbackground=c["dark_background"],
        indicatorforeground=c["accent"],
        indicatorrelief="flat",
        upperbordercolor=c["muted"],
        lowerbordercolor=c["muted"],
    )
    style.map(
        "TCheckbutton",
        background=[("active", c["background"])],
        foreground=[("active", c["bright_foreground"])],
        indicatorbackground=[("active", c["lighter_background"])],
    )
    style.configure(
        "Horizontal.TProgressbar",
        background=c["accent"],
        troughcolor=c["dark_background"],
        bordercolor=c["muted"],
        lightcolor=c["accent"],
        darkcolor=c["accent"],
        thickness=6,
    )
    for scrollbar in ("Vertical.TScrollbar", "Horizontal.TScrollbar"):
        style.configure(
            scrollbar,
            background=c["lighter_background"],
            troughcolor=c["dark_background"],
            arrowcolor=c["foreground"],
            gripcount=0,
            relief="flat",
            **flat,
        )
        style.map(scrollbar, background=[("active", c["selection"])])
    return c


LOG_COLORS = {"ok": "green", "error": "red", "warn": "bright_yellow", "step": "cyan"}
LOG_SYMBOLS = {"ok": "✓", "error": "✗", "warn": "⚠", "step": "→[="}


class SubtitleProcessorGUI:
    def __init__(self, root: tk.Tk, colors: dict[str, str] | None = None) -> None:
        self.root = root
        self.colors = colors or apply_theme(root)
        self.root.title("SubPro — Subtitle UTF-8 Converter & Renamer")
        self.root.geometry("640x520")
        self.root.minsize(520, 420)

        self.video_folder = tk.StringVar()
        self.subtitle_folder = tk.StringVar()
        self.sync_enabled = tk.BooleanVar(value=True)
        self.is_processing = False

        self.create_widgets()

    def create_widgets(self) -> None:
        c = self.colors
        header = tk.Frame(self.root, background=c["background"])
        header.pack(fill=tk.X, padx=20, pady=(16, 0))
        tk.Label(
            header,
            text="SubPro",
            font=(c["font"], 18, "bold"),
            foreground=c["accent"],
            background=c["background"],
        ).pack(side=tk.LEFT)
        tk.Label(
            header,
            text="convert · sync · rename",
            font=(c["font"], 10),
            foreground=c["muted"],
            background=c["background"],
        ).pack(side=tk.LEFT, padx=(12, 0), pady=(6, 0))

        main_frame = ttk.Frame(self.root, padding="20")
        main_frame.pack(fill=tk.BOTH, expand=True)

        video_frame = ttk.LabelFrame(main_frame, text="Video Folder", padding="10")
        video_frame.pack(fill=tk.X, pady=(0, 10))

        ttk.Entry(video_frame, textvariable=self.video_folder).pack(
            side=tk.LEFT, fill=tk.X, expand=True
        )
        ttk.Button(video_frame, text="Browse", command=self.browse_video_folder).pack(
            side=tk.RIGHT, padx=(10, 0)
        )

        subtitle_frame = ttk.LabelFrame(
            main_frame, text="Subtitle Folder", padding="10"
        )
        subtitle_frame.pack(fill=tk.X, pady=(0, 10))

        ttk.Entry(subtitle_frame, textvariable=self.subtitle_folder).pack(
            side=tk.LEFT, fill=tk.X, expand=True
        )
        ttk.Button(
            subtitle_frame, text="Browse", command=self.browse_subtitle_folder
        ).pack(side=tk.RIGHT, padx=(10, 0))

        ttk.Checkbutton(
            main_frame,
            text="Sync subtitles to video (via embedded English)",
            variable=self.sync_enabled,
        ).pack(anchor=tk.W, pady=(0, 4))

        self.process_button = ttk.Button(
            main_frame,
            text="Process Subtitles",
            command=self.start_processing,
            style="Accent.TButton",
        )
        self.process_button.pack(pady=16)

        self.progress_var = tk.DoubleVar()
        self.progress_bar = ttk.Progressbar(
            main_frame, variable=self.progress_var, maximum=100
        )
        self.progress_bar.pack(fill=tk.X, pady=(0, 10))

        status_frame = ttk.LabelFrame(main_frame, text="Status", padding="10")
        status_frame.pack(fill=tk.BOTH, expand=True)

        text_frame = ttk.Frame(status_frame)
        text_frame.pack(fill=tk.BOTH, expand=True)

        self.status_text = tk.Text(
            text_frame,
            height=12,
            wrap=tk.WORD,
            background=c["dark_background"],
            foreground=c["foreground"],
            insertbackground=c["foreground"],
            selectbackground=c["selection"],
            relief=tk.FLAT,
            borderwidth=0,
            highlightthickness=0,
            padx=10,
            pady=8,
            font=(c["font"], 10),
        )
        # Terminal-style status colors, picked by each line's leading symbol.
        for tag, color in LOG_COLORS.items():
            self.status_text.tag_configure(tag, foreground=c[color])
        scrollbar = ttk.Scrollbar(
            text_frame, orient=tk.VERTICAL, command=self.status_text.yview
        )
        self.status_text.configure(yscrollcommand=scrollbar.set)

        self.status_text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

        ttk.Button(status_frame, text="Clear Status", command=self.clear_status).pack(
            pady=(10, 0)
        )

        self.log_message(
            "Ready. Select video and subtitle folders, then click Process Subtitles."
        )

    def ask_directory(self, title: str, initial: str) -> str:
        # Tk's own picker hard-codes a white file list; zenity gives the native,
        # desktop-themed GTK picker when it is installed.
        if shutil.which("zenity"):
            command = ["zenity", "--file-selection", "--directory", f"--title={title}"]
            if initial:
                command.append(f"--filename={Path(initial).expanduser()}/")
            result = subprocess.run(
                command, capture_output=True, text=True, check=False
            )
            return result.stdout.strip() if result.returncode == 0 else ""
        return filedialog.askdirectory(title=title, initialdir=initial or None)

    def browse_video_folder(self) -> None:
        folder = self.ask_directory("Select Video Folder", self.video_folder.get())
        if folder:
            self.video_folder.set(folder)

    def browse_subtitle_folder(self) -> None:
        folder = self.ask_directory(
            "Select Subtitle Folder", self.subtitle_folder.get()
        )
        if folder:
            self.subtitle_folder.set(folder)

    # The worker thread must not touch Tk widgets; hand every update to the main loop.
    def log_message(self, message: str) -> None:
        self.root.after(0, self._append_log, message)

    def _append_log(self, message: str) -> None:
        symbol = message.lstrip()[:1]
        tag = next((tag for tag in LOG_COLORS if symbol in LOG_SYMBOLS[tag]), "")
        self.status_text.insert(tk.END, f"{message}\n", tag)
        self.status_text.see(tk.END)

    def set_progress(self, value: float) -> None:
        self.root.after(0, self.progress_var.set, value)

    def clear_status(self) -> None:
        self.status_text.delete(1.0, tk.END)

    def start_processing(self) -> None:
        if self.is_processing:
            return

        video = self.video_folder.get().strip()
        subs = self.subtitle_folder.get().strip()

        if not video or not subs:
            messagebox.showerror(
                "Error", "Please select both video and subtitle folders."
            )
            return

        if not os.path.isdir(video):
            messagebox.showerror("Error", "Video folder does not exist.")
            return

        if not os.path.isdir(subs):
            messagebox.showerror("Error", "Subtitle folder does not exist.")
            return

        # Snapshot the inputs so edits to the form mid-run can't redirect the work.
        self.video_dir = Path(video)
        self.subtitle_dir = Path(subs)
        self.sync_on = self.sync_enabled.get()
        self.skipped: set[Path] = set()
        self.is_processing = True
        self.process_button.config(state="disabled")
        self.progress_var.set(0)

        threading.Thread(target=self.process_subtitles, daemon=True).start()

    def process_subtitles(self) -> None:
        try:
            self.log_message("=== Starting Subtitle Processing ===")

            sync_on = self.sync_on
            self.log_message("\nStep 1: Converting subtitles to UTF-8...")
            self.convert_to_utf8()
            self.set_progress(25 if sync_on else 33)

            if sync_on:
                self.log_message("\nStep 2: Syncing subtitles to embedded English...")
                self.sync_subtitles()
                self.set_progress(50)

            step = 3 if sync_on else 2
            self.log_message(
                f"\nStep {step}: Renaming subtitles to match video files..."
            )
            self.rename_subtitles()
            self.set_progress(75 if sync_on else 66)

            step = 4 if sync_on else 3
            self.log_message(
                f"\nStep {step}: Moving subtitles into the video folder..."
            )
            self.move_subtitles_to_video_folder()
            self.set_progress(100)

            if self.skipped:
                names = ", ".join(sorted(video.name for video in self.skipped))
                self.log_message(
                    f"\n⚠ Finished with {len(self.skipped)} skipped: {names}"
                )
                self.root.after(
                    0,
                    lambda: messagebox.showwarning(
                        "Finished with skipped files",
                        f"{len(self.skipped)} subtitle(s) could not be synced and "
                        "were left unchanged in the subtitle folder:\n" + names,
                    ),
                )
                return

            self.log_message("\n✓ Processing complete!")
            self.root.after(
                0,
                lambda: messagebox.showinfo(
                    "Success",
                    "Subtitle processing completed successfully!\n"
                    "Subtitle files were moved into the video folder.",
                ),
            )

        except Exception as error:  # noqa: BLE001 - GUI boundary reports all failures
            error_message = str(error)
            self.log_message(f"\n✗ Error during processing: {error_message}")
            self.root.after(
                0,
                lambda: messagebox.showerror(
                    "Error", f"Processing failed: {error_message}"
                ),
            )

        finally:
            self.root.after(0, self._finish_processing)

    def _finish_processing(self) -> None:
        self.is_processing = False
        self.process_button.config(state="normal")

    def convert_to_utf8(self) -> None:
        srt_files = collect_subtitles(self.subtitle_dir)

        if not srt_files:
            self.log_message("No SRT files found in subtitle folder.")
            return

        self.log_message(f"Found {len(srt_files)} SRT files to process.")

        converted_count = 0
        already_utf8_count = 0
        failed_count = 0

        for i, file_path in enumerate(srt_files):
            try:
                detected = convert_to_utf8(file_path)

                if detected is None:
                    self.log_message(f"✓ '{file_path.name}' is already UTF-8")
                    already_utf8_count += 1
                else:
                    self.log_message(
                        f"→ Converted '{file_path.name}' from {detected} to UTF-8"
                    )
                    converted_count += 1

            except (OSError, UnicodeError) as error:
                self.log_message(f"✗ Failed to convert '{file_path.name}': {error}")
                failed_count += 1

            share = 25 if self.sync_on else 33
            self.set_progress((i + 1) / len(srt_files) * share)

        self.log_message(
            f"UTF-8 Conversion Summary: {converted_count} converted, "
            f"{already_utf8_count} already UTF-8, {failed_count} failed"
        )

    def paired_files(self) -> list[tuple[Path, Path]]:
        videos = collect_videos(self.video_dir)
        subtitles = collect_subtitles(self.subtitle_dir)
        self.log_message(
            f"Found {len(videos)} video files and {len(subtitles)} subtitle files"
        )
        return pair_files(videos, subtitles)

    def sync_subtitles(self) -> None:
        pairs = self.paired_files()
        completed = 0
        for index, (video, subtitle) in enumerate(pairs):
            self.log_message(
                f"[{index + 1}/{len(pairs)}] '{subtitle.name}' → '{video.name}'"
            )
            # One bad video (no English track, too few matches) must not stop the
            # batch; its subtitle is left untouched and skipped by later steps.
            try:
                english_path, track = extract_english_srt(video)
                self.log_message(
                    f"  Matching against {track.title or track.language} "
                    "(translating, about a minute)..."
                )
                synced, model = synchronize(
                    load_srt(subtitle),
                    load_srt(english_path),
                    notify=lambda message: self.log_message(f"  {message}"),
                )
                write_srt(subtitle, synced)
            except Exception as error:  # noqa: BLE001 - reported per file
                self.skipped.add(video)
                self.log_message(f"  ✗ Skipped, left unchanged: {error}")
            else:
                completed += 1
                self.log_message(
                    f"  ✓ Shifted by {model.offset_ms / 1000:+.3f}s "
                    f"(scale={model.scale:.8f}) from {len(model.anchors)} matched "
                    f"lines, uncertainty ±{model.offset_error_ms:.0f}ms"
                )
            self.set_progress(25 + (index + 1) / len(pairs) * 25)
        self.log_message(
            f"Sync Summary: {completed} synchronized, {len(self.skipped)} skipped"
        )

    def rename_subtitles(self) -> None:
        pairs = [
            (video, subtitle)
            for video, subtitle in self.paired_files()
            if video not in self.skipped
        ]
        try:
            renames = plan_renames(pairs, self.subtitle_dir)
        except ValueError as error:
            self.log_message(f"✗ Error: {error}")
            raise RuntimeError(f"{error}; nothing was renamed") from error

        renamed_count = 0
        failed_count = 0

        for i, (subtitle_file, new_path) in enumerate(renames):
            new_name = new_path.name

            try:
                if subtitle_file.name != new_name:
                    subtitle_file.rename(new_path)
                    self.log_message(
                        f"→ Renamed '{subtitle_file.name}' to '{new_name}'"
                    )
                    renamed_count += 1
                else:
                    self.log_message(
                        f"✓ '{subtitle_file.name}' already has correct name"
                    )
            except OSError as error:
                self.log_message(f"⚠ Error renaming '{subtitle_file.name}': {error}")
                failed_count += 1

            start = 50 if self.sync_on else 33
            end = 75 if self.sync_on else 66
            self.set_progress(start + ((i + 1) / len(renames) * (end - start)))

        if failed_count:
            raise RuntimeError(
                f"Rename failed for {failed_count} subtitle file(s); "
                "not moving files to the video folder."
            )

        self.log_message(
            f"Rename Summary: {renamed_count} renamed, {failed_count} failed"
        )

    def move_subtitles_to_video_folder(self) -> None:
        """Cut renamed .srt files from the subtitle folder into the video folder."""
        video_folder = self.video_dir.resolve()
        subtitle_folder = self.subtitle_dir.resolve()

        if video_folder == subtitle_folder:
            self.log_message(
                "Subtitle folder is already the video folder; nothing to move."
            )
            return

        skipped_names = {video.name for video in self.skipped}
        video_files = [
            video
            for video in collect_videos(video_folder)
            if video.name not in skipped_names
        ]

        moved_count = 0
        failed_count = 0

        for i, video_file in enumerate(video_files):
            src = subtitle_folder / f"{video_file.stem}.srt"
            dest = video_folder / src.name

            if not src.exists():
                self.log_message(f"⚠ Expected subtitle missing: '{src.name}'")
                failed_count += 1
                continue

            # Copy beside the destination, then rename over it: works across
            # devices (local → NAS) and never deletes the old subtitle before the
            # new one is fully in place.
            partial = dest.with_name(f".{dest.name}.part")
            try:
                shutil.copyfile(src, partial)
                partial.replace(dest)
                src.unlink()
                self.log_message(f"→ Moved '{src.name}' → '{video_folder}'")
                moved_count += 1
            except OSError as error:
                self.log_message(f"⚠ Error moving '{src.name}': {error}")
                failed_count += 1
            finally:
                partial.unlink(missing_ok=True)

            start = 75 if self.sync_on else 66
            self.set_progress(
                start + ((i + 1) / max(len(video_files), 1) * (100 - start))
            )

        self.log_message(f"Move Summary: {moved_count} moved, {failed_count} failed")
        if failed_count:
            raise RuntimeError(
                f"Failed to move {failed_count} subtitle file(s) into the video folder."
            )


def main() -> None:
    root = tk.Tk()
    root.title("SubPro")
    SubtitleProcessorGUI(root)
    root.mainloop()


if __name__ == "__main__":
    main()
