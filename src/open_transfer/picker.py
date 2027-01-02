"""Ask the person at this computer to choose a file, in the system's own dialog.

A browser page never learns where a file it was given lives, so one can only
be streamed from where it is when the choice is made here, by the system's file
dialog, and only for the owner. The path comes from that dialog, never from a request.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

from open_transfer import opener

PROMPT = "Choose a video to watch on another device"
FILE_PROMPT = "Choose files for your Shelf"
TIMEOUT = 600  # seconds: the dialog stays until the person answers it
WINDOWS = (
    "Add-Type -AssemblyName System.Windows.Forms;"
    "[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false;"  # names that aren't ASCII
    "$d = New-Object System.Windows.Forms.OpenFileDialog;"
    "$d.Title = '%s';%s"
    "if ($d.ShowDialog() -eq 'OK') { [Console]::Out.Write($d.FileNames -join [char]10) }"
)
WINDOWS_VIDEOS = "$d.Filter = 'Videos|*.mp4;*.m4v;*.mov;*.mkv;*.webm;*.avi;*.ts|All files|*.*';"
MAC_FILES = f"""set chosen to ""
repeat with f in (choose file with prompt "{FILE_PROMPT}" with multiple selections allowed)
set chosen to chosen & POSIX path of f & linefeed
end repeat
chosen"""


def command(platform: str = sys.platform, *, video: bool = True) -> list[str] | None:
    """The program that shows the dialog and prints what was chosen, if there is one.

    One video, or any number of files: a path on each line."""
    prompt = PROMPT if video else FILE_PROMPT
    if platform == "darwin":
        one = f'POSIX path of (choose file with prompt "{PROMPT}" of type {{"public.movie"}})'
        return ["osascript", "-e", one if video else MAC_FILES]
    if platform == "win32":
        return [
            "powershell",
            "-NoProfile",
            "-STA",
            "-Command",
            WINDOWS % (prompt, WINDOWS_VIDEOS if video else "$d.Multiselect = $true;"),
        ]
    if shutil.which("zenity"):
        several = [] if video else ["--multiple", "--separator=\n"]
        return ["zenity", "--file-selection", f"--title={prompt}", *several]
    if shutil.which("kdialog"):
        several = [] if video else ["--multiple", "--separate-output"]
        return ["kdialog", *several, "--getopenfilename", str(Path.home())]
    return None


def available(platform: str = sys.platform) -> bool:
    """Whether this machine can ask its user to choose a file (not a server or container)."""
    if platform in {"darwin", "win32"}:
        return True
    return opener.available() and command(platform) is not None


def pick_video(platform: str = sys.platform) -> Path | None:
    """The video chosen, or ``None`` when the person closed the dialog."""
    return next(iter(pick_files(platform, video=True)), None)


def pick_files(platform: str = sys.platform, *, video: bool = False) -> list[Path]:
    """The files chosen; none when the person closed the dialog."""
    argv = command(platform, video=video)
    if argv is None:
        return []
    try:
        done = subprocess.run(  # noqa: S603 - fixed program, no shell
            argv, stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8", timeout=TIMEOUT
        )
    except subprocess.TimeoutExpired:
        return []
    chosen = done.stdout.strip().lstrip("\ufeff") if done.returncode == 0 else ""
    return [Path(line) for line in chosen.split("\n") if line]
