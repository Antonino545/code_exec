"""
code_exec_ui_prompts.py - Everything that waits for an answer from the user.
"""
from __future__ import annotations

from pathlib import Path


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

    def interactive_menu(self, root: Path) -> str:
        c = self.palette
        self.header(root)

        def row(key: str, label: str, desc: str) -> str:
            return f"  {c.paint(key, c.CORAL, bold=True)}  {c.paint(f'{label:<20}', c.WHITE, bold=True)}{c.paint(desc, c.SLATE)}"

        lines = [
            row("1", "Copy project", "paste into your AI chat"),
            row("2", "Copy instructions", "paste into your AI chat"),
            row("3", "Apply AI reply", "from your clipboard"),
            self._divider(),
            row("4", "Preview only", "no files changed"),
            row("5", "Undo", "revert the last plan"),
            row("6", "Watch clipboard", "apply plans as you copy"),
            row("7", "Commit message", "copy a diff prompt"),
            self._divider(),
            row("h", "Help", "all commands and options"),
            row("q", "Exit", ""),
        ]
        self.render_panel(title=self._title("Actions", "brand"), lines=lines)
        print()
        try:
            choice = self.prompt_choice("Choose an option [1-7/h/q]", default="q").lower()
        except (EOFError, KeyboardInterrupt):
            print()
            return "q"
        # Menu numbers -> action codes understood by the CLI dispatcher.
        return {"1": "b", "2": "3", "3": "1", "4": "2", "5": "6", "6": "w", "7": "7", "h": "4"}.get(choice, choice)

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

    def confirm(self, diff_text: str | None = None, on_view_tree=None) -> bool:
        options = ["y/N"]
        hints = []
        if diff_text:
            options.append("v")
            hints.append("v: view diff")
        if on_view_tree:
            options.append("t")
            hints.append("t: view tree")

        hint_body = "/".join(options)
        hint_extra = f" ({', '.join(hints)})" if hints else ""
        prompt_str = f"Apply these changes? [{hint_body}]{hint_extra}"

        while True:
            answer = self.prompt_choice(prompt_str, default="n").lower()
            if answer in {"v", "view"} and diff_text:
                self.show_diff(diff_text)
                continue
            if answer in {"t", "tree"} and on_view_tree:
                on_view_tree()
                continue
            return answer in {"y", "yes"}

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
            lines.append(self._line(f"  {np}", c.RED))
        lines.append(self._line(""))
        lines.append(self._line("Actual in file:", c.SLATE))
        for cp in cand_preview:
            lines.append(self._line(f"  {cp}", c.GREEN))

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
                lines.append(self._line(f"      {cand.preview}", c.SLATE))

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
