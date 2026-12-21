"""
code_exec_ui.py - Modern, minimal terminal UI inspired by Claude Code.

Visual language
---------------
* One panel style for everything (rounded box, titled top edge, optional dividers).
* One icon per meaning:  ✓ success   ✗ error   ▲ warning   ● info   ❯ running   ◆ brand
* One colour per meaning: green ok / red error / amber warn+edit / cyan info+move / coral brand+run.
* Aligned columns everywhere (plan, guide, menu) and lines that never overflow the border.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import time
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING

from code_exec_ui_base import (
    _ANSI_STRIP_RE,
    _DIV,
    PanelMixin,
    TerminalPalette,
    _fit,
    _vlen,
)
from code_exec_ui_messages import MessageMixin
from code_exec_ui_notify import play_system_sound, send_notification  # noqa: F401
from code_exec_ui_prompts import PromptMixin

if TYPE_CHECKING:
    from code_exec import Operation


class _TreeNode:
    def __init__(self, name: str, is_dir: bool = False):
        self.name = name
        self.is_dir = is_dir
        self.action = ""
        self.extra = ""
        self.children: dict[str, _TreeNode] = {}


class TerminalUI(PromptMixin, MessageMixin, PanelMixin):
    """Claude Code inspired TUI with responsive boxed cards and status panels."""

    MAX_COLS = 100    # standard panel width cap
    WIDE_COLS = 240   # diffs / diagnostics: use the whole terminal

    # kind -> (icon, palette colour name)
    _KINDS = {
        "ok": ("✓", "GREEN"),
        "err": ("✗", "RED"),
        "warn": ("▲", "AMBER"),
        "info": ("●", "CYAN"),
        "run": ("❯", "CYAN"),
        "brand": ("◆", "CORAL"),
        "plain": ("", "WHITE"),
    }

    def stop_searching(self) -> None:
        """Immediately stop and clear any active searching animation thread."""
        active = getattr(self, "_active_search", None)
        if active is not None:
            try:
                active.stop()
            finally:
                self._active_search = None


    # ------------------------------------------------------------------ #
    # Panel primitives
    # ------------------------------------------------------------------ #

    # ------------------------------------------------------------------ #
    # Building blocks (used by every screen so they all look the same)
    # ------------------------------------------------------------------ #

    _BADGE_LABELS = {"REPLACE_ALL": "REPLACE", "INSERT_BEFORE": "BEFORE", "INSERT_AFTER": "AFTER"}

    # ------------------------------------------------------------------ #
    # Plan display
    # ------------------------------------------------------------------ #

    def _op_parts(self, op: Operation) -> tuple[str, str, int, int]:
        """Return (target, stat, added_lines, removed_lines) for one operation."""
        c = self.palette
        cmd, args = op.command, op.args
        add = rem = 0
        target = str(args[0]) if args else ""

        if cmd in {"MOVE", "COPY", "RENAME"}:
            return f"{args[0]} {c.paint('→', c.SLATE)} {args[1]}", "", 0, 0
        if cmd == "CHMOD":
            return f"{args[0]} {c.paint(args[1], c.WHITE)}", "", 0, 0
        if cmd == "COMMIT":
            return c.paint(f'"{args[0]}"', c.WHITE), "", 0, 0
        if cmd == "FETCH":
            range_info = f" {c.paint(f'lines {args[1]}', c.CYAN)}" if len(args) > 1 and args[1] else ""
            return f"{args[0]}{range_info}", "", 0, 0
        if cmd == "CREATE":
            add = self._line_count(op.data)
        elif cmd == "REPLACE_SYMBOL":
            add = self._line_count(op.data)
            target = f"{target} {args[1]}"
        elif cmd in {"EDIT", "EDIT_RANGE", "REPLACE_ALL"}:
            rem, add = self._line_count(op.data), self._line_count(op.extra)
            if cmd == "EDIT_RANGE" and len(args) >= 3:
                target = f"{target} lines {args[1]}-{args[2]} (exact)"
        elif cmd == "PATCH":
            for ln in (op.data or "").splitlines():
                if ln.startswith("+") and not ln.startswith("+++"):
                    add += 1
                elif ln.startswith("-") and not ln.startswith("---"):
                    rem += 1
        elif cmd in {"INSERT_BEFORE", "INSERT_AFTER"}:
            add = self._line_count(op.extra)
        elif cmd in {"APPEND", "PREPEND"}:
            add = self._line_count(op.data)
        elif cmd == "RUN":
            target = " ".join(str(a) for a in args)

        stat: list[str] = []
        if add:
            stat.append(c.paint(f"+{add}", c.GREEN))
        if rem:
            stat.append(c.paint(f"−{rem}", c.RED))
        if cmd == "REPLACE_ALL":
            stat.append(c.paint("all", c.SLATE))
        return target, " ".join(stat), add, rem

    def describe_op(self, op: Operation) -> str:
        target, stat, _, _ = self._op_parts(op)
        return f"{self._badge(op.command)} {target} {stat}".rstrip()

    def show_plan(
        self,
        operations: list[Operation],
        deferred_reason: str | None = None,
        deferred_count: int = 0,
    ) -> None:
        c = self.palette
        total = len(operations)
        inner_w = self._width() - 4
        nw = len(str(total))
        parts = [self._op_parts(op) for op in operations]

        # Column layout: gutter(2) index(nw) gap(2) badge(9) gap(1) target  gap(2) stat
        stat_w = max((_vlen(p[1]) for p in parts), default=0)
        cap = max(20, inner_w - (2 + nw + 2 + 9 + 1) - (stat_w + 2 if stat_w else 0))
        target_w = min(max((_vlen(p[0]) for p in parts), default=0), cap)

        lines = [""]
        files: set[str] = set()
        total_add = total_rem = 0
        for idx, (op, (target, stat, add, rem)) in enumerate(zip(operations, parts), 1):
            target = _fit(target, target_w)
            pad = " " * (target_w - _vlen(target))
            num = c.paint(f"{idx:>{nw}}", c.SLATE)
            lines.append(f"  {num}  {self._badge(op.command)} {target}{pad}  {stat}".rstrip())
            if op.command not in {"RUN", "COMMIT"} and op.args:
                files.add(str(op.args[0]))
            total_add += add
            total_rem += rem

        lines.append("")
        if deferred_count:
            lines.append(self._line(f"▲ {deferred_count} op(s) after {deferred_reason} verified at runtime", c.AMBER))
            lines.append("")
        if files:
            summary = [c.paint(f"{len(files)} file{'s' if len(files) != 1 else ''}", c.SLATE)]
            if total_add:
                summary.append(c.paint(f"+{total_add}", c.GREEN))
            if total_rem:
                summary.append(c.paint(f"−{total_rem}", c.RED))
            lines += [self._divider(), self._line("  ".join(summary))]

        noun = "operation" if total == 1 else "operations"
        self.render_panel(title=self._title(f"Plan · {total} {noun}", "brand"), lines=lines)
        print()

    # ------------------------------------------------------------------ #
    # Guide / banner / header / menu
    # ------------------------------------------------------------------ #

    def show_guide(self) -> None:
        c = self.palette
        lines: list[str] = []

        def row(label: str, args: str, color: str, note: str = "", bold: bool = False) -> None:
            # Pad the plain label first, then colour it, so columns align with or without ANSI.
            gap = " " * max(1, 24 - len(label))
            text = f"{c.paint(label, color, bold=bold)}{gap}{c.paint(args, c.SLATE)}"
            lines.append(self._line(f"{text} {note}" if note else text))

        lines.append(self._divider("How it works"))
        lines.append(self._line(f"{c.paint('1.', c.CORAL, bold=True)} {c.paint('code-exec bundle', c.CYAN)}  copy your project, paste it into your AI chat"))
        lines.append(self._line(f"{c.paint('2.', c.CORAL, bold=True)} {c.paint('code-exec -p', c.CYAN)}      copy the instructions (or install SKILL.md once)"))
        lines.append(self._line(f"{c.paint('3.', c.CORAL, bold=True)} {c.paint('code-exec apply', c.GREEN)}   after copying the AI's reply"))

        lines.append(self._divider("Commands"))
        row("code-exec", "Open the menu", c.WHITE)
        row("code-exec apply", "Apply the plan from your clipboard", c.WHITE)
        row("code-exec bundle", "Copy a compact project summary", c.WHITE)
        row("code-exec watch", "Apply plans as you copy them", c.WHITE)
        row("code-exec undo", "Revert the last applied plan", c.WHITE)
        row("code-exec update", "Install the latest version", c.WHITE)

        lines.append(self._divider("Options"))
        row("-p, --prompt", "Copy the AI instructions (--short: compact)", c.CYAN)
        row("-c, --commit-prompt", "Copy a diff prompt for a commit message", c.CYAN)
        row("--diff", "Show changes before applying", c.CYAN)
        row("--dry-run", "Preview without changing files", c.CYAN)
        row("--yes", "Apply without asking", c.CYAN)
        row("--with-tests", "bundle: outline test files too", c.CYAN)
        row("--full", "bundle: include full file contents", c.CYAN)
        lines.append("")
        self._card("code-exec · Help", "brand", lines)

    def banner(self) -> None:
        c = self.palette
        print()
        print(f"  {c.paint('◆', c.CORAL)} {c.paint('code-exec', c.WHITE, bold=True)} {c.paint('v1.3', c.SLATE)}")
        print()

    def header(self, root: Path) -> None:
        c = self.palette
        inner_w = self._width() - 4
        self.banner()
        path = str(root)
        home = str(Path.home())
        if path == home or path.startswith(home + os.sep):
            path = "~" + path[len(home):]
        if len(path) > inner_w - 6:
            path = "…" + path[-(inner_w - 7):]

        git_info = ""
        git_dir = root / ".git"
        if git_dir.exists():
            try:
                import subprocess
                branch_res = subprocess.run(["git", "branch", "--show-current"], cwd=root, capture_output=True, text=True, timeout=2)
                branch = branch_res.stdout.strip()
                if branch:
                    status_res = subprocess.run(["git", "status", "--porcelain"], cwd=root, capture_output=True, text=True, timeout=2)
                    dirty = len(status_res.stdout.strip().splitlines()) if status_res.stdout.strip() else 0
                    stat_badge = f"{dirty} modified" if dirty else "clean"
                    stat_color = c.AMBER if dirty else c.GREEN
                    git_info = f"  {c.paint('⎇', c.CYAN)} {c.paint(branch, c.WHITE, bold=True)} ({c.paint(stat_badge, stat_color)})"
            except Exception:
                pass

        proj_line = f"{c.paint('▸', c.CORAL)} {c.paint(path, c.WHITE, bold=True)}{git_info}"
        self.render_panel(
            title=self._title("Project", "brand"),
            lines=[self._line(proj_line)],
        )
        print()

    def project_root(self, root: Path) -> None:
        self.header(root)

    # ------------------------------------------------------------------ #
    # Apply flow
    # ------------------------------------------------------------------ #

    def start_apply(self, total: int) -> None:
        noun = "step" if total == 1 else "steps"
        print(self.panel_top(self._title(f"Executing · {total} {noun}", "run")))

    def step_done(self, idx: int, total: int, message: str) -> None:
        c = self.palette
        icon = c.paint("✓", c.GREEN)
        step = c.paint(f"{idx:>{len(str(total))}}/{total}", c.SLATE)
        print(self.panel_row(f"  {icon} {step}  {message}"))

    def command(self, cmd: str) -> None:
        c = self.palette
        prompt = c.paint("❯", c.CYAN, bold=True)
        print(self.panel_row(f"  {prompt} {c.paint(cmd, c.WHITE)}"), flush=True)

    def build_tree_lines(self, operations: list[Operation]) -> list[str]:
        root_nodes: dict[str, _TreeNode] = {}

        for op in operations:
            cmd = op.command
            args = op.args
            if cmd in {"RUN", "COMMIT", "FETCH"} or not args:
                continue
            if cmd in {"MOVE", "COPY", "RENAME"}:
                src = str(args[0])
                dst = str(args[1])
                target_is_dir = src.endswith("/") or dst.endswith("/")
                action = "move" if cmd in {"MOVE", "RENAME"} else "copy"
                extra = f"from {src}"
                raw_path = dst
            elif cmd == "CHMOD":
                raw_path = str(args[0])
                target_is_dir = False
                action = ""
                extra = str(args[1]) if len(args) > 1 else ""
            elif cmd == "DELETE":
                raw_path = str(args[0])
                target_is_dir = raw_path.endswith("/")
                action = "delete"
                extra = ""
            elif cmd == "MKDIR":
                raw_path = str(args[0])
                target_is_dir = True
                action = "mkdir"
                extra = ""
            elif cmd in {"CREATE", "TOUCH"}:
                raw_path = str(args[0])
                target_is_dir = False
                action = "create"
                extra = ""
            else:
                raw_path = str(args[0])
                target_is_dir = False
                action = "edit"
                extra = ""

            clean = raw_path.strip().replace("\\", "/").rstrip("/")
            parts = [p for p in clean.split("/") if p and p != "."]
            if not parts:
                continue

            curr = root_nodes
            for i, part in enumerate(parts):
                is_leaf = (i == len(parts) - 1)
                part_is_dir = target_is_dir if is_leaf else True
                if part not in curr:
                    curr[part] = _TreeNode(part, is_dir=part_is_dir)
                node = curr[part]
                if part_is_dir:
                    node.is_dir = True
                if is_leaf:
                    if action:
                        node.action = action
                    if extra:
                        node.extra = extra
                curr = node.children

        if not root_nodes:
            return []

        c = self.palette

        def render_children(children: dict[str, _TreeNode], prefix: str = "") -> list[str]:
            out = []
            sorted_nodes = sorted(
                children.values(),
                key=lambda n: (0 if n.is_dir else 1, n.name.lower())
            )
            for idx, child in enumerate(sorted_nodes):
                is_last = (idx == len(sorted_nodes) - 1)
                branch = "└── " if is_last else "├── "
                next_prefix = prefix + ("    " if is_last else "│   ")

                branch_str = c.paint(prefix + branch, c.SLATE)
                if child.is_dir:
                    name_color = c.RED if child.action == "delete" else c.CYAN
                    name_str = c.paint(child.name + "/", name_color, bold=True)
                else:
                    name_color = c.RED if child.action == "delete" else c.WHITE
                    name_str = c.paint(child.name, name_color)

                tags = []
                if child.action == "delete":
                    tags.append(c.paint("deleted", c.RED))
                elif child.action == "move":
                    tags.append(c.paint(child.extra or "moved", c.CYAN))
                elif child.action == "copy":
                    tags.append(c.paint(child.extra or "copied", c.CYAN))
                elif child.extra:
                    tags.append(c.paint(child.extra, c.GREEN if "+" in child.extra else c.SLATE))

                tag_str = f" {c.paint('(', c.SLATE)}{', '.join(tags)}{c.paint(')', c.SLATE)}" if tags else ""
                out.append(f"  {branch_str}{name_str}{tag_str}")

                if child.children:
                    out.extend(render_children(child.children, next_prefix))
            return out

        lines: list[str] = []
        sorted_roots = sorted(
            root_nodes.values(),
            key=lambda n: (0 if n.is_dir else 1, n.name.lower())
        )

        for idx, root in enumerate(sorted_roots):
            if idx > 0:
                lines.append("")
            tags = []
            if root.action == "delete":
                tags.append(c.paint("deleted", c.RED))
            elif root.action == "move":
                tags.append(c.paint(root.extra or "moved", c.CYAN))
            elif root.action == "copy":
                tags.append(c.paint(root.extra or "copied", c.CYAN))
            elif root.extra:
                tags.append(c.paint(root.extra, c.GREEN if "+" in root.extra else c.SLATE))
            tag_str = f" {c.paint('(', c.SLATE)}{', '.join(tags)}{c.paint(')', c.SLATE)}" if tags else ""

            if root.is_dir:
                root_color = c.RED if root.action == "delete" else c.CYAN
                lines.append(f"  {c.paint(root.name + '/', root_color, bold=True)}{tag_str}")
                if root.children:
                    lines.extend(render_children(root.children, prefix="  "))
            else:
                lines.append(f"  {c.paint(root.name, c.WHITE)}{tag_str}")

        return lines

    def show_tree(self, operations: list[Operation]) -> None:
        lines = self.build_tree_lines(operations)
        if not lines:
            return
        self.render_panel(title=self._title("Directory structure", "info"), lines=[""] + lines + [""])
        print()

    @contextmanager
    def running(self, label: str = "Running", delay: float = 0.3):
        """Spinner with elapsed seconds while a slow command runs (terminals only)."""
        if not (hasattr(sys.stdout, "isatty") and sys.stdout.isatty()):
            yield
            return

        done = threading.Event()
        c = self.palette

        def _animate() -> None:
            start = time.monotonic()
            if done.wait(delay):  # Fast commands finish without any flicker.
                return
            frames = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
            idx = 0
            while not done.is_set():
                elapsed = int(time.monotonic() - start)
                sys.stdout.write(
                    f"\r  {c.paint(frames[idx % len(frames)], c.CYAN)} {c.paint(label, c.WHITE)} "
                    f"{c.paint(f'{elapsed}s', c.SLATE)}\033[K"
                )
                sys.stdout.flush()
                idx += 1
                done.wait(0.1)
            sys.stdout.write("\r\033[K")
            sys.stdout.flush()

        thread = threading.Thread(target=_animate, daemon=True)
        thread.start()
        try:
            yield
        finally:
            done.set()
            thread.join(timeout=1)

    def searching(self, target: str):
        """Context manager displaying a live searching indicator during expensive scans."""
        class _SearchStatus:
            def __init__(self, ui_inst, file_target: str):
                self.ui = ui_inst
                self.target = file_target
                self.stop_event = None
                self.thread = None

            def start(self):
                import threading
                import time

                self.stop_event = threading.Event()
                is_tty = hasattr(sys.stdout, "isatty") and sys.stdout.isatty()
                if not is_tty:
                    return self

                c = self.ui.palette

                def _animate():
                    dots = [".  ", ".. ", "...", "   "]
                    idx = 0
                    time.sleep(0.18)
                    while not self.stop_event.is_set():
                        dot = dots[idx % len(dots)]
                        msg = f"\r  {c.paint('●', c.CYAN)} Searching in {c.paint(self.target, c.WHITE)} {c.paint(dot, c.AMBER)}"
                        sys.stdout.write(msg)
                        sys.stdout.flush()
                        idx += 1
                        time.sleep(0.18)
                    sys.stdout.write("\r\033[K")
                    sys.stdout.flush()

                self.thread = threading.Thread(target=_animate, daemon=True)
                self.thread.start()
                return self

            def stop(self):
                if self.stop_event is not None:
                    self.stop_event.set()
                if self.thread and self.thread.is_alive():
                    self.thread.join(timeout=0.3)
                try:
                    sys.stdout.write("\r\033[K")
                    sys.stdout.flush()
                except Exception:
                    pass

            def __enter__(self):
                self.ui._active_search = self
                return self.start()

            def __exit__(self, exc_type, exc_val, exc_tb):
                self.stop()
                if getattr(self.ui, "_active_search", None) is self:
                    self.ui._active_search = None

        return _SearchStatus(self, target)

    def show_diff(self, diff_text: str) -> None:
        c = self.palette
        if not diff_text.strip():
            print(c.paint("\n  No diff detected for planned operations.\n", c.SLATE))
            return
        lines = [self._diff_line(ln.rstrip()) for ln in diff_text.splitlines()]
        self._card("Proposed diff", "info", lines, wide=True)

    def cancelled(self) -> None:
        c = self.palette
        print(c.paint("  Cancelled. No files were modified.\n", c.SLATE))

    def done(self) -> None:
        c = self.palette
        print(self.panel_bottom())  # close the "Executing" panel
        lines = [
            self._line("All operations applied cleanly.", c.WHITE, bold=True),
            self._kv("Review", c.paint("git diff", c.CYAN)),
        ]
        self._card("Success", "ok", lines)

    def dry_run(self) -> None:
        c = self.palette
        print(self.panel_bottom())
        self._card("Dry run", "ok", [
            self._line("All operations simulated cleanly.", c.WHITE, bold=True),
            self._kv("Files", c.paint("unchanged", c.SLATE)),
        ])

    def parse_check_success(self, count: int) -> None:
        c = self.palette
        noun = "operation" if count == 1 else "operations"
        self._card("Syntax Check Passed", "ok", [
            self._line(f"Parsed {count} {noun} cleanly without errors.", c.WHITE, bold=True),
            self._kv("Mode", c.paint("parser-only (debug)", c.CYAN)),
            self._kv("Filesystem", c.paint("not touched / not queried", c.SLATE)),
        ])

    # ------------------------------------------------------------------ #
    # Clipboard / commit flow
    # ------------------------------------------------------------------ #

    # ------------------------------------------------------------------ #
    # Warnings, errors & recovery
    # ------------------------------------------------------------------ #

    _ERROR_HINTS = (
        ("FUZZY_SYNTAX_ERROR", "Fuzzy replacement produced invalid syntax or unbalanced brackets. Use an exact SEARCH anchor to avoid boundary drift."),
        ("SEARCH_TOO_BIG", "SEARCH block is too large (limit is 60 lines / 4000 chars). Use a smaller unique anchor."),
        ("SEARCH_NOT_FOUND", "SEARCH block didn't match. Compare against the diff above and add unique lines."),
        ("SEARCH_AMBIGUOUS", "SEARCH target matches multiple locations. Include more surrounding lines for uniqueness."),
        ("STALE_RANGE", "EDIT_RANGE no longer matches current file lines. FETCH the latest range and rebuild the edit."),
        ("STALE_FILE", "File content changed since validation or preview. FETCH current content and rebuild the plan."),
        ("RECOVERY_SAVE_FAILED", "Recovery information could not be saved. Inspect current files and retained backups before retrying."),
        ("CONFLICTING_OPERATIONS", "The plan performs contradictory operations on the same file. Separate or order your edits."),
        ("FORBIDDEN_COMMAND", "Dangerous or destructive pattern in RUN command. Remove forbidden flags/patterns."),
        ("FILE_PROTECTED", "Target is a sensitive file/key. Modify configuration files manually."),
        ("MULTIPLE_PLANS", "Multiple plan blocks found. Provide a single plan block per response."),
        ("UNKNOWN_COMMAND", "Unsupported command. Check the hint or run 'code-exec -h' for supported instructions."),
        ("PATCH_FAILED", "Unified diff hunk could not be matched. Verify context lines or use EDIT."),
    )

ui = TerminalUI()
