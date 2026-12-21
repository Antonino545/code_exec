"""
code_exec_ui_messages.py - Status cards: results, watch events and errors.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path
from code_exec_ui_base import sanitize
from code_exec_ui_notify import play_system_sound, send_notification


class MessageMixin:
    """Status cards: results, watch events and errors."""

    def fuzzy_audit_summary(self, audit_entries: list[tuple[str, tuple[int, int] | None, float]]) -> None:
        """
        Renders a summary card showing all fuzzy matches accepted during execution.
        """
        if not audit_entries:
            return
        c = self.palette
        lines = [
            self._line("The following edits were applied using fuzzy matching:", c.WHITE),
            self._line(""),
        ]
        for target, line_range, sim in audit_entries:
            pct = int(sim * 100)
            rng_str = f"lines {line_range[0] + 1}-{line_range[1] + 1}" if line_range else "span"
            lines.append(self._line(f"  • {c.paint(target, c.WHITE, bold=True)}: {rng_str} ({c.paint(f'{pct}% similarity', c.AMBER)})"))
        lines.append(self._line(""))
        lines.append(self._tip("Verify these modified regions with 'git diff' to ensure intent was preserved."))
        self._card("Fuzzy match audit", "warn", lines)

    def instructions_copied(self, path: Path) -> None:
        c = self.palette
        self._card("Prompt copied", "ok", [
            self._line("Instructions copied to your clipboard.", c.WHITE, bold=True),
            self._kv("Source", c.paint(path.name, c.WHITE)),
            self._tip("Paste (⌘V / Ctrl+V) into your AI chat to generate plan blocks."),
        ])

    def repeated_error_file_attached(
        self, filename: str, attempt: int, line_count: int, size_kb: float
    ) -> None:
        """Warn that the same file has failed N times and its full content was injected into the clipboard."""
        c = self.palette
        ordinal = {2: "2nd", 3: "3rd"}.get(attempt, f"{attempt}th")
        lines = [
            self._line(
                f"The SEARCH block in {c.paint(filename, c.WHITE, bold=True)} has failed "
                f"{c.paint(str(attempt) + ' times', c.RED, bold=True)} in a row.",
                c.AMBER,
            ),
            self._line(
                f"Full file content ({line_count} lines, {size_kb} KB) appended to clipboard prompt.",
                c.WHITE,
            ),
            self._line(""),
            self._kv("Action", c.paint("Read the attached file before writing any SEARCH block", c.CYAN)),
            self._tip(
                f"If your AI keeps failing, open {c.paint(filename, c.WHITE)} manually and paste the "
                "relevant lines directly into the chat."
            ),
        ]
        self._card(
            f"Repeated failure ({ordinal} attempt): file attached",
            "warn",
            lines,
            file=sys.stderr,
        )

    def commit_prompt_copied(self, prompt_len: int, tokens: int = 0, file_path: Path | None = None) -> None:
        c = self.palette
        tip_text = "Diff is large! File copied to clipboard: paste (Cmd+V/Ctrl+V) directly into chat to attach." if file_path else "Paste (Cmd+V / Ctrl+V) into your AI chat to generate a COMMIT plan."
        token_str = f"~{tokens:,} tokens ({prompt_len:,} chars)" if tokens else f"{prompt_len:,} characters"
        lines = [
            self._line("Git diff prompt copied to your clipboard.", c.WHITE, bold=True),
            self._kv("Est. Tokens", c.paint(token_str, c.AMBER, bold=True)),
            self._tip(tip_text),
        ]
        if file_path:
            lines.append(self._kv("File", c.paint(str(file_path), c.CYAN, bold=True)))
        self._card("Commit prompt copied", "ok", lines)

    def prompt_commit(self, default_msg: str) -> bool:
        c = self.palette
        self._card("Git commit", "info", [
            self._kv("Message", c.paint(default_msg, c.WHITE, bold=True)),
        ])
        answer = self.prompt_choice("Commit these changes to git? [y/N]", default="n").lower()
        return answer in {"y", "yes"}

    def commit_success(self, commit_output: str, commit_msg: str) -> None:
        c = self.palette
        lines = [self._kv("Message", c.paint(commit_msg, c.WHITE, bold=True))]
        first_line = next((ln.strip() for ln in commit_output.split("\n") if ln.strip()), "")
        if first_line:
            lines.append(self._kv("Result", c.paint(first_line, c.SLATE)))
        self._card("Committed", "ok", lines)

    def commit_failed(self, error: str) -> None:
        c = self.palette
        self._card("Commit skipped", "warn", [self._line(error, c.AMBER)])

    def plan_export_success(
        self,
        location: str,
        included: int,
        ignored: int,
        ignore_file: str,
        tokens: int = 0,
        size_kb: float = 0.0,
        compact: bool = False,
        copied_to_clipboard: bool = False,
        file_path: Path | None = None,
    ) -> None:
        c = self.palette
        token_str = f"~{tokens:,} tokens ({size_kb} KB)"
        mode_str = "compact skeleton (token saver)" if compact else "full context"
        lines = [
            f"  {c.paint('Location:', c.SLATE):<18} {c.paint(location, c.CYAN, bold=True)}",
            f"  {c.paint('Mode:', c.SLATE):<18} {c.paint(mode_str, c.CYAN)}",
            f"  {c.paint('Files included:', c.SLATE):<18} {c.paint(str(included), c.GREEN, bold=True)}",
            f"  {c.paint('Est. Tokens:', c.SLATE):<18} {c.paint(token_str, c.AMBER, bold=True)}",
            f"  {c.paint('Files ignored:', c.SLATE):<18} {c.paint(str(ignored), c.SLATE)}",
            f"  {c.paint('Ignore file:', c.SLATE):<18} {c.paint(ignore_file, c.WHITE)}",
        ]
        if copied_to_clipboard and file_path:
            lines.append("")
            lines.append(self._tip("Bundle file attached to clipboard! Paste (Cmd+V/Ctrl+V) directly into AI chat (Gemini/Claude)."))
            lines.append(self._kv("File", c.paint(str(file_path), c.CYAN, bold=True)))
        elif copied_to_clipboard:
            lines.append("")
            lines.append(self._tip("Bundle content copied to clipboard! Paste (Cmd+V/Ctrl+V) directly into AI chat."))
        elif file_path:
            lines.append(self._tip("Context is large! File created: paste (Cmd+V/Ctrl+V) or upload to chat."))
            lines.append(self._kv("File", c.paint(str(file_path), c.CYAN, bold=True)))
        self._card("Clean Context Exported", "ok", lines)

    def fetch_success(self, file_count: int, total_lines: int, tokens: int = 0) -> None:
        c = self.palette
        token_str = f"~{tokens:,} tokens"
        noun = "file" if file_count == 1 else "files"
        is_large = tokens > 18000
        tip_text = "File copied to clipboard! Paste (Cmd+V/Ctrl+V) directly into chat to attach." if is_large else "Requested file content copied to clipboard. Paste into your AI chat."
        lines = [
            self._line(f"Loaded {file_count} requested {noun} ({total_lines} lines).", c.WHITE, bold=True),
            self._kv("Est. Tokens", c.paint(token_str, c.AMBER, bold=True)),
            self._tip(tip_text),
        ]
        if is_large:
            lines.append(self._kv("File", c.paint("context/FETCHED_CONTEXT.md", c.CYAN, bold=True)))
        self._card("Context Fetched", "ok", lines)

    def watch_started(self, root: Path) -> None:
        c = self.palette
        lines = [
            self._line("Monitoring system clipboard for ```code_exec``` plans...", c.WHITE, bold=True),
            self._kv("Directory", c.paint(str(root), c.CYAN)),
            self._kv("Trigger", c.paint("Copy an AI reply to preview & apply immediately", c.AMBER)),
            self._tip("Press Ctrl+C or enter 'q' at any prompt to exit watch mode."),
        ]
        self._card("Clipboard Watch Active", "info", lines)
        if self.mode == "auto":
            self.warn("Auto-apply is ON: safe changes from any plan you copy are applied without asking.")

    def watch_plan_detected(self, op_count: int, file_count: int) -> None:
        c = self.palette
        op_noun = "operation" if op_count == 1 else "operations"
        file_noun = "file" if file_count == 1 else "files"
        lines = [
            self._line("New execution plan detected on clipboard!", c.GREEN, bold=True),
            self._kv("Plan details", c.paint(f"{op_count} {op_noun} across {file_count} {file_noun}", c.CYAN, bold=True)),
        ]
        self._card("AI Plan Detected", "brand", lines)
        play_system_sound("Pop")

    def notify(
        self,
        title: str,
        message: str,
        subtitle: str = "",
        sound: str | None = None,
        is_error: bool = False,
    ) -> bool:
        return send_notification(title, message, subtitle=subtitle, sound=sound, is_error=is_error)

    def watch_plan_ok(self, op_count: int, file_count: int, auto: bool = False) -> None:
        c = self.palette
        op_noun = "operation" if op_count == 1 else "operations"
        file_noun = "file" if file_count == 1 else "files"
        auto_str = " (auto-applied)" if auto else ""
        lines = [
            self._line(f"Plan applied successfully{auto_str}!", c.GREEN, bold=True),
            self._kv("Result", c.paint(f"{op_count} {op_noun} across {file_count} {file_noun}", c.CYAN, bold=True)),
            self._tip("Resuming watch... Copy another AI reply to apply."),
        ]
        self._card("Plan Applied · Okay", "ok", lines)
        send_notification(
            title="code-exec ✓ Plan Applied",
            subtitle="Okay — Success",
            message=f"Applied {op_count} {op_noun} across {file_count} {file_noun}.",
            sound="Hero",
            is_error=False,
        )

    def watch_plan_error(self, message: str) -> None:
        c = self.palette
        lines = [
            self._line("Plan execution failed!", c.RED, bold=True),
            self._kv("Error", c.paint(message, c.AMBER)),
            self._tip("The clipboard diagnostic says what was recovered."),
        ]
        self._card("Plan Failed · Not Okay", "err", lines)
        send_notification(
            title="code-exec ✗ Application Failed",
            subtitle="Not Okay — Error",
            message=message,
            sound="Sosumi",
            is_error=True,
        )

    def watch_validation_error(self, message: str) -> None:
        c = self.palette
        lines = [
            self._line("Preflight validation failed!", c.RED, bold=True),
            self._kv("Reason", c.paint(message, c.AMBER)),
            self._tip("Regenerate plan from AI or check file paths."),
        ]
        self._card("Validation Failed · Not Okay", "err", lines)
        send_notification(
            title="code-exec ✗ Validation Error",
            subtitle="Not Okay — Rejected",
            message=f"Preflight validation failed: {message[:120]}",
            sound="Sosumi",
            is_error=True,
        )

    def watch_parse_error(self, message: str) -> None:
        c = self.palette
        lines = [
            self._line("Detected plan in clipboard could not be parsed!", c.RED, bold=True),
            self._kv("Syntax error", c.paint(message, c.AMBER)),
        ]
        self._card("Parse Error · Not Okay", "err", lines)
        send_notification(
            title="code-exec ✗ Parse Error",
            subtitle="Not Okay — Syntax Error",
            message=f"Could not parse plan: {message[:120]}",
            sound="Sosumi",
            is_error=True,
        )

    def completions_installed(self, shell: str, path: str) -> None:
        c = self.palette
        lines = [
            self._line(f"Autocompletions successfully configured for {shell}.", c.GREEN, bold=True),
            self._kv("Location", c.paint(path, c.CYAN)),
            self._tip(f"Restart your shell or run: source ~/.{shell}rc"),
        ]
        self._card("Shell Completions Installed", "ok", lines)

    def warn(self, message: str) -> None:
        c = self.palette
        self.note(c.paint(message, c.AMBER, bold=True), "warn")

    MAX_ERROR_ROWS = 60

    def _error_lines(self, message: str, rule_w: int) -> list[str]:
        """Colourise a diagnostic: ERR| tokens, similarity matches and embedded diffs."""
        import textwrap
        c = self.palette
        out: list[str] = []
        in_diff = False
        usable_w = max(16, rule_w - 6)
        for line in message.split("\n"):
            line = sanitize(line)
            stripped = line.strip()
            if not stripped:
                out.append("")
                continue
            if set(stripped) == {"-"}:
                in_diff = True
                out.append(c.paint("─" * min(rule_w, 60), c.SLATE))
                continue
            if in_diff:
                out.append(self._line(self._diff_line(stripped)))
                continue
            if "ERR|" in stripped:
                prefix, token = stripped.split("ERR|", 1)
                if "|" in token:
                    err_code, err_detail = token.split("|", 1)
                else:
                    err_code, err_detail = token, ""

                # If there is an operation / validation prefix, display it clearly
                if prefix.strip():
                    clean_prefix = prefix.strip().rstrip(":")
                    for p_line in textwrap.wrap(clean_prefix, width=usable_w):
                        out.append(self._line(p_line, c.RED, bold=True))

                err_badge = c.paint(f"ERR|{err_code}", c.AMBER, bold=True)
                if err_detail:
                    detail_w = max(12, usable_w - 6)
                    wrapped = textwrap.wrap(err_detail, width=detail_w)
                    if wrapped:
                        out.append(self._line(f"{err_badge}  {c.paint(wrapped[0], c.WHITE)}"))
                        for extra_ln in wrapped[1:]:
                            out.append(self._line(f"      {c.paint(extra_ln, c.SLATE)}"))
                    else:
                        out.append(self._line(err_badge))
                else:
                    out.append(self._line(err_badge))
            elif stripped.startswith("Closest candidate"):
                badge = c.paint(" SIMILARITY ", c.CYAN, bold=True)
                out.append(self._line(f"{badge} {c.paint(stripped, c.WHITE)}"))
            else:
                if len(line) > usable_w:
                    for w_ln in textwrap.wrap(line, width=usable_w):
                        out.append(self._line(w_ln, c.RED))
                else:
                    out.append(self._line(line, c.RED))
        return out

    def _error_hint(self, message: str) -> str:
        for code, text in self._ERROR_HINTS:
            if f"ERR|{code}" in message:
                return text
        return ""

    def error(self, message: str) -> None:
        c = self.palette
        rule_w = self._inner(self.WIDE_COLS)
        lines = self._error_lines(message, rule_w=rule_w)
        # Long coded diagnostics are also on the clipboard, so shorten them on screen.
        if "ERR|" in message and len(lines) > self.MAX_ERROR_ROWS:
            hidden = len(lines) - self.MAX_ERROR_ROWS
            lines = lines[:self.MAX_ERROR_ROWS] + [self._line(f"… {hidden} more lines in the clipboard diagnostic", c.SLATE)]
        lines += ["", self._divider()]
        hint = self._error_hint(message)
        if hint:
            lines.append(self._tip(hint))
        lines.append(self._line(f"{c.paint('●', c.SLATE)} {c.paint('Diagnostics prompt copied to clipboard for your AI chat.', c.SLATE)}"))
        self._card("Execution / validation error", "err", lines, wide=True, file=sys.stderr)

    @staticmethod
    def _short_failure(error: str) -> str:
        """The command's output was already printed above, so do not repeat it."""
        summary, marker, _ = sanitize(error).partition("\nOutput:")
        summary = re.sub(r" {2,}", " ", summary).strip()
        return summary + ("\nFull output is above and in the clipboard diagnostic." if marker else "")

    def _not_completed(self) -> list[str]:
        pending = self.pending_lines()
        return ["", self._divider("Not completed")] + pending if pending else []

    def command_failed(self, error: str, backup_dir: Path | None, *, changes_kept: bool = True, recovery_saved: bool | None = None) -> None:
        c = self.palette
        print(self.panel_bottom(), file=sys.stderr)  # close the "Executing" panel
        lines = [self._line(part, c.RED) for part in self._short_failure(error).split("\n")] + [
            self._line("Stopped. Earlier file changes kept." if changes_kept else "Stopped. No journaled file changes applied.", c.AMBER),
        ]
        if changes_kept and recovery_saved is not None:
            message = "Recovery manifest saved. Run code-exec undo to restore file changes." if recovery_saved else "Recovery manifest could not be saved. Inspect current files and backups."
            lines.append(self._line(message, c.AMBER))
        if backup_dir is not None:
            lines.append(self._kv("Backups", c.paint(str(backup_dir), c.SLATE)))
        lines += self._not_completed()
        self._card("Command failed", "err", lines, file=sys.stderr)

    def apply_interrupted(self, exc: Exception) -> None:
        c = self.palette
        print(self.panel_bottom(), file=sys.stderr)  # close the "Executing" panel
        msg = "Execution interrupted by user." if isinstance(exc, KeyboardInterrupt) else str(exc)
        self._card("Interrupted", "err", [self._line(msg, c.RED)] + self._not_completed(), file=sys.stderr)

    def rollback_report(
        self,
        errors: list[str],
        count: int,
        backup_dir: Path | None,
        ran_commands: list[str],
    ) -> None:
        c = self.palette
        if errors:
            lines = [self._line(err, c.RED) for err in errors]
            title, kind = "Incomplete rollback", "err"
        else:
            lines = [self._line(f"Rolled back {count} change(s); directory restored.", c.WHITE)]
            title, kind = "Rollback complete", "ok"
        if ran_commands:
            lines += ["", self._divider("Commands run before rollback")]
            lines += [self._line(f"❯ {cmd}", c.SLATE) for cmd in ran_commands]
        self._card(title, kind, lines, file=sys.stderr)
