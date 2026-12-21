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
    sanitize,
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


# Plain stand-ins for the spinner frames on terminals without Unicode.
_SPINNER_ASCII = str.maketrans("⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏█░…", "|/-\\|/-\\|/#-~")


class _Status:
    """A stoppable spinner: the matcher may need to clear it to ask a question."""

    def __init__(self, ui_inst, label: str):
        self.ui = ui_inst
        self.label = label
        self._context = None

    def start(self):
        self._context = self.ui._animated(self.label, 0.18)
        self._context.__enter__()
        return self

    def stop(self) -> None:
        context, self._context = self._context, None
        if context is not None:
            context.__exit__(None, None, None)

    def __enter__(self):
        self.ui._active_search = self
        return self.start()

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.stop()
        if getattr(self.ui, "_active_search", None) is self:
            self.ui._active_search = None


class TerminalUI(PromptMixin, MessageMixin, PanelMixin):
    """Claude Code inspired TUI with responsive boxed cards and status panels."""

    VERSION = "v1.3"
    mode = "ask"      # permission mode shown in the header and plan
    _steps: list = []  # operations of the plan on screen, for the progress view
    MODE_HELP = {
        "auto": "safe changes apply without asking",
        "ask": "asks before applying",
        "plan": "preview only, nothing changes",
    }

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
        cmd, args = op.command, [sanitize(a).replace("\n", " ⏎ ") for a in op.args]
        add = rem = 0
        target = args[0] if args else ""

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
            target = " ".join(args)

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
        assessment=None,
    ) -> None:
        """
        Review panel: file operations grouped by file, then commands.

        `assessment` is the permission policy's result. It is only displayed;
        without it no verdict is shown.
        """
        c = self.palette
        total = len(operations)
        nw = len(str(total))
        self._steps = [op for op in operations if op.command != "COMMIT"]
        asks = dict(assessment.asks) if assessment is not None else {}

        groups: dict[str, list] = {}
        commands: list = []
        total_add = total_rem = 0
        for idx, op in enumerate(operations, 1):
            target, stat, add, rem = self._op_parts(op)
            total_add += add
            total_rem += rem
            if op.command in {"RUN", "COMMIT"} or not op.args:
                commands.append((idx, op, target, stat))
                continue
            moved = op.command in {"MOVE", "COPY", "RENAME"}
            path = sanitize(op.args[1] if moved else op.args[0])
            groups.setdefault(path, []).append((idx, op, target, stat, add, rem))

        def stats(add: int, rem: int) -> str:
            parts = [c.paint(f"+{add}", c.GREEN)] if add else []
            if rem:
                parts.append(c.paint(f"−{rem}", c.RED))
            return " ".join(parts)

        def row(idx: int, op, text: str, stat: str, indent: str = "") -> str:
            number = c.paint(f"{idx:>{nw}}", c.SLATE)
            head = f" {indent}{number} {self._badge(op.command)} "
            tail = f"  {stat}" if stat else ""
            room = max(10, self._inner() - _vlen(head) - _vlen(tail))
            return f"{head}{_fit(text, room)}{tail}"

        def verdict(op) -> list[str]:
            why = asks.get(f"{op.command} {op.args[0]}") if op.args else None
            pad = " " * (nw + 3)
            if why:
                return [f"{pad}{c.paint('▲ needs approval', c.AMBER, bold=True)} {c.paint('· ' + why, c.SLATE)}"]
            if assessment is not None and op.command == "RUN":
                return [f"{pad}{c.paint('✓ no approval needed', c.GREEN)}"]
            return []

        noun = "operation" if total == 1 else "operations"
        summary = [c.paint(f"{total} {noun}", c.WHITE, bold=True)]
        if groups:
            summary.append(c.paint(f"{len(groups)} file{'s' if len(groups) != 1 else ''}", c.WHITE))
        if total_add or total_rem:
            summary.append(stats(total_add, total_rem))
        lines = [self._line(c.paint(" · ", c.SLATE).join(summary))]

        if groups:
            lines.append(self._divider("Files"))
        for path, entries in groups.items():
            if len(entries) == 1:
                idx, op, target, stat = entries[0][:4]
                lines.append(row(idx, op, target, stat))
                lines += verdict(op)
                continue
            count = c.paint(f"{len(entries)} changes", c.SLATE)
            totals = stats(sum(e[4] for e in entries), sum(e[5] for e in entries))
            lines.append(self._line(f"{c.paint(path, c.WHITE, bold=True)}  {count}  {totals}".rstrip()))
            for idx, op, target, stat, _, _ in entries:
                detail = target[len(path):].strip() if target.startswith(path) else target
                lines.append(row(idx, op, c.paint(detail, c.SLATE), stat, indent="  "))
                lines += verdict(op)

        if commands:
            lines.append(self._divider("Commands"))
            for idx, op, target, stat in commands:
                lines.append(row(idx, op, target, stat))
                lines += verdict(op)

        if deferred_count:
            lines.append(self._divider("Deferred"))
            lines.append(self._line(f"▲ {deferred_count} op(s) after {deferred_reason} verified at runtime", c.AMBER))

        self.render_panel(title=self._title(f"Plan · {total} {noun} · {self.mode} mode", "brand"), lines=lines)
        print()

    # ------------------------------------------------------------------ #
    # Guide / banner / header / menu
    # ------------------------------------------------------------------ #

    def show_guide(self) -> None:
        c = self.palette
        lines: list[str] = []

        def row(label: str, args: str, color: str, note: str = "", bold: bool = False) -> None:
            # Pad the plain label first, then colour it, so columns align with or without ANSI.
            gap = " " * max(1, min(24, self._inner() // 3) - len(label))
            text = f"{c.paint(label, color, bold=bold)}{gap}{c.paint(args, c.SLATE)}"
            lines.append(self._line(f"{text} {note}" if note else text))

        lines.append(self._divider("How it works"))
        lines.append(self._line(f"{c.paint('1.', c.CORAL, bold=True)} {c.paint('code-exec bundle', c.CYAN)}  copy your project, paste it into your AI chat"))
        lines.append(self._line(f"{c.paint('2.', c.CORAL, bold=True)} {c.paint('code-exec -p', c.CYAN)}      copy the instructions (or install SKILL.md once)"))
        lines.append(self._line(f"{c.paint('3.', c.CORAL, bold=True)} {c.paint('code-exec apply', c.GREEN)}   after copying the AI's reply"))

        lines.append(self._divider("Commands"))
        row("code-exec", "Open the menu (arrows, Enter or a shortcut)", c.WHITE)
        row("code-exec apply", "Apply the plan from your clipboard", c.WHITE)
        row("code-exec bundle", "Copy a compact project summary", c.WHITE)
        row("code-exec watch", "Apply plans as you copy them", c.WHITE)
        row("code-exec undo", "Revert the last applied plan", c.WHITE)
        row("code-exec mode", "Show or set the mode: auto (default), ask, plan", c.WHITE)
        row("code-exec update", "Install the latest version", c.WHITE)

        lines.append(self._divider("Options"))
        row("-p, --prompt", "Copy the AI instructions (--short: compact)", c.CYAN)
        row("-c, --commit-prompt", "Copy a diff prompt for a commit message", c.CYAN)
        row("--diff", "Show changes before applying", c.CYAN)
        row("--dry-run", "Preview without changing files", c.CYAN)
        row("--yes", "Apply without asking", c.CYAN)
        row("--mode", "auto, ask or plan, for this run only", c.CYAN)
        row("--with-tests", "bundle: outline test files too", c.CYAN)
        row("--full", "bundle: include full file contents", c.CYAN)
        lines.append("")
        self._card("code-exec · Help", "brand", lines)

    def banner(self) -> None:
        c = self.palette
        print()
        print(self.glyphs(f"  {c.paint('◆', c.CORAL)} {c.paint('code-exec', c.WHITE, bold=True)} {c.paint(self.VERSION, c.SLATE)}"))
        print()

    def mode_badge(self) -> str:
        c = self.palette
        color = {"auto": c.GREEN, "ask": c.AMBER, "plan": c.CYAN}[self.mode]
        return f"{c.paint(f'● {self.mode} mode', color, bold=True)}  {c.paint('· ' + self.MODE_HELP[self.mode], c.SLATE)}"

    def auto_summary(self, file_count: int, commands: list[str]) -> None:
        c = self.palette
        print(c.paint(f"  Applied without asking: {file_count} file(s), {len(commands)} sandboxed command(s).", c.SLATE))
        for command in commands:
            print(c.paint(f"    ❯ {command}", c.SLATE))
        print(c.paint("  'code-exec undo' restores files; it cannot reverse what commands did.\n", c.SLATE))

    def default_mode_notice(self) -> None:
        self._card("auto mode is now the default", "info", [
            self._line("Safe file changes and sandboxed tests run without asking."),
            self._line("Network, destructive and unknown commands still ask."),
            self._kv("Go back", self.palette.paint("code-exec mode ask", self.palette.CYAN)),
        ])

    def _git_state(self, root: Path) -> tuple[str, int] | None:
        """(branch, number of changed paths), or None outside a repository."""
        if not (root / ".git").exists():
            return None
        try:
            run = lambda *args: subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, timeout=2).stdout.strip()
            branch = run("branch", "--show-current")
            if not branch:
                return None
            status = run("status", "--porcelain")
        except (OSError, subprocess.SubprocessError):
            return None
        return branch, len(status.splitlines()) if status else 0

    def header(self, root: Path) -> None:
        c = self.palette
        self.banner()
        path = str(root)
        home = str(Path.home())
        if path == home or path.startswith(home + os.sep):
            path = "~" + path[len(home):]
        room = max(8, self._inner() - 15)
        if _vlen(path) > room:  # keep the end: it names the project
            while _vlen(path) > room - 1:
                path = path[1:]
            path = "…" + path

        lines = [self._kv("Project", c.paint(path, c.WHITE, bold=True))]
        git = self._git_state(root)
        if git:
            branch, dirty = git
            state = c.paint(f"{dirty} modified", c.AMBER) if dirty else c.paint("clean", c.GREEN)
            lines.append(self._kv("Branch", f"{c.paint(branch, c.CYAN, bold=True)}  {state}"))
        lines.append(self._kv("Mode", self.mode_badge()))
        self.render_panel(title=self._title("Project", "brand"), lines=lines)
        print()

    def project_root(self, root: Path) -> None:
        self.header(root)

    # ------------------------------------------------------------------ #
    # Apply flow
    # ------------------------------------------------------------------ #

    SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
    _total = 0
    _completed: set = set()
    _started = 0.0

    def start_apply(self, total: int) -> None:
        self._total = total
        self._completed = set()
        self._started = time.monotonic()
        noun = "step" if total == 1 else "steps"
        print(self.panel_top(self._title(f"Executing · {total} {noun}", "run")))

    def _counter(self, idx: int, total: int) -> str:
        return self.palette.paint(f"{idx:>{len(str(total))}}/{total}", self.palette.SLATE)

    def step_done(self, idx: int, total: int, message: str) -> None:
        c = self.palette
        self._completed.add(idx)
        icon = c.paint("✓", c.GREEN)
        print(self.panel_row(f"  {icon} {self._counter(idx, total)}  {message}"), flush=True)

    def command(self, cmd: str) -> None:
        c = self.palette
        prompt = c.paint("❯", c.CYAN, bold=True)
        print(self.panel_row(f"  {prompt} {c.paint(sanitize(cmd), c.WHITE)}"), flush=True)

    def elapsed(self) -> str:
        return f"{time.monotonic() - self._started:.1f}s" if self._started else ""

    def pending_lines(self) -> list[str]:
        """Plan steps that never reported completion, for a stopped run."""
        c = self.palette
        lines = []
        for idx, op in enumerate(self._steps, 1):
            if idx in self._completed or op.command == "FETCH":
                continue
            target = self._op_parts(op)[0]
            lines.append(f"  {c.paint('○', c.SLATE)} {self._badge(op.command)} {target}")
        return lines

    def spinner_line(self, label: str, frame: int, seconds: int) -> str:
        """One line that never wraps, so it can be redrawn with a carriage return."""
        c = self.palette
        parts = [c.paint(self.SPINNER[frame % len(self.SPINNER)], c.CYAN)]
        if self._total:
            current = min(len(self._completed) + 1, self._total)
            parts.append(f"{self.progress_bar(len(self._completed), self._total)} {self._counter(current, self._total)}")
        parts.append(c.paint(sanitize(label).replace("\n", " "), c.WHITE))
        clock = c.paint(f"{seconds}s", c.SLATE)
        head = _fit("  " + "  ".join(parts), max(10, self._width() - _vlen(clock) - 2))
        line = f"{head}  {clock}"
        return line if self.unicode else line.translate(_SPINNER_ASCII)

    @contextmanager
    def _animated(self, label: str, delay: float):
        """Redraw a spinner while the body runs; interactive terminals only."""
        if not (hasattr(sys.stdout, "isatty") and sys.stdout.isatty()):
            yield
            return

        done = threading.Event()

        def animate() -> None:
            start = time.monotonic()
            if done.wait(delay):  # Fast work finishes without any flicker.
                return
            frame = 0
            while not done.is_set():
                sys.stdout.write(f"\r{self.spinner_line(label, frame, int(time.monotonic() - start))}\033[K")
                sys.stdout.flush()
                frame += 1
                done.wait(0.1)
            sys.stdout.write("\r\033[K")
            sys.stdout.flush()

        thread = threading.Thread(target=animate, daemon=True)
        thread.start()
        try:
            yield
        finally:
            done.set()
            thread.join(timeout=1)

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
                if child.action in {"create", "mkdir"}:
                    tags.append(c.paint("new", c.GREEN))
                elif child.action == "edit":
                    tags.append(c.paint("edit", c.AMBER))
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
            if root.action in {"create", "mkdir"}:
                tags.append(c.paint("new", c.GREEN))
            elif root.action == "edit":
                tags.append(c.paint("edit", c.AMBER))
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

    def running(self, label: str = "Running", delay: float = 0.3):
        """Spinner with progress and elapsed seconds while a slow command runs."""
        return self._animated(label, delay)

    def searching(self, target: str):
        """Context manager displaying a live indicator during expensive scans."""
        return _Status(self, f"Searching in {target}")

    def diff_lines(self, diff_text: str) -> list[str]:
        c = self.palette
        out: list[str] = []
        old = new = None
        numbered = not self._compact(self.WIDE_COLS)
        for raw in diff_text.split("\n"):
            line = sanitize(raw.rstrip("\r\n")).rstrip()
            hunk = re.match(r"@@ -(\d+)(?:,\d+)? \+(\d+)", line)
            if line.startswith("--- "):
                old = new = None
                previous = line[4:]
                continue
            if line.startswith("+++ "):
                name = line[4:] if line[4:] != "/dev/null" else previous
                name = name[2:] if name.startswith(("a/", "b/")) else name
                out.append(self._divider(name))
                continue
            if hunk:
                old, new = int(hunk.group(1)), int(hunk.group(2))
                out.append(self._diff_line(line))
                continue
            if not line:
                continue
            if old is None or not numbered:
                out.append(self._diff_line(line))
                continue
            mark = line[0]
            left = "" if mark == "+" else str(old)
            right = "" if mark == "-" else str(new)
            old += mark != "+"
            new += mark != "-"
            out.append(f"{c.paint(f'{left:>4} {right:>4} │ ', c.SLATE)}{self._diff_line(line)}")
        return out

    def show_diff(self, diff_text: str) -> None:
        c = self.palette
        if not diff_text.strip():
            print(c.paint("\n  No diff detected for planned operations.\n", c.SLATE))
            return
        self._card("Proposed diff", "info", self.diff_lines(diff_text), wide=True)

    def cancelled(self) -> None:
        print()
        self.note("Cancelled. No files were modified.", "warn")
        print()

    def done(self) -> None:
        c = self.palette
        print(self.panel_bottom())  # close the "Executing" panel
        steps = f"{len(self._completed)}/{self._total} steps" if self._total else ""
        lines = [self._line("All operations applied cleanly.", c.WHITE, bold=True)]
        if steps:
            lines.append(self._kv("Completed", c.paint(f"{steps} in {self.elapsed()}", c.SLATE)))
        lines.append(self._kv("Review", c.paint("git diff", c.CYAN)))
        lines.append(self._kv("Revert", c.paint("code-exec undo", c.CYAN)))
        self._card("Success", "ok", lines)
        self._reset_progress()

    def dry_run(self) -> None:
        c = self.palette
        print(self.panel_bottom())
        self._card("Dry run", "ok", [
            self._line("All operations simulated cleanly.", c.WHITE, bold=True),
            self._kv("Files", c.paint("unchanged", c.SLATE)),
        ])
        self._reset_progress()

    def _reset_progress(self) -> None:
        self._total, self._completed, self._started, self._steps = 0, set(), 0.0, []

    def undo_success(self, message: str) -> None:
        self._card("Undo", "ok", [self._line(sanitize(line)) for line in message.split("\n")])

    def show_themes(self) -> None:
        c = self.palette
        lines = []
        for name in c.themes:
            current = name == c.current_theme
            marker = c.paint("●", c.CORAL) if current else c.paint("○", c.SLATE)
            lines.append(f"  {marker} {c.paint(name, c.WHITE, bold=current)}")
        lines += ["", self._kv("Switch", c.paint("code-exec theme <name>", c.CYAN))]
        self._card(f"Theme · {c.current_theme}", "brand", lines)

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
