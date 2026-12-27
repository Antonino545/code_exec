"""
src/code_exec/ui/banner.py - The startup banner of `code-exec serve`.
"""
from __future__ import annotations

import re
import shutil
import sys
import time
import unicodedata
from pathlib import Path


def print_banner(port: int, mode_label: str, roots_to_show: list[Path], active_count: int | None = None) -> None:
    """Draw the boxed, briefly animated header of `code-exec serve`."""

    ansi_re = re.compile(r"\x1b\[[0-9;]*m")

    def _vis_width(text: str) -> int:
        plain = ansi_re.sub("", text)
        return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in plain)

    def _fit(text: str, limit: int) -> str:
        if limit <= 0:
            return ""
        if _vis_width(text) <= limit:
            return text
        if limit == 1:
            return "…"
        out: list[str] = []
        used = 0
        for ch in text:
            w = 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
            if used + w > limit - 1:
                break
            out.append(ch)
            used += w
        return "".join(out) + "…"

    use_color = sys.stdout.isatty()
    green = "\033[38;2;74;222;128m" if use_color else ""
    mint = "\033[38;2;134;239;172m" if use_color else ""
    fg = "\033[38;2;226;232;240m" if use_color else ""
    muted = "\033[38;2;148;163;184m" if use_color else ""
    border = "\033[38;2;71;85;105m" if use_color else ""
    bold = "\033[1m" if use_color else ""
    reset = "\033[0m" if use_color else ""

    term = shutil.get_terminal_size(fallback=(96, 24))
    cols = max(44, term.columns)
    inner_w = min(84, max(38, cols - 4))
    content_w = max(24, inner_w - 4)

    title_text = "code-exec"
    endpoint_text = f"127.0.0.1:{port}"
    status_label = _fit(mode_label, max(8, content_w - len(endpoint_text) - 5))

    body_rows: list[tuple[str, str]] = [
        (
            f"{green}●{reset} {bold}{fg}{status_label}{reset}  {muted}{endpoint_text}{reset}",
            f"● {status_label}  {endpoint_text}",
        )
    ]
    for r in roots_to_show:
        name = r.name or str(r)
        path_str = str(r)
        prefix = f"▸ {name}  "
        avail = content_w - _vis_width(prefix) - 2
        if avail >= 8:
            short_path = _fit(path_str, avail)
            styled = f"{green}▸{reset} {fg}{name}{reset}  {muted}({short_path}){reset}"
            plain = f"▸ {name}  ({short_path})"
        else:
            plain = _fit(f"▸ {name}", content_w)
            styled = f"{green}▸{reset} {fg}{_fit(name, max(1, content_w - 2))}{reset}"
        body_rows.append((styled, plain))

    if active_count is not None:
        noun = "project" if active_count == 1 else "projects"
        act_plain = _fit(f"{active_count} {noun} active", content_w)
        body_rows.append((f"{mint}{act_plain}{reset}", act_plain))

    def _top_border(title_slice: str, cursor: str = "") -> str:
        label = f" {title_slice}{cursor} "
        prefix = f"{border}╭─{reset}{bold}{green}{label}{reset}"
        used = 1 + _vis_width(label)
        fill = "─" * max(1, inner_w - used)
        return f"{prefix}{border}{fill}╮{reset}"

    def _box_line(styled: str, plain: str) -> str:
        pad = " " * max(0, content_w - _vis_width(plain))
        return f"{border}│{reset}  {styled}{pad}  {border}│{reset}"

    def _bottom_border(progress: float = 1.0) -> str:
        count = max(1, min(inner_w, int(round(inner_w * progress))))
        seg = "─" * count
        if count >= inner_w:
            return f"{border}╰{seg}╯{reset}"
        return f"{border}╰{seg}{reset}"

    final_box = [
        _top_border(title_text),
        *(_box_line(s, p) for s, p in body_rows),
        _bottom_border(1.0),
    ]

    if not use_color:
        sys.stdout.write("\n" + "\n".join(final_box) + "\n")
        sys.stdout.flush()
        return

    # Redrawing in place needs every line to fit: a wrapped or scrolled-off line
    # would leave stale frames behind, so tiny terminals get the still picture.
    if term.columns < inner_w + 2 or term.lines < len(final_box) + 2:
        sys.stdout.write("\n" + "\n".join(final_box) + "\n\n")
        sys.stdout.flush()
        return

    drawn = 0

    def _redraw(lines: list[str]) -> None:
        nonlocal drawn
        up = f"\033[{drawn}A\r" if drawn else ""
        sys.stdout.write(up + "".join(f"\033[2K{line}\n" for line in lines))
        sys.stdout.flush()
        drawn = len(lines)

    steps = max(len(title_text), len(body_rows) + 3)
    for step in range(1, steps + 1):
        title = title_text[:step]
        rows = [_box_line(s, p) if n < step - 3 else _box_line("", "") for n, (s, p) in enumerate(body_rows)]
        _redraw([_top_border(title, "▏" if step < len(title_text) else ""), *rows, _bottom_border(step / 5)])
        time.sleep(0.05)
    sys.stdout.write("\n")
    sys.stdout.flush()
