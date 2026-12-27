"""
src/code_exec/runtime/picker.py - The operating system's own "choose a folder" window.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

_TITLE = "Select the project folder for code-exec"
_TIMEOUT = 600
# A service started by systemd at login may not have these: ask the user manager for them.
_SESSION_VARS = ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "XDG_CURRENT_DESKTOP", "DBUS_SESSION_BUS_ADDRESS")


class PickerError(Exception):
    """The folder window could not be shown."""


def _session_env() -> dict[str, str]:
    env = dict(os.environ)
    try:
        shown = subprocess.run(
            ["systemctl", "--user", "show-environment"], capture_output=True, text=True, timeout=5
        )
    except (OSError, subprocess.SubprocessError):
        return env
    for line in shown.stdout.splitlines():
        name, _, value = line.partition("=")
        if name in _SESSION_VARS and value:
            env.setdefault(name, value)
    return env


def _linux_command(env: dict[str, str]) -> list[str]:
    zenity = ["zenity", "--file-selection", "--directory", f"--title={_TITLE}"]
    kdialog = ["kdialog", "--title", _TITLE, "--getexistingdirectory", str(Path.home())]
    kde = "KDE" in env.get("XDG_CURRENT_DESKTOP", "").upper()
    for command in (kdialog, zenity) if kde else (zenity, kdialog):
        if shutil.which(command[0]):
            return command
    raise PickerError("No folder window is available. Install zenity or kdialog.")


_WINDOWS_SCRIPT = (
    "Add-Type -AssemblyName System.Windows.Forms;"
    "$d = New-Object System.Windows.Forms.FolderBrowserDialog;"
    f"$d.Description = '{_TITLE}';"
    "$o = New-Object System.Windows.Forms.Form -Property @{TopMost = $true};"
    "[Console]::OutputEncoding = [Text.Encoding]::UTF8;"
    "if ($d.ShowDialog($o) -eq 'OK') { [Console]::Write($d.SelectedPath) } else { exit 2 }"
)


def pick_folder() -> Path | None:
    """Show the window and return the chosen folder, or None when it is cancelled."""
    env = None
    options: dict = {}
    if sys.platform == "win32":
        command = ["powershell", "-NoProfile", "-STA", "-Command", _WINDOWS_SCRIPT]
        options = {"encoding": "utf-8", "creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
    elif sys.platform == "darwin":
        command = ["osascript", "-e", "activate", "-e", f'POSIX path of (choose folder with prompt "{_TITLE}")']
    elif sys.platform.startswith("linux"):
        env = _session_env()
        if not env.get("DISPLAY") and not env.get("WAYLAND_DISPLAY"):
            raise PickerError("No graphical session was found, so no window can be opened.")
        command = _linux_command(env)
    else:
        raise PickerError("Choosing a folder from the extension works on macOS, Linux and Windows.")

    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=_TIMEOUT, env=env, **options)
    except subprocess.TimeoutExpired:
        return None
    except OSError as exc:
        raise PickerError(f"The folder window could not be opened: {exc}") from exc

    chosen = result.stdout.rstrip("\n")
    if result.returncode == 0 and chosen:
        return Path(chosen).resolve()
    error = result.stderr.strip()
    # AppleScript reports Cancel as error -128; zenity and kdialog just exit with 1.
    if sys.platform == "darwin":
        cancelled = "-128" in error
    elif sys.platform == "win32":
        cancelled = result.returncode == 2
    else:
        cancelled = result.returncode == 1 and "display" not in error.lower()
    if cancelled:
        return None
    raise PickerError(f"The folder window failed: {error.splitlines()[-1] if error else result.returncode}")


def folder_problem(folder: Path) -> str:
    """Why `folder` cannot be a project, or "" when it can."""
    if not folder.is_dir():
        return f"This folder does not exist: {folder}"
    if folder.parent == folder or Path.home().resolve().is_relative_to(folder):
        return "Choose a project folder, not your home folder, a parent of it or a whole disk."
    try:
        with os.scandir(folder) as entries:
            next(entries, None)
        writable = os.access(folder, os.W_OK)
    except OSError:
        writable = False
    if writable:
        return ""
    hint = (
        " Allow it in System Settings > Privacy & Security > Files and Folders."
        if sys.platform == "darwin" else " Check the folder's permissions."
    )
    return f"Permission denied: {folder}.{hint}"
