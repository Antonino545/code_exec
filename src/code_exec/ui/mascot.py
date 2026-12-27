"""
src/code_exec/ui/mascot.py - The animated mascot that keeps `code-exec serve` company.

It is the extension icon brought to life: a blue tile whose terminal prompt `>_`
doubles as a winking face. It is drawn as pixels, two per character cell
(upper/lower half block), so it stays square in the terminal. On the Gemini
page the extension draws its own version (extension/buddy.js).
"""
from __future__ import annotations

import os
import shutil
import sys
import threading
import time
from contextlib import contextmanager
from typing import Any, Callable, Iterator, NamedTuple

_RGB = tuple[int, int, int]
_BLUE: _RGB = (26, 111, 240)
_DEEP: _RGB = (18, 78, 176)
_ON: _RGB = (255, 255, 255)
_DIM: _RGB = (148, 178, 226)
_OFF: _RGB = (30, 41, 59)
_WIDTH, _HEIGHT = 18, 12
_TEXT_WIDTH = 24
_QUIET = 0.8  # seconds without output before the mascot comes back

# Face pixels as (x, y) inside the 12x7 screen.
_CHEVRON = ((2, 1), (3, 2), (4, 3), (3, 4), (2, 5))
_UNDERSCORE = ((6, 5), (7, 5), (8, 5), (9, 5))
_FACES: dict[str, tuple[tuple[int, int], ...]] = {
    "blank": (),
    "cursor": ((2, 5), (3, 5), (4, 5)),
    "chevron": _CHEVRON,
    "prompt": _CHEVRON + _UNDERSCORE,
    "blink": ((2, 3), (3, 3), (4, 3)) + _UNDERSCORE,
    "happy": ((2, 3), (3, 2), (4, 3), (7, 3), (8, 2), (9, 3), (5, 5), (6, 5)),
    "work1": ((3, 3),),
    "work2": ((3, 3), (6, 3)),
    "work3": ((3, 3), (6, 3), (9, 3)),
}


class _Pose(NamedTuple):
    face: str
    seconds: float
    text: str = ""
    lift: int = 0
    wave: bool = False
    screen: _RGB = _ON


_HI = "hi! ready when you are"
_LISTEN = "listening for plans"
_CHEER = (
    _Pose("happy", 0.07, _HI, 1, True),
    _Pose("happy", 0.11, _HI, 2, True),
    _Pose("happy", 0.07, _HI, 1),
    _Pose("happy", 0.16, _HI, 0, True),
    _Pose("happy", 0.16, _HI),
    _Pose("happy", 0.16, _HI, 0, True),
    _Pose("happy", 0.30, _HI),
)
_WAKE = (
    _Pose("blank", 0.16, screen=_OFF),
    _Pose("blank", 0.05, screen=_DIM),
    _Pose("blank", 0.06, screen=_OFF),
    _Pose("blank", 0.10),
    _Pose("cursor", 0.14),
    _Pose("blank", 0.09),
    _Pose("chevron", 0.12),
    _Pose("prompt", 0.22),
    _Pose("blink", 0.09),
    *_CHEER,
)
# Mostly still poses: a calm loop, and few writes to the terminal.
_IDLE = (
    _Pose("prompt", 1.6, _LISTEN),
    _Pose("blink", 0.12, _LISTEN),
    _Pose("prompt", 1.0, _LISTEN),
    _Pose("chevron", 0.45, _LISTEN),
    _Pose("prompt", 0.45, _LISTEN),
    _Pose("chevron", 0.45, _LISTEN),
    _Pose("prompt", 1.4, _LISTEN),
    _Pose("blink", 0.10, _LISTEN),
    _Pose("prompt", 0.12, _LISTEN),
    _Pose("blink", 0.10, _LISTEN),
    _Pose("prompt", 0.8, _LISTEN),
    *(pose._replace(text=_LISTEN) for pose in _CHEER),
)
_WORK = (
    _Pose("work1", 0.25, "working on it"),
    _Pose("work2", 0.25, "working on it", 1),
    _Pose("work3", 0.25, "working on it"),
    _Pose("work2", 0.25, "working on it", 1),
)
_BYE = _Pose("blink", 0, "bye!", 0, True)


def _render(pose: _Pose) -> list[str]:
    """One pose as coloured rows of half blocks, with its words beside it."""
    px: dict[tuple[int, int], _RGB] = {}
    top = 2 - pose.lift
    for y in range(9):
        for x in range(2, 16):
            if y in (0, 8) and x in (2, 15):
                continue  # rounded corners
            px[(x, top + y)] = pose.screen if 1 <= y <= 7 and 3 <= x <= 14 else _BLUE
    for x, y in _FACES[pose.face]:
        px[(3 + x, top + 1 + y)] = _BLUE
    for x, y in ((1, 5), (0, 6), (16, 5), (17, 4 if pose.wave else 6), (5, 9), (6, 9), (11, 9), (12, 9)):
        px[(x, top + y)] = _DEEP

    def sgr(kind: int, rgb: _RGB) -> str:
        return f"\033[{kind};2;{rgb[0]};{rgb[1]};{rgb[2]}m"

    rows: list[str] = []
    for y in range(0, _HEIGHT, 2):
        row = "   "
        for x in range(_WIDTH):
            upper, lower = px.get((x, y)), px.get((x, y + 1))
            if upper and lower:
                row += f"{sgr(38, upper)}{sgr(48, lower)}▀\033[0m"
            elif upper or lower:
                row += f"{sgr(38, upper or lower)}{'▀' if upper else '▄'}\033[0m"
            else:
                row += " "
        rows.append(row)
    if pose.text:
        rows[2] += f"  {sgr(38, (71, 85, 105))}‹{sgr(38, (148, 163, 184))} {pose.text}\033[0m"
    return rows


class _Stream:
    """A standard stream that moves the mascot out of the way before writing."""

    def __init__(self, stream: Any, mascot: Mascot) -> None:
        self._stream = stream
        self._mascot = mascot

    def write(self, text: str) -> int:
        with self._mascot._lock:
            if text:
                self._mascot._make_room(text)
            return self._stream.write(text)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._stream, name)


class Mascot:
    """Animate the mascot under the output until the `with` block ends.

    It always lives on the last lines: any output erases it first, and it comes
    back below once the terminal has been quiet for a moment. Without an
    interactive terminal it does nothing.
    """

    def __init__(self, busy: Callable[[], bool]) -> None:
        self._busy = busy
        self._out = sys.stdout
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._saved: tuple[Any, Any] | None = None
        self._drawn = 0
        self._holds = 0
        self._last_output = 0.0
        self._at_line_start = True

    def __enter__(self) -> Mascot:
        if self._out.isatty() and os.environ.get("TERM") != "dumb":
            self._saved = (sys.stdout, sys.stderr)
            sys.stdout = _Stream(sys.stdout, self)
            if sys.stderr.isatty():
                sys.stderr = _Stream(sys.stderr, self)
            self._thread = threading.Thread(target=self._run, name="mascot", daemon=True)
            self._thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2)
        if self._saved is not None:
            sys.stdout, sys.stderr = self._saved
        with self._lock:
            if self._drawn:
                self._draw(_BYE)

    @contextmanager
    def paused(self) -> Iterator[None]:
        """Keep away while a child process writes straight to the terminal."""
        with self._lock:
            self._erase()
            self._holds += 1
        try:
            yield
        finally:
            with self._lock:
                self._holds -= 1
                self._last_output = time.monotonic()

    def _make_room(self, text: str) -> None:
        self._erase()
        self._last_output = time.monotonic()
        self._at_line_start = text.endswith("\n")

    def _erase(self) -> None:
        if self._drawn:
            self._out.write(f"\033[{self._drawn}A\r\033[J")
            self._out.flush()
            self._drawn = 0

    def _draw(self, pose: _Pose) -> None:
        # One write per frame, and the cursor is shown again at its end: however
        # the process dies, the shell gets its cursor back.
        rows = _render(pose)
        up = f"\033[{self._drawn}A\r" if self._drawn else ""
        body = "".join(f"{row}\033[K\n" for row in rows)
        self._out.write(f"\033[?25l{up}{body}\033[?25h")
        self._out.flush()
        self._drawn = len(rows)

    def _can_draw(self) -> bool:
        if self._holds or not self._at_line_start or time.monotonic() - self._last_output < _QUIET:
            return False
        size = shutil.get_terminal_size()
        if size.columns < _WIDTH + _TEXT_WIDTH + 7 or size.lines < _HEIGHT // 2 + 2:
            return False
        try:  # after `&` or Ctrl-Z + `bg` the terminal belongs to the shell
            return os.getpgrp() == os.tcgetpgrp(self._out.fileno())
        except (AttributeError, OSError, ValueError):
            return True

    def _run(self) -> None:
        script, step = _WAKE, 0
        try:
            while not self._stop.is_set():
                wanted = _WORK if self._busy() else _IDLE
                if step >= len(script) or (script is not wanted and script is not _WAKE):
                    script, step = wanted, 0
                pose = script[step]
                with self._lock:
                    shown = self._can_draw()
                    if shown:
                        self._draw(pose)
                if shown:
                    step += 1
                # Wake up early when a plan starts or ends during a long pose.
                until = time.monotonic() + (pose.seconds if shown else 0.1)
                while (left := until - time.monotonic()) > 0 and not self._stop.wait(min(left, 0.2)):
                    if script is not _WAKE and self._busy() != (script is _WORK):
                        break
        except (OSError, ValueError):
            pass  # the terminal is gone: the server goes on without the mascot
