"""
src/code_exec/ui/keys.py - Arrow-key selection, with no dependencies.

Only used on a real terminal. Everywhere else (pipes, scripts, CI, or with
CODE_EXEC_PLAIN set) the caller keeps its typed prompt.
"""
from __future__ import annotations

import os
import sys
from contextlib import contextmanager

UP, DOWN, ENTER, ESC, OTHER = "up", "down", "enter", "esc", "other"


def supported() -> bool:
    if os.environ.get("CODE_EXEC_PLAIN") or os.environ.get("TERM") == "dumb":
        return False
    try:
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            return False
        if not (os.isatty(sys.stdin.fileno()) and os.isatty(sys.stdout.fileno())):
            return False
        if os.name == "nt":
            import msvcrt  # noqa: F401
        else:
            import termios  # noqa: F401
    except (AttributeError, ImportError, OSError, ValueError):
        return False
    return True


def decode(data: str) -> str:
    """Turn the characters of one key press into a key name or the character."""
    if data in {"\r", "\n"}:
        return ENTER
    if data == "\x03":
        raise KeyboardInterrupt
    if data == "\x04":
        raise EOFError
    if data == "\x1b":
        return ESC
    if data in {"\x1b[A", "\x1bOA", "\xe0H", "\x00H"}:
        return UP
    if data in {"\x1b[B", "\x1bOB", "\xe0P", "\x00P"}:
        return DOWN
    if len(data) == 1:
        return data.lower()
    return OTHER


def _read_posix() -> str:
    import select

    fd = sys.stdin.fileno()
    first = os.read(fd, 1)
    if not first:
        raise EOFError
    if first == b"\x1b":  # an arrow key arrives as several bytes at once
        while len(first) < 3 and select.select([fd], [], [], 0.05)[0]:
            first += os.read(fd, 1)
    return decode(first.decode("latin-1"))


def _read_windows() -> str:
    import msvcrt

    first = msvcrt.getwch()
    if first in {"\x00", "\xe0"}:
        first += msvcrt.getwch()
    return decode(first)


@contextmanager
def key_reader():
    """Yield a function returning one key, with the terminal restored afterwards."""
    if os.name == "nt":
        import msvcrt

        while msvcrt.kbhit():  # keys typed before the question must not answer it
            msvcrt.getwch()
        yield _read_windows
        return

    import termios
    import tty

    fd = sys.stdin.fileno()
    saved = termios.tcgetattr(fd)
    try:
        tty.setcbreak(fd)  # keeps Ctrl+C working as a signal
        termios.tcflush(fd, termios.TCIFLUSH)
        yield _read_posix
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, saved)


def select_value(values: list[str], default: str, render, read, write, shortcuts=None,
                 cancel: str | None = None, toggle=None) -> str:
    """
    Move through `values` with the arrows and return the chosen one.

    render(current_value) returns the lines to draw; they must not wrap.
    shortcuts maps a key to the value it picks immediately.
    toggle(current_value) runs on space, for lists where several can be marked.
    """
    shortcuts = shortcuts or {}
    index = values.index(default) if default in values else 0
    drawn = 0

    def draw() -> None:
        nonlocal drawn
        lines = render(values[index])
        if drawn:
            write(f"\033[{drawn}F\033[J")
        write("".join(f"{line}\n" for line in lines))
        drawn = len(lines)

    draw()
    while True:
        key = read()
        if key == UP:
            index = (index - 1) % len(values)
        elif key == DOWN:
            index = (index + 1) % len(values)
        elif key == " " and toggle is not None:
            toggle(values[index])
        elif key == ENTER:
            return values[index]
        elif key == ESC and cancel is not None:
            return cancel
        elif key in shortcuts:
            return shortcuts[key]
        else:
            continue
        draw()
