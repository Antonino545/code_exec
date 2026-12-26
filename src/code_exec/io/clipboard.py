"""
src/code_exec/io/clipboard.py - Reads and writes the system clipboard.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path


def _get_clipboard_darwin_native() -> str | None:
    """Read clipboard directly via AppKit/NSPasteboard in-process on macOS."""
    if sys.platform != "darwin":
        return None
    try:
        import ctypes
        objc = ctypes.cdll.LoadLibrary("/usr/lib/libobjc.A.dylib")
        ctypes.cdll.LoadLibrary("/System/Library/Frameworks/AppKit.framework/AppKit")
        objc.objc_getClass.restype = ctypes.c_void_p
        objc.objc_getClass.argtypes = [ctypes.c_char_p]
        objc.sel_registerName.restype = ctypes.c_void_p
        objc.sel_registerName.argtypes = [ctypes.c_char_p]

        pb_cls = objc.objc_getClass(b"NSPasteboard")
        gen_sel = objc.sel_registerName(b"generalPasteboard")
        objc.objc_msgSend.restype = ctypes.c_void_p
        objc.objc_msgSend.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        pb = objc.objc_msgSend(pb_cls, gen_sel)
        if not pb:
            return None

        nsstring_cls = objc.objc_getClass(b"NSString")
        str_sel = objc.sel_registerName(b"stringWithUTF8String:")
        objc.objc_msgSend.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_char_p]
        type_str = objc.objc_msgSend(nsstring_cls, str_sel, b"public.utf8-plain-text")

        sft_sel = objc.sel_registerName(b"stringForType:")
        objc.objc_msgSend.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
        ns_result = objc.objc_msgSend(pb, sft_sel, type_str)
        if not ns_result:
            return None

        utf8_sel = objc.sel_registerName(b"UTF8String")
        objc.objc_msgSend.restype = ctypes.c_char_p
        objc.objc_msgSend.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        raw_bytes = objc.objc_msgSend(ns_result, utf8_sel)
        if raw_bytes is None:
            return ""
        return raw_bytes.decode("utf-8", errors="replace")
    except Exception:
        return None


def get_clipboard_change_count() -> int | None:
    """Returns the NSPasteboard changeCount on macOS, or None on other platforms."""
    if sys.platform != "darwin":
        return None
    try:
        import ctypes
        objc = ctypes.cdll.LoadLibrary("/usr/lib/libobjc.A.dylib")
        ctypes.cdll.LoadLibrary("/System/Library/Frameworks/AppKit.framework/AppKit")
        objc.objc_getClass.restype = ctypes.c_void_p
        objc.objc_getClass.argtypes = [ctypes.c_char_p]
        objc.sel_registerName.restype = ctypes.c_void_p
        objc.sel_registerName.argtypes = [ctypes.c_char_p]

        pb_cls = objc.objc_getClass(b"NSPasteboard")
        gen_sel = objc.sel_registerName(b"generalPasteboard")
        objc.objc_msgSend.restype = ctypes.c_void_p
        objc.objc_msgSend.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        pb = objc.objc_msgSend(pb_cls, gen_sel)
        if not pb:
            return None

        cc_sel = objc.sel_registerName(b"changeCount")
        objc.objc_msgSend.restype = ctypes.c_long
        objc.objc_msgSend.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        return int(objc.objc_msgSend(pb, cc_sel))
    except Exception:
        return None


def get_clipboard() -> str:
    env = None

    if sys.platform == "darwin":
        native = _get_clipboard_darwin_native()
        if native is not None:
            return native
        commands = [["pbpaste", "-Prefer", "txt"], ["pbpaste"]]
        env = {**os.environ, "LANG": "en_US.UTF-8"}
    elif sys.platform.startswith("linux"):
        commands = [
            ["wl-paste", "--no-newline"],
            ["xclip", "-selection", "clipboard", "-o"],
            ["xsel", "--clipboard", "--output"],
        ]
    elif sys.platform == "win32":
        commands = [[
            "powershell", "-NoProfile", "-Command",
            "[Console]::OutputEncoding = [Text.Encoding]::UTF8; Get-Clipboard -Raw",
        ]]
    else:
        commands = []

    for command in commands:
        try:
            result = subprocess.run(command, capture_output=True, check=True, timeout=10, env=env)
        except (OSError, subprocess.SubprocessError):
            continue
        return result.stdout.decode("utf-8", errors="replace")

    tried = ", ".join(c[0] for c in commands) or "no clipboard tool for this platform"
    raise RuntimeError(
        f"Could not read the clipboard (tried: {tried}). Use --file PLAN.txt instead."
    )


def set_clipboard(text: str) -> None:
    if sys.platform == "darwin":
        commands = [["pbcopy"]]
    elif sys.platform.startswith("linux"):
        commands = [
            ["wl-copy"],
            ["xclip", "-selection", "clipboard"],
            ["xsel", "--clipboard", "--input"],
        ]
    elif sys.platform == "win32":
        commands = [[
            "powershell", "-NoProfile", "-Command",
            "[Console]::InputEncoding = [Text.Encoding]::UTF8; Set-Clipboard",
        ]]
    else:
        commands = []
    for command in commands:
        try:
            subprocess.run(command, input=text.encode("utf-8"), check=True, timeout=10)
            return
        except (OSError, subprocess.SubprocessError):
            continue
    tried = ", ".join(c[0] for c in commands) or "no clipboard tool for this platform"
    raise RuntimeError(f"Could not copy to clipboard (tried: {tried}).")


def set_clipboard_file(path: Path) -> bool:
    """Places the actual file object into the clipboard so it can be pasted as an attached file."""
    abs_path = path.resolve()
    if not abs_path.is_file():
        return False

    if sys.platform == "darwin":
        # AppleScript sets the NSPasteboard file promise / POSIX file
        scripts = [
            f'set the clipboard to (POSIX file "{abs_path.as_posix()}")',
            f'tell app "Finder" to set the clipboard to (POSIX file "{abs_path.as_posix()}")',
        ]
        for script in scripts:
            try:
                res = subprocess.run(["osascript", "-e", script], capture_output=True, timeout=5)
                if res.returncode == 0:
                    return True
            except (OSError, subprocess.SubprocessError):
                continue

    elif sys.platform.startswith("linux"):
        # Set text/uri-list so file managers and browsers accept it as an attached file
        uri = abs_path.as_uri() + "\r\n"
        tools = [
            ["wl-copy", "--type", "text/uri-list"],
            ["xclip", "-selection", "clipboard", "-t", "text/uri-list"],
        ]
        for cmd in tools:
            try:
                subprocess.run(cmd, input=uri.encode("utf-8"), check=True, timeout=5)
                return True
            except (OSError, subprocess.SubprocessError):
                continue

    elif sys.platform == "win32":
        # PowerShell Set-Clipboard -Path puts native HDROP file list on clipboard
        cmd = [
            "powershell", "-NoProfile", "-Command",
            f'Set-Clipboard -Path "{str(abs_path)}"',
        ]
        try:
            res = subprocess.run(cmd, capture_output=True, timeout=5)
            if res.returncode == 0:
                return True
        except (OSError, subprocess.SubprocessError):
            pass

    return False
