"""
code_exec_ui_base.py - Colours, text fitting and the bordered panel primitives.
"""
from __future__ import annotations

import os
import re
import shutil
import sys
from pathlib import Path


class TerminalPalette:
    """ANSI 24-bit / 256-color palette with theme switching."""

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


_ANSI_STRIP_RE = re.compile(r"\033\[[0-9;]*m")


_DIV = "\x00div:"  # sentinel: a panel "line" that renders as a divider


def _vlen(text: str) -> int:
    """Calculates visible character length without counting ANSI escape bytes."""
    return len(_ANSI_STRIP_RE.sub("", text))


def _fit(text: str, width: int) -> str:
    """Truncate to `width` visible characters (ANSI-aware) so nothing breaks the border."""
    if _vlen(text) <= width:
        return text
    out: list[str] = []
    visible, i, limit = 0, 0, max(0, width - 1)
    while i < len(text) and visible < limit:
        m = _ANSI_STRIP_RE.match(text, i)
        if m:
            out.append(m.group())
            i = m.end()
            continue
        out.append(text[i])
        visible += 1
        i += 1
    reset = "\033[0m" if "\033[" in text else ""
    return "".join(out) + "…" + reset


class PanelMixin:
    """Colours, text fitting and the bordered panel primitives."""

    def __init__(self):
        self.palette = TerminalPalette()
        self._active_search = None

    def _width(self, max_cols: int | None = None) -> int:
        target_cap = max_cols or self.MAX_COLS
        is_tty = (hasattr(sys.stdout, "isatty") and sys.stdout.isatty()) or (
            hasattr(sys.stderr, "isatty") and sys.stderr.isatty()
        )
        if not is_tty:
            return target_cap
        cols = shutil.get_terminal_size((target_cap, 24)).columns
        return min(max(cols - 4, 58), target_cap)

    def _edge(self, left: str, right: str, title: str, border_color: str | None, max_cols: int | None) -> str:
        c = self.palette
        w = self._width(max_cols)
        b = border_color or c.SLATE
        if title:
            dashes = max(0, w - 3 - _vlen(title))
            return f"{c.paint(left + '─', b)}{title}{c.paint('─' * dashes + right, b)}"
        return c.paint(left + "─" * (w - 2) + right, b)

    def panel_top(self, title: str = "", border_color: str | None = None, max_cols: int | None = None) -> str:
        return self._edge("╭", "╮", title, border_color, max_cols)

    def panel_bottom(self, border_color: str | None = None, max_cols: int | None = None) -> str:
        return self._edge("╰", "╯", "", border_color, max_cols)

    def panel_divider(self, label: str = "", border_color: str | None = None, max_cols: int | None = None) -> str:
        c = self.palette
        title = c.paint(f" {label} ", c.WHITE, bold=True) if label else ""
        return self._edge("├", "┤", title, border_color, max_cols)

    def panel_row(self, content: str = "", border_color: str | None = None, max_cols: int | None = None) -> str:
        c = self.palette
        inner_w = self._width(max_cols) - 4
        b = border_color or c.SLATE
        content = _fit(content, inner_w)
        pad = max(0, inner_w - _vlen(content))
        return f"{c.paint('│', b)} {content}{' ' * pad} {c.paint('│', b)}"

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

    def _line(self, text: str = "", color: str | None = None, bold: bool = False) -> str:
        """One row of panel content with the standard 2-space gutter."""
        if color:
            return f"  {self.palette.paint(text, color, bold)}"
        return f"  {text}"

    def _kv(self, label: str, value: str) -> str:
        """Aligned `label   value` row (label dim, value pre-coloured by caller)."""
        return f"  {self.palette.paint(f'{label:<8}', self.palette.SLATE)}{value}"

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
        return c.paint(f" {label:<7} ", colors.get(cmd, c.SLATE), bold=True)
