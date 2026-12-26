"""
code_exec_ui_prompts.py - Everything that waits for an answer from the user.
"""
from __future__ import annotations

from typing import Any

import shutil
import sys
from pathlib import Path

import code_exec_ui_keys as keys
from code_exec_ui_base import _DIV, _fit, sanitize


class PromptMixin:
    """Everything that waits for an answer from the user."""

    def prompt_choice(self, prompt_text: str, default: str = "") -> str:
        self.stop_searching()
        c = self.palette
        text = prompt_text.strip().rstrip(":")
        prompt_str = f"  {c.paint('❯', c.CORAL, bold=True)} {c.paint(text, c.WHITE, bold=True)} "
        try:
            val = input(prompt_str).strip()
            return val if val else default
        except KeyboardInterrupt:
            print()
            raise
        except EOFError:
            print()
            return default

    # key, label, description, what typing the key means to the CLI dispatcher
    MENU_PRIMARY = (("3", "Apply AI reply", "from your clipboard"),)
    MENU_ACTIONS = (
        ("1", "Copy project", "paste into your AI chat"),
        ("2", "Copy instructions", "paste into your AI chat"),
        ("4", "Undo", "revert the last plan"),
        ("5", "Watch clipboard", "apply plans as you copy"),
    )
    MENU_FOOTER = (
        ("+", "More…", "mode, theme, update, docs"),
        ("h", "Help", "all commands and options"),
        ("q", "Exit", ""),
    )
    MENU_MORE = (
        ("m", "Mode", "change when you are asked"),
        ("t", "Theme", "next colour theme"),
        ("u", "Update", "install the latest version"),
        ("d", "Docs", "open the online guide"),
        ("b", "Back", "return to main menu"),
    )
    _MENU_CODES = {"1": "b", "2": "3", "3": "1", "4": "6", "5": "w", "h": "4"}

    def clipboard_status(self) -> tuple[str, int]:
        """("ready", operations) | ("empty", 0) | ("unknown", 0). Read only."""
        try:
            from code_exec_parser import extract_plan, get_clipboard, parse_operations

            text = get_clipboard()
        except Exception:
            return "unknown", 0
        try:
            count = len(parse_operations(extract_plan(text))) if text.strip() else 0
        except Exception:
            count = 0
        return ("ready", count) if count else ("empty", 0)

    def _menu_row(self, key: str, label: str, desc: str, selected: bool, primary: bool = False) -> str:
        c = self.palette
        if key == "m":
            label = f"Mode: {self.mode}"
        pointer = c.paint("❯", c.CORAL, bold=True) if selected else " "
        name = c.paint(f"{label:<20}", c.CORAL if selected or primary else c.WHITE, bold=True)
        return f"{pointer} {c.paint(key, c.CORAL, bold=True)}  {name}{c.paint(desc, c.SLATE)}"

    def menu_lines(self, current: str = "", clipboard: tuple[str, int] = ("unknown", 0)) -> list[str]:
        state, count = clipboard
        if state == "ready":
            noun = "operation" if count == 1 else "operations"
            status = self.status("ok", f"Plan on clipboard: {count} {noun}")
        elif state == "empty":
            status = self.status("plain", self.palette.paint("No plan on clipboard", self.palette.SLATE))
        else:
            status = self.status("plain", self.palette.paint("Clipboard not checked", self.palette.SLATE))

        def rows(items, primary=False):
            return [self._menu_row(k, l, d, k == current, primary) for k, l, d in items]

        return (
            [f"  {status}"]
            + rows(self.MENU_PRIMARY, primary=True)
            + [self._divider()]
            + rows(self.MENU_ACTIONS)
            + [self._divider()]
            + rows(self.MENU_FOOTER)
        )

    def _panel_lines(self, title: str, lines: list[str]) -> list[str]:
        """A panel as single-height rows, so it can be redrawn in place."""
        width = self._inner()
        out = [self.panel_top(title)]
        for line in lines:
            if line.startswith(_DIV):
                out.append(self.panel_divider(line[len(_DIV):]))
            else:
                out.append(self.panel_row(_fit(line, width)))
        out.append(self.panel_bottom())
        return out

    def _select(self, values, default, render, shortcuts, cancel, toggle=None) -> str | None:
        """Arrow-key selection, or None when the terminal cannot do it."""
        if not keys.supported():
            return None
        rows = shutil.get_terminal_size((80, 24)).lines
        if len(render(default)) >= rows:
            return None  # too short to redraw in place
        self.stop_searching()

        def write(text: str) -> None:
            sys.stdout.write(text)
            sys.stdout.flush()

        with keys.key_reader() as read:
            return keys.select_value(values, default, render, read, write, shortcuts, cancel, toggle)

    def _more_menu(self) -> str:
        """Expandable secondary menu (mode, theme, update, docs)."""
        values = [key for key, _, _ in self.MENU_MORE]
        title = self._title("More", "brand")
        hints = self.glyphs("  " + self.key_hints([("↑↓", "move"), ("enter", "select"), ("esc", "back")]))

        def render(current: str) -> list[str]:
            rows = [self._menu_row(k, l, d, k == current) for k, l, d in self.MENU_MORE]
            return self._panel_lines(title, rows) + [_fit(hints, self._width())]

        shortcuts = {key: key for key in values}
        choice = self._select(values, "m", render, shortcuts, cancel="b")
        if choice is None:
            rows = [self._menu_row(k, l, d, False) for k, l, d in self.MENU_MORE]
            self.render_panel(title=title, lines=rows)
            choice = self.prompt_choice("Choose an option [m/t/u/d/b]", default="b").lower()
        return choice

    def interactive_menu(self, root: Path) -> str:
        self.header(root)
        clipboard = self.clipboard_status()
        items = self.MENU_PRIMARY + self.MENU_ACTIONS + self.MENU_FOOTER
        values = [key for key, _, _ in items]
        title = self._title("Actions", "brand")
        hints = self.glyphs("  " + self.key_hints([("↑↓", "move"), ("enter", "select"), (":", "type a command"), ("esc", "exit")]))

        def render(current: str) -> list[str]:
            return self._panel_lines(title, self.menu_lines(current, clipboard)) + [_fit(hints, self._width())]

        shortcuts = {key: key for key in values}
        # Direct single-letter shortcuts keep working without expanding More.
        shortcuts.update({key: key for key in ("m", "t", "u", "d", "w", "b", "c")})
        shortcuts[":"] = ":"
        try:
            default = "3" if clipboard[0] == "ready" else "1"
            while True:
                choice = self._select(values, default, render, shortcuts, cancel="q")
                if choice is None:
                    self.render_panel(title=title, lines=self.menu_lines(clipboard=clipboard))
                    choice = self.prompt_choice("Choose an option [1-5/+/h/q]", default="q").lower()
                elif choice == ":":
                    choice = self.prompt_choice("Command:", default="q").lower()
                if choice == "+":
                    sub = self._more_menu()
                    if sub in {"b", "back"}:
                        default = "+"
                        continue
                    choice = sub
                break
        except (EOFError, KeyboardInterrupt):
            print()
            return "q"
        # Menu numbers -> action codes understood by the CLI dispatcher.
        return self._MENU_CODES.get(choice, choice)

    def open_web_guide(self) -> None:
        import webbrowser
        c = self.palette
        url = "https://github.com/Antonino545/code_exec/blob/main/GUIDE.md"
        lines = [
            self._line("Opening online documentation & guide in your browser...", c.WHITE, bold=True),
            self._kv("URL", c.paint(url, c.CYAN, bold=True)),
            self._tip("Star or bookmark the repository for updates and examples."),
        ]
        self._card("GitHub Guide", "info", lines)
        try:
            webbrowser.open(url)
        except Exception:
            pass

    def approve(
        self,
        asks: list[tuple[str, str]],
        rememberable: list[str],
        diff_text: str | None = None,
        on_view_tree=None,
    ) -> str:
        """The one approval screen. Returns "yes", "always" or "no"."""
        c = self.palette
        if asks:
            lines = []
            for what, why in asks:
                lines.append(self._line(sanitize(what).replace("\n", " "), c.WHITE, bold=True))
                lines.append(self._line(f"  {why}", c.SLATE))
            self._card("Needs your approval", "warn", lines)

        options = [("y", "Yes, apply")]
        if rememberable:
            options.append(("a", "Yes, don't ask again for unrecognised commands here"))
        if diff_text:
            options.append(("d", "View diff"))
        if on_view_tree:
            options.append(("t", "View tree"))
        options.append(("n", "No, go back"))
        values = [key for key, _ in options]

        def render(current: str) -> list[str]:
            width = self._width()
            rows = [_fit(f"  {c.paint('Apply these changes?', c.WHITE, bold=True)}", width)]
            for key, label in options:
                chosen = key == current
                pointer = c.paint("❯", c.CORAL, bold=True) if chosen else " "
                text = c.paint(label, c.CORAL if chosen else c.WHITE, bold=chosen)
                rows.append(_fit(f"  {pointer} {c.paint(key, c.CORAL, bold=True)}  {text}", width))
            rows.append(_fit("  " + self.key_hints([("↑↓", "move"), ("enter", "select"), ("esc", "cancel")]), width))
            return [self.glyphs(row) for row in rows]

        shortcuts = {key: key for key in values}
        shortcuts["v"] = "d"
        current = "n"  # Enter alone never applies
        while True:
            answer = self._select(values, current, render, shortcuts, cancel="n")
            if answer is None:  # typed prompt
                print(self.glyphs("  " + "  ".join(
                    c.paint(f"[{key.upper() if key == 'n' else key}] {label}", c.SLATE) for key, label in options
                )))
                answer = self.prompt_choice("Apply these changes?", default="n").lower()
            if answer in {"d", "diff", "v", "view"} and diff_text:
                self.show_diff(diff_text)
                current = "d"
                continue
            if answer in {"t", "tree"} and on_view_tree:
                on_view_tree()
                current = "t"
                continue
            if answer in {"a", "always"} and rememberable:
                return "always"
            return "yes" if answer in {"y", "yes"} else "no"

    def resolve_fuzzy_match(
        self,
        target: str,
        needle: str,
        doc_lines: list[str],
        candidate: Any,
    ) -> bool:
        """
        Interactive panel prompting the user to accept/reject a borderline fuzzy match.
        Options: [a] Accept, [v] View Diff, [s] Skip, [q] Abort.
        """
        self.stop_searching()
        c = self.palette
        s_line = candidate.start_line
        e_line = candidate.end_line
        pct = int(candidate.similarity * 100)
        cand_lines = doc_lines[s_line : e_line + 1]

        needle_lines = needle.strip().split("\n")
        needle_preview = [f"- {ln}" for ln in needle_lines[:3]]
        if len(needle_lines) > 3:
            needle_preview.append(f"  ... (+{len(needle_lines) - 3} more lines)")

        cand_preview = [f"+ {ln}" for ln in cand_lines[:3]]
        if len(cand_lines) > 3:
            cand_preview.append(f"  ... (+{len(cand_lines) - 3} more lines)")

        lines = [
            self._line(f"Borderline match ({pct}% similarity) at lines {s_line + 1}-{e_line + 1}", c.AMBER, bold=True),
            self._line(""),
            self._line("Expected (SEARCH block):", c.SLATE),
        ]
        for np in needle_preview:
            lines.append(self._line(f"  {sanitize(np)}", c.RED))
        lines.append(self._line(""))
        lines.append(self._line("Actual in file:", c.SLATE))
        for cp in cand_preview:
            lines.append(self._line(f"  {sanitize(cp)}", c.GREEN))

        lines.append(self._divider())
        lines.append(self._line("  [a] Accept match    [v] View full diff    [s] Skip    [q] Abort", c.WHITE))

        self._card(f"🛡️ Fuzzy Match Resolver · {target}", "warn", lines)

        while True:
            choice = self.prompt_choice("Resolve match? [a/v/s/q]", default="a").strip().lower()
            if not choice or choice in {"a", "accept", "y", "yes"}:
                return True
            if choice in {"v", "view", "diff"}:
                import difflib
                diff = list(
                    difflib.unified_diff(
                        needle_lines,
                        cand_lines,
                        fromfile="Expected (SEARCH)",
                        tofile=f"{target} (lines {s_line + 1}-{e_line + 1})",
                        lineterm="",
                    )
                )
                self.show_diff("\n".join(diff))
                continue
            if choice in {"s", "skip", "n", "no"}:
                return False
            if choice in {"q", "quit", "abort", "exit"}:
                raise KeyboardInterrupt()
            print(c.paint("  Please select [a]ccept, [v]iew diff, [s]kip, or [q]uit.", c.AMBER))

    def resolve_fuzzy_ambiguity(
        self,
        target: str,
        candidates: list[Any],
    ) -> Any | None:
        """
        Interactive selection panel when multiple close fuzzy candidates are detected.
        """
        self.stop_searching()
        c = self.palette
        lines = [
            self._line(f"Multiple candidates detected for SEARCH block in {target}:", c.AMBER, bold=True),
            self._line(""),
        ]
        for idx, cand in enumerate(candidates[:5], 1):
            pct = int(cand.similarity * 100)
            lines.append(self._line(f"  [{idx}] Lines {cand.start_line + 1}-{cand.end_line + 1} ({pct}% similarity)", c.CYAN, bold=True))
            if cand.preview:
                lines.append(self._line(f"      {sanitize(cand.preview)}", c.SLATE))

        lines.append(self._divider())
        lines.append(self._line(f"  Select candidate [1-{min(len(candidates), 5)}] or [q] to Abort", c.WHITE))

        self._card(f"🛡️ Disambiguate Matches · {target}", "warn", lines)

        while True:
            choice = self.prompt_choice(f"Select candidate [1-{min(len(candidates), 5)}/q]", default="1").strip().lower()
            if not choice or choice == "1":
                return candidates[0]
            if choice.isdigit():
                num = int(choice)
                if 1 <= num <= min(len(candidates), 5):
                    return candidates[num - 1]
            if choice in {"q", "quit", "abort", "exit"}:
                return None
            print(c.paint(f"  Please select a number between 1 and {min(len(candidates), 5)}, or [q] to abort.", c.AMBER))
