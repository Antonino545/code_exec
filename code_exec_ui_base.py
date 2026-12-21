"""
code_exec_ui_base.py - The visual foundation every screen is built from.

Colour tokens, Unicode-aware measuring and wrapping, responsive panels, badges
and the ASCII / no-colour fallbacks. Nothing here decides anything about a plan.
"""
from __future__ import annotations

import os
import re
import shutil
import sys
import unicodedata
from pathlib import Path


class TerminalPalette:
    """ANSI 24-bit palette with theme switching and semantic colour names."""

    THEMES = {
        "claude": {
            "CORAL": "\033[38;2;217;119;87m",   # Anthropic Terracotta #D97757
            "AMBER": "\033[38;2;230;149;94m",   # Warm edit amber
            "GREEN": "\033[38;2;120;169;137m",  # Soft sage green
            "CYAN":  "\033[38;2;110;175;210m",  # Command sky blue
            "SLATE": "\033[38;2;135;140;148m",  # Neutral slate
            "RED":   "\033[38;2;225;98;89m",    # Muted crimson
            "WHITE": "\033[38;2;240;240;240m",
        },
        "catppuccin": {
            "CORAL": "\033[38;2;203;166;247m",  # Mauve
            "AMBER": "\033[38;2;250;179;135m",  # Peach
            "GREEN": "\033[38;2;166;227;161m",  # Green
            "CYAN":  "\033[38;2;137;180;250m",  # Blue
            "SLATE": "\033[38;2;108;112;134m",  # Overlay
            "RED":   "\033[38;2;243;139;168m",  # Red
            "WHITE": "\033[38;2;205;214;244m",  # Text
        },
        "tokyo-night": {
            "CORAL": "\033[38;2;187;154;247m",  # Violet
            "AMBER": "\033[38;2;255;158;100m",  # Orange
            "GREEN": "\033[38;2;158;206;106m",  # Lime
            "CYAN":  "\033[38;2;122;162;247m",  # Blue
            "SLATE": "\033[38;2;86;95;137m",    # Dark slate
            "RED":   "\033[38;2;247;118;142m",  # Red
            "WHITE": "\033[38;2;192;202;245m",
        },
    }

    # What a colour means -> which theme colour carries it.
    TOKENS = {
        "accent": "CORAL", "success": "GREEN", "danger": "RED", "warning": "AMBER",
        "info": "CYAN", "muted": "SLATE", "text": "WHITE",
    }

    THEME_FILE = Path.home() / ".config" / "code_exec" / "theme"
    DEFAULT_THEME = "claude"

    def __init__(self):
        self.themes = self.THEMES
        is_tty = hasattr(sys.stdout, "isatty") and sys.stdout.isatty()
        no_color = bool(os.environ.get("NO_COLOR")) or os.environ.get("TERM") == "dumb"
        self.enabled = is_tty and not no_color

        self.RESET = "\033[0m" if self.enabled else ""
        self.BOLD = "\033[1m" if self.enabled else ""
        self.DIM = "\033[2m" if self.enabled else ""

        # Determine active theme (env var -> ~/.config/code_exec/theme -> default "claude")
        theme_name = os.environ.get("CODE_EXEC_THEME", "").strip().lower()
        if not theme_name:
            try:
                theme_name = self.THEME_FILE.read_text(encoding="utf-8").strip().lower()
            except OSError:
                theme_name = ""
        self._apply_theme(theme_name)

    def _apply_theme(self, name: str) -> None:
        """Load a theme's colours into attributes (blank when colour is disabled)."""
        if name not in self.themes:
            name = self.DEFAULT_THEME
        self.current_theme = name
        for key, value in self.themes[name].items():
            setattr(self, key, value if self.enabled else "")

    def token(self, name: str) -> str:
        return getattr(self, self.TOKENS.get(name, "WHITE"))

    def paint(self, text: str, color: str, bold: bool = False) -> str:
        if not self.enabled:
            return text
        prefix = f"{self.BOLD}{color}" if bold else color
        return f"{prefix}{text}{self.RESET}"

    def set_theme(self, name: str) -> None:
        name = name.strip().lower()
        if name not in self.themes:
            return
        self._apply_theme(name)
        try:
            self.THEME_FILE.parent.mkdir(parents=True, exist_ok=True)
            self.THEME_FILE.write_text(name, encoding="utf-8")
        except OSError:
            pass


# ---------------------------------------------------------------------- #
# Measuring, cleaning, truncating and wrapping text
# ---------------------------------------------------------------------- #

_ANSI_STRIP_RE = re.compile(r"\033\[[0-9;]*m")
# Any terminal control sequence, used to clean text that came from a plan or a file.
_CONTROL_RE = re.compile(r"\033\][^\a\033]*(?:\a|\033\\)|\033\[[0-?]*[ -/]*[@-~]|\033.|[\x00-\x08\x0b-\x1f\x7f-\x9f]")

_DIV = "\x00div:"  # sentinel: a panel "line" that renders as a divider


def sanitize(text: str) -> str:
    """Remove control codes so plan or file content cannot redraw the screen."""
    return _CONTROL_RE.sub("", str(text).replace("\t", "    "))


def _char_width(ch: str) -> int:
    code = ord(ch)
    if code < 0x300:
        return 1
    if unicodedata.combining(ch) or unicodedata.category(ch) in {"Mn", "Me", "Cf"}:
        return 0
    if 0x1F3FB <= code <= 0x1F3FF:  # skin tone modifiers join the previous emoji
        return 0
    return 2 if unicodedata.east_asian_width(ch) in {"W", "F"} else 1


def _cells(text: str):
    """Yield (piece, width); ANSI sequences have width 0."""
    i, previous = 0, 0
    while i < len(text):
        m = _ANSI_STRIP_RE.match(text, i)
        if m:
            yield m.group(), 0
            i = m.end()
            continue
        ch = text[i]
        width = _char_width(ch)
        if ch == "\ufe0f" and previous == 1:  # emoji presentation widens the symbol
            width = 1
        elif i and text[i - 1] == "\u200d":   # joined emoji share one cell pair
            width = 0
        yield ch, width
        previous = width
        i += 1


def _vlen(text: str) -> int:
    """Visible width in terminal cells, without counting ANSI escape bytes."""
    return sum(width for _, width in _cells(text))


def _fit(text: str, width: int) -> str:
    """Truncate to `width` visible cells (ANSI-aware) so nothing breaks the border."""
    if _vlen(text) <= width:
        return text
    out: list[str] = []
    visible, limit = 0, max(0, width - 1)
    for piece, size in _cells(text):
        if visible + size > limit:
            break
        out.append(piece)
        visible += size
    reset = "\033[0m" if "\033[" in text else ""
    return "".join(out) + "…" + reset


def _wrap(text: str, width: int) -> list[str]:
    """
    Word-wrap to `width` cells. Keeps the active colour across lines and indents
    continuation lines like the first one.
    """
    if width <= 0 or _vlen(text) <= width:
        return [text]
    plain = _ANSI_STRIP_RE.sub("", text)
    indent = min(len(plain) - len(plain.lstrip(" ")) + 2, width // 2)

    lines: list[str] = []
    line: list[tuple[str, int]] = []
    used, style = 0, ""

    def flush(upto: int) -> None:
        nonlocal line, used, style
        head, rest = line[:upto], line[upto:]
        start = style
        for piece, size in head:
            if not size and piece.startswith("\033"):
                style = "" if piece == "\033[0m" else style + piece
        body = "".join(p for p, _ in head).rstrip(" ")
        lines.append(start + body + ("\033[0m" if style else ""))
        while rest and rest[0][0] == " ":
            rest = rest[1:]
        line = [(" ", 1)] * indent + rest
        used = sum(s for _, s in line)

    for piece, size in _cells(text):
        if used + size > width:
            spaces = [n for n, (p, _) in enumerate(line) if p == " " and n > indent]
            flush(spaces[-1] if spaces else len(line))
        line.append((piece, size))
        used += size
    if any(size for piece, size in line if piece != " "):
        start = style
        lines.append(start + "".join(p for p, _ in line) + ("\033[0m" if start else ""))
    return lines or [""]


# ---------------------------------------------------------------------- #
# ASCII fallback (one character for one character, so widths do not change)
# ---------------------------------------------------------------------- #

_ASCII = str.maketrans({
    "╭": "+", "╮": "+", "╰": "+", "╯": "+", "├": "+", "┤": "+", "└": "`",
    "─": "-", "│": "|", "✓": "+", "✗": "x", "▲": "!", "●": "*", "○": ".",
    "❯": ">", "◆": "*", "▸": ">", "⎇": "@", "→": ">", "…": "~", "·": "-",
    "−": "-", "•": "*", "█": "#", "░": "-", "↑": "^", "↓": "v", "⏎": "<",
})


def _unicode_ok() -> bool:
    if os.environ.get("CODE_EXEC_ASCII") or os.environ.get("TERM") == "dumb":
        return False
    try:
        "╭─│✓✗▲●○❯◆█░".encode(getattr(sys.stdout, "encoding", None) or "utf-8")
    except (UnicodeEncodeError, LookupError):
        return False
    return True


class PanelMixin:
    """Panels, badges, dividers and status lines."""

    COMPACT_BELOW = 48  # narrower than this, panels drop their side borders

    def __init__(self):
        self.palette = TerminalPalette()
        self.unicode = _unicode_ok()
        self._active_search = None

    def glyphs(self, text: str) -> str:
        return text if self.unicode else text.translate(_ASCII)

    def _is_tty(self) -> bool:
        return (hasattr(sys.stdout, "isatty") and sys.stdout.isatty()) or (
            hasattr(sys.stderr, "isatty") and sys.stderr.isatty()
        )

    def _width(self, max_cols: int | None = None) -> int:
        cap = max_cols or self.MAX_COLS
        if not self._is_tty():
            return cap
        cols = shutil.get_terminal_size((cap, 24)).columns
        return max(20, min(cols - 2, cap))

    def _compact(self, max_cols: int | None = None) -> bool:
        return self._width(max_cols) < self.COMPACT_BELOW

    def _inner(self, max_cols: int | None = None) -> int:
        width = self._width(max_cols)
        return width if self._compact(max_cols) else width - 4

    def _edge(self, left: str, right: str, title: str, border_color: str | None, max_cols: int | None) -> str:
        c = self.palette
        if self._compact(max_cols):
            return self.glyphs(_fit(title.strip(), self._width(max_cols)))
        w = self._width(max_cols)
        b = border_color or c.SLATE
        if title:
            title = _fit(title, w - 4)
            dashes = max(0, w - 3 - _vlen(title))
            return self.glyphs(f"{c.paint(left + '─', b)}{title}{c.paint('─' * dashes + right, b)}")
        return self.glyphs(c.paint(left + "─" * (w - 2) + right, b))

    def panel_top(self, title: str = "", border_color: str | None = None, max_cols: int | None = None) -> str:
        return self._edge("╭", "╮", title, border_color, max_cols)

    def panel_bottom(self, border_color: str | None = None, max_cols: int | None = None) -> str:
        return self._edge("╰", "╯", "", border_color, max_cols)

    def panel_divider(self, label: str = "", border_color: str | None = None, max_cols: int | None = None) -> str:
        c = self.palette
        title = c.paint(f" {label} ", c.WHITE, bold=True) if label else ""
        return self._edge("├", "┤", title, border_color, max_cols)

    def panel_row(self, content: str = "", border_color: str | None = None, max_cols: int | None = None) -> str:
        """One logical row; long content wraps onto further bordered lines."""
        c = self.palette
        inner_w = self._inner(max_cols)
        wrapped = _wrap(content, inner_w)
        if self._compact(max_cols):
            return self.glyphs("\n".join(wrapped))
        b = border_color or c.SLATE
        side = c.paint("│", b)
        return self.glyphs("\n".join(
            f"{side} {part}{' ' * max(0, inner_w - _vlen(part))} {side}" for part in wrapped
        ))

    def render_panel(
        self,
        title: str = "",
        lines: list[str] | None = None,
        border_color: str | None = None,
        max_cols: int | None = None,
        file=None,
    ) -> None:
        print(self.panel_top(title, border_color, max_cols), file=file)
        for line in lines or []:
            if line.startswith(_DIV):
                print(self.panel_divider(line[len(_DIV):], border_color, max_cols), file=file)
            else:
                print(self.panel_row(line, border_color, max_cols), file=file)
        print(self.panel_bottom(border_color, max_cols), file=file)

    @staticmethod
    def _line_count(text: str | None) -> int:
        return 0 if not text else text.count("\n") + 1

    def _title(self, text: str, kind: str = "plain") -> str:
        icon, color_name = self._KINDS[kind]
        color = getattr(self.palette, color_name)
        label = f" {icon} {text} " if icon else f" {text} "
        return self.palette.paint(label, color, bold=True)

    def status(self, kind: str, text: str) -> str:
        """An icon and message in the colour of its meaning."""
        icon, color_name = self._KINDS[kind]
        color = getattr(self.palette, color_name)
        return f"{self.palette.paint(icon or ' ', color, bold=True)} {text}"

    def note(self, text: str, kind: str = "info", file=None) -> None:
        """A single status line outside any panel."""
        print(self.glyphs(f"  {self.status(kind, text)}"), file=file, flush=True)

    def key_hints(self, hints: list[tuple[str, str]]) -> str:
        c = self.palette
        return "   ".join(f"{c.paint(key, c.CORAL, bold=True)} {c.paint(label, c.SLATE)}" for key, label in hints)

    def progress_bar(self, done: int, total: int, width: int = 12) -> str:
        c = self.palette
        filled = width if total <= 0 else min(width, max(0, round(width * done / total)))
        return self.glyphs(c.paint("█" * filled, c.GREEN) + c.paint("░" * (width - filled), c.SLATE))

    def _line(self, text: str = "", color: str | None = None, bold: bool = False) -> str:
        """One row of panel content with the standard 2-space gutter."""
        if color:
            return f"  {self.palette.paint(text, color, bold)}"
        return f"  {text}"

    def _kv(self, label: str, value: str) -> str:
        """Aligned `label   value` row (label dim, value pre-coloured by caller)."""
        return f"  {self.palette.paint(f'{label:<12} ', self.palette.SLATE)}{value}"

    def _tip(self, text: str) -> str:
        c = self.palette
        return f"  {c.paint('Tip', c.AMBER, bold=True)}  {c.paint(text, c.SLATE)}"

    def _divider(self, label: str = "") -> str:
        return _DIV + label

    def _card(self, title: str, kind: str, lines: list[str], wide: bool = False, file=None) -> None:
        """Standard message card: blank line, titled panel, blank line."""
        c = self.palette
        border = {"err": c.RED, "warn": c.AMBER}.get(kind)
        print(file=file)
        self.render_panel(
            title=self._title(title, kind),
            lines=lines,
            border_color=border,
            max_cols=self.WIDE_COLS if wide else self.MAX_COLS,
            file=file,
        )
        print(file=file)

    def _diff_line(self, line: str) -> str:
        c = self.palette
        line = sanitize(line)
        if line.startswith(("---", "+++")):
            return c.paint(line, c.CYAN, bold=True)
        if line.startswith("@@"):
            return c.paint(line, c.AMBER)
        if line.startswith("+"):
            return c.paint(line, c.GREEN)
        if line.startswith("-"):
            return c.paint(line, c.RED)
        return c.paint(line, c.SLATE)

    def _badge(self, cmd: str) -> str:
        """Fixed-width (9 col) command badge, coloured by what the command does."""
        c = self.palette
        colors = {
            "CREATE": c.GREEN, "TOUCH": c.GREEN, "MKDIR": c.GREEN,
            "APPEND": c.GREEN, "PREPEND": c.GREEN,
            "INSERT_BEFORE": c.GREEN, "INSERT_AFTER": c.GREEN,
            "EDIT": c.AMBER, "EDIT_RANGE": c.AMBER, "REPLACE_SYMBOL": c.AMBER, "PATCH": c.AMBER, "REPLACE_ALL": c.AMBER,
            "DELETE": c.RED,
            "MOVE": c.CYAN, "COPY": c.CYAN, "RENAME": c.CYAN,
            "CHMOD": c.CYAN, "COMMIT": c.CYAN,
            "RUN": c.CORAL,
            "FETCH": c.CYAN,
        }
        label = self._BADGE_LABELS.get(cmd, cmd)
        return c.paint(f" {label[:7]:<7} ", colors.get(cmd, c.SLATE), bold=True)
