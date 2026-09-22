#!/usr/bin/env python3
"""SubPro — Subtitle UTF-8 converter & renamer (GUI)."""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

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
    import chardet

    from extract_english import extract_english_srt
    from srt_io import load_srt, write_srt
    from sync_align import synchronize
except ModuleNotFoundError:
    sys.stderr.write(
        "A SubPro dependency is missing. From the SubPro folder run:\n"
        "  python3 -m venv .venv && .venv/bin/pip install -r requirements.txt\n"
        "Or launch with: ./run_subpro.sh\n"
    )
    sys.exit(1)

UTF8_ALIASES = {"utf-8", "utf8", "ascii"}
VIDEO_EXTENSIONS = (
    ".m4v",
    ".mkv",
    ".mp4",
    ".avi",
    ".mov",
    ".wmv",
    ".flv",
    ".webm",
    ".mpeg",
    ".mpg",
)


class SubtitleProcessorGUI:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title("SubPro — Subtitle UTF-8 Converter & Renamer")
        self.root.geometry("640x520")
        self.root.minsize(520, 420)

        self.video_folder = tk.StringVar()
        self.subtitle_folder = tk.StringVar()
        self.sync_enabled = tk.BooleanVar(value=True)
        self.is_processing = False

        self.create_widgets()

    def create_widgets(self) -> None:
        title_label = tk.Label(
            self.root,
            text="SubPro",
            font=("Sans", 18, "bold"),
            pady=6,
        )
        title_label.pack()

        subtitle = tk.Label(
            self.root,
            text="UTF-8 Converter & Renamer",
            font=("Sans", 11),
        )
        subtitle.pack(pady=(0, 8))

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

        self.status_text = tk.Text(text_frame, height=12, wrap=tk.WORD)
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

    def browse_video_folder(self) -> None:
        folder = filedialog.askdirectory(title="Select Video Folder")
        if folder:
            self.video_folder.set(folder)

    def browse_subtitle_folder(self) -> None:
        initial = self.subtitle_folder.get() or None
        folder = filedialog.askdirectory(
            title="Select Subtitle Folder",
            initialdir=initial,
        )
        if folder:
            self.subtitle_folder.set(folder)

    def log_message(self, message: str) -> None:
        self.status_text.insert(tk.END, f"{message}\n")
        self.status_text.see(tk.END)
        self.root.update_idletasks()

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

        self.is_processing = True
        self.process_button.config(state="disabled")
        self.progress_var.set(0)

        threading.Thread(target=self.process_subtitles, daemon=True).start()

    def process_subtitles(self) -> None:
        try:
            self.log_message("=== Starting Subtitle Processing ===")

            sync_on = self.sync_enabled.get()
            self.log_message("\nStep 1: Converting subtitles to UTF-8...")
            self.convert_to_utf8()
            self.progress_var.set(25 if sync_on else 33)

            if sync_on:
                self.log_message("\nStep 2: Syncing subtitles to embedded English...")
                self.sync_subtitles()
                self.progress_var.set(50)

            step = 3 if sync_on else 2
            self.log_message(
                f"\nStep {step}: Renaming subtitles to match video files..."
            )
            self.rename_subtitles()
            self.progress_var.set(75 if sync_on else 66)

            step = 4 if sync_on else 3
            self.log_message(
                f"\nStep {step}: Moving subtitles into the video folder..."
            )
            self.move_subtitles_to_video_folder()
            self.progress_var.set(100)

            self.log_message("\n✅ Processing complete!")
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
            self.log_message(f"\n❌ Error during processing: {error_message}")
            self.root.after(
                0,
                lambda: messagebox.showerror(
                    "Error", f"Processing failed: {error_message}"
                ),
            )

        finally:
            self.is_processing = False
            self.root.after(0, lambda: self.process_button.config(state="normal"))

    def detect_encoding(self, file_path: Path) -> str | None:
        result = chardet.detect(file_path.read_bytes())
        encoding = result.get("encoding")
        return encoding.lower() if encoding else None

    def convert_to_utf8(self) -> None:
        subtitle_folder = Path(self.subtitle_folder.get())
        srt_files = sorted(
            f
            for f in subtitle_folder.iterdir()
            if f.is_file() and f.suffix.lower() == ".srt"
        )

        if not srt_files:
            self.log_message("No SRT files found in subtitle folder.")
            return

        self.log_message(f"Found {len(srt_files)} SRT files to process.")

        converted_count = 0
        already_utf8_count = 0
        failed_count = 0

        for i, file_path in enumerate(srt_files):
            try:
                detected = self.detect_encoding(file_path)

                if detected in UTF8_ALIASES:
                    self.log_message(f"✓ '{file_path.name}' is already UTF-8")
                    already_utf8_count += 1
                elif not detected:
                    self.log_message(
                        f"✗ Could not detect encoding for '{file_path.name}'"
                    )
                    failed_count += 1
                else:
                    content = file_path.read_text(encoding=detected)
                    file_path.write_text(content, encoding="utf-8")
                    self.log_message(
                        f"→ Converted '{file_path.name}' from {detected} to UTF-8"
                    )
                    converted_count += 1

            except (OSError, UnicodeError) as error:
                self.log_message(f"✗ Failed to convert '{file_path.name}': {error}")
                failed_count += 1

            share = 25 if self.sync_enabled.get() else 33
            self.progress_var.set((i + 1) / len(srt_files) * share)

        self.log_message(
            f"UTF-8 Conversion Summary: {converted_count} converted, "
            f"{already_utf8_count} already UTF-8, {failed_count} failed"
        )

    def sync_subtitles(self) -> None:
        video_folder = Path(self.video_folder.get())
        subtitle_folder = Path(self.subtitle_folder.get())
        video_files = sorted(
            f
            for f in video_folder.iterdir()
            if f.is_file() and f.suffix.lower() in VIDEO_EXTENSIONS
        )
        subtitle_files = sorted(
            f
            for f in subtitle_folder.iterdir()
            if f.is_file() and f.suffix.lower() == ".srt"
        )
        if len(video_files) != len(subtitle_files):
            raise RuntimeError(
                f"Cannot sync: found {len(video_files)} videos and "
                f"{len(subtitle_files)} subtitle files"
            )

        completed = 0
        for index, (video, subtitle) in enumerate(zip(video_files, subtitle_files)):
            self.log_message(
                f"[{index + 1}/{len(video_files)}] Reading English subtitles "
                f"from '{video.name}'..."
            )
            english_path, track = extract_english_srt(video)
            self.log_message(
                f"  Matching '{subtitle.name}' against "
                f"{track.title or track.language} (translating, about a minute)..."
            )
            synced, model = synchronize(load_srt(subtitle), load_srt(english_path))
            write_srt(subtitle, synced)
            completed += 1
            self.log_message(
                f"  ✓ Shifted by {model.offset_ms / 1000:+.3f}s "
                f"(scale={model.scale:.8f}) from {len(model.anchors)} matched lines, "
                f"uncertainty ±{model.offset_error_ms:.0f}ms"
            )
            self.progress_var.set(25 + (index + 1) / len(video_files) * 25)
        self.log_message(f"Sync Summary: {completed} synchronized")

    def rename_subtitles(self) -> None:
        video_folder = Path(self.video_folder.get())
        subtitle_folder = Path(self.subtitle_folder.get())

        video_files = sorted(
            f
            for f in video_folder.iterdir()
            if f.is_file() and f.suffix.lower() in VIDEO_EXTENSIONS
        )
        subtitle_files = sorted(
            f
            for f in subtitle_folder.iterdir()
            if f.is_file() and f.suffix.lower() == ".srt"
        )

        self.log_message(
            f"Found {len(video_files)} video files and {len(subtitle_files)} subtitle files"
        )

        if video_files:
            self.log_message("Video files found:")
            for vf in video_files:
                self.log_message(f"  - {vf.name}")

        if len(video_files) != len(subtitle_files):
            error_msg = (
                f"❌ Error: Number of video files ({len(video_files)}) does not match "
                f"number of subtitle files ({len(subtitle_files)})"
            )
            self.log_message(error_msg)
            raise RuntimeError("File count mismatch")

        renamed_count = 0
        failed_count = 0

        for i, (video_file, subtitle_file) in enumerate(
            zip(video_files, subtitle_files)
        ):
            new_name = video_file.stem + ".srt"
            new_path = subtitle_folder / new_name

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
                self.log_message(f"⚠️ Error renaming '{subtitle_file.name}': {error}")
                failed_count += 1

            start = 50 if self.sync_enabled.get() else 33
            end = 75 if self.sync_enabled.get() else 66
            self.progress_var.set(
                start + ((i + 1) / len(video_files) * (end - start))
            )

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
        video_folder = Path(self.video_folder.get()).resolve()
        subtitle_folder = Path(self.subtitle_folder.get()).resolve()

        if video_folder == subtitle_folder:
            self.log_message(
                "Subtitle folder is already the video folder; nothing to move."
            )
            return

        video_files = sorted(
            f
            for f in video_folder.iterdir()
            if f.is_file() and f.suffix.lower() in VIDEO_EXTENSIONS
        )

        moved_count = 0
        failed_count = 0

        for i, video_file in enumerate(video_files):
            src = subtitle_folder / f"{video_file.stem}.srt"
            dest = video_folder / src.name

            if not src.exists():
                self.log_message(f"⚠️ Expected subtitle missing: '{src.name}'")
                failed_count += 1
                continue

            try:
                # shutil.move works across devices (e.g. local → NAS).
                if dest.exists():
                    dest.unlink()
                shutil.move(str(src), str(dest))
                self.log_message(f"→ Moved '{src.name}' → '{video_folder}'")
                moved_count += 1
            except OSError as error:
                self.log_message(f"⚠️ Error moving '{src.name}': {error}")
                failed_count += 1

            start = 75 if self.sync_enabled.get() else 66
            self.progress_var.set(
                start + ((i + 1) / max(len(video_files), 1) * (100 - start))
            )

        self.log_message(
            f"Move Summary: {moved_count} moved, {failed_count} failed"
        )
        if failed_count:
            raise RuntimeError(
                f"Failed to move {failed_count} subtitle file(s) into the video folder."
            )


def main() -> None:
    root = tk.Tk()
    try:
        style = ttk.Style()
        if "clam" in style.theme_names():
            style.theme_use("clam")
    except tk.TclError:
        pass

    SubtitleProcessorGUI(root)
    root.mainloop()


if __name__ == "__main__":
    main()
