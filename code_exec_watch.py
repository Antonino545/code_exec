"""
code_exec_watch.py - Real-time clipboard watcher for code_exec plans.
Monitors system clipboard for ```code_exec``` blocks and prompts for instant preview and execution.
"""

from __future__ import annotations

import hashlib
import sys
import time
from pathlib import Path
from typing import Any

import re
from code_exec_parser import (
    extract_plan,
    get_clipboard,
    get_clipboard_change_count,
    has_plan,
    parse_operations,
)
from code_exec_types import OpError
from code_exec_policy import assess
from code_exec_sandbox import sandbox_available
from code_exec_settings import allowed_commands, remember_commands


def _clip_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()


_PLAN_SIGNAL_REGEX = re.compile(
    r"(?i)(```[ \t]*(code[_-]?exec|plan)|code_exec_plan|<<<"
    r"|\b(edit|create|delete|patch|append|replace|update|insert|move|copy|rename|run|fetch|touch|mkdir|chmod|unlink)\b"
    r"|---\s+a/|\+\+\+\s+b/)"
)


_PLAN_ATTEMPT_REGEX = re.compile(r"(?im)^\s*(?:(?:`{3,}|~{3,})\s*code[_-]?exec|CODE_EXEC_PLAN)")


def _is_fetch_output(text: str) -> bool:
    """True for the context payload copied to clipboard by handle_fetch_operations."""
    stripped = text.lstrip()
    return stripped.startswith("## Requested File Context") and (
        "> The following file contents were requested via `FETCH` for accurate edits." in stripped[:240]
    )


def _copy_diagnostic(message: str) -> tuple[str, Any]:
    """
    Puts the retry prompt for the AI on the clipboard; nothing was applied.
    Returns the clipboard's new hash and change count so watch ignores its own copy.
    """
    from code_exec_execution import copy_error_to_clipboard
    copy_error_to_clipboard(message, recovery_state="no_changes")
    try:
        current = get_clipboard()
    except Exception:
        current = ""
    return (_clip_hash(current) if current else ""), get_clipboard_change_count()


def watch_clipboard(
    args: Any,
    root: Path,
    ui: Any,
    preflight_fn: Any,
    apply_plan_fn: Any,
    generate_diff_fn: Any,
    poll_interval: float = 0.5,
    max_loops: int | None = None,  # For unit testing
) -> int:
    """
    Watches system clipboard for new code_exec plans.
    Polls every `poll_interval` seconds.
    """
    ui.watch_started(root)

    last_change_count = get_clipboard_change_count()
    try:
        initial_clip = get_clipboard()
        # If the clipboard already contains a plan when watch starts,
        # do NOT lock last_hash so it immediately prompts and applies.
        if initial_clip and not _is_fetch_output(initial_clip) and has_plan(initial_clip):
            last_hash = ""
        else:
            last_hash = _clip_hash(initial_clip) if initial_clip else ""
    except Exception:
        last_hash = ""

    loops = 0
    while True:
        if max_loops is not None and loops >= max_loops:
            break
        loops += 1

        try:
            time.sleep(poll_interval)
            current_clip = get_clipboard()
        except KeyboardInterrupt:
            ui.note("Exited watch mode (Ctrl+C).", "info")
            return 0
        except Exception:
            continue

        if not current_clip:
            continue

        curr_cc = get_clipboard_change_count()
        new_copy_event = (
            curr_cc is not None
            and last_change_count is not None
            and curr_cc != last_change_count
        )

        curr_h = _clip_hash(current_clip)
        if curr_h == last_hash and not new_copy_event:
            continue

        # Content changed or newly copied
        last_hash = curr_h
        if curr_cc is not None:
            last_change_count = curr_cc

        # Ignore context payloads copied by code-exec FETCH itself.
        if _is_fetch_output(current_clip):
            continue

        # Quick pre-filter: does it contain code_exec markers, diffs, or plan keywords?
        if not _PLAN_SIGNAL_REGEX.search(current_clip):
            continue

        try:
            plan_text = extract_plan(current_clip)
        except OpError as exc:
            # If the user copied something that explicitly looks like a code_exec plan block,
            # warn them rather than silently dropping it!
            if any(marker in current_clip.lower() for marker in ("code_exec", "code-exec", "codeexec", "code_exec_plan")):
                err_msg = str(exc)
                # Only overwrite the clipboard for a real plan attempt, not for prose that
                # mentions code-exec or for our own retry prompt.
                if _PLAN_ATTEMPT_REGEX.search(current_clip) and not current_clip.startswith("The previous `code_exec` "):
                    last_hash, last_change_count = _copy_diagnostic(f"Could not parse instructions: {err_msg}")
                ui.warn(f"Detected plan in clipboard could not be extracted: {err_msg}")
                if getattr(args, "notify", True) and hasattr(ui, "watch_parse_error"):
                    ui.watch_parse_error(err_msg)
            continue

        if not plan_text or not plan_text.strip():
            continue

        try:
            operations = parse_operations(plan_text)
        except Exception as exc:
            err_msg = str(exc)
            last_hash, last_change_count = _copy_diagnostic(f"Could not parse instructions: {err_msg}")
            ui.warn(f"Detected plan in clipboard could not be parsed: {err_msg}")
            if getattr(args, "notify", True) and hasattr(ui, "watch_parse_error"):
                ui.watch_parse_error(err_msg)
            continue

        if not operations:
            continue

        # Plan detected! Trigger audible notification and render detection card
        try:
            sys.stdout.write("\a")
            sys.stdout.flush()
        except Exception:
            pass

        unique_files = len(set(op.args[0] for op in operations if op.args and isinstance(op.args[0], str)))
        ui.watch_plan_detected(len(operations), unique_files)

        # Preflight validation
        try:
            reason, deferred, match_cache = preflight_fn(operations)
        except OpError as exc:
            err_msg = str(exc)
            last_hash, last_change_count = _copy_diagnostic(f"Validation failed: {err_msg}")
            ui.warn(f"Plan validation failed: {err_msg}\n  Fix the issue or regenerate plan from AI.")
            if getattr(args, "notify", True) and hasattr(ui, "watch_validation_error"):
                ui.watch_validation_error(err_msg)
            ui.note("Continuing to watch clipboard...", "info")
            continue

        needs = None
        if getattr(args, "mode_resolved", "ask") == "auto":
            sandbox_ok = sandbox_available(root)
            remembered = allowed_commands(root)
            needs = assess(operations, root, "auto", remembered, sandbox_ok)
        ui.show_plan(operations, reason, deferred, assessment=needs)
        try:
            try:
                diff_text = generate_diff_fn(operations, _match_cache=match_cache)
            except TypeError:
                diff_text = generate_diff_fn(operations)
        except OpError as exc:
            from code_exec_execution import copy_error_to_clipboard
            copy_error_to_clipboard(str(exc), recovery_state="no_changes")
            ui.warn(f"Preview failed: {exc}. No files were modified.")
            if getattr(args, "notify", True) and hasattr(ui, "watch_validation_error"):
                ui.watch_validation_error(str(exc))
            continue

        if getattr(args, "diff", False):
            ui.show_diff(diff_text)

        mode = getattr(args, "mode_resolved", "ask")
        if mode == "plan":
            ui.note("plan mode: preview only. Resuming watch...", "info")
            continue

        auto_args: dict = {}
        approved: frozenset = frozenset()
        unattended = getattr(args, "yes", False)
        if mode == "auto":
            if getattr(args, "verify", None) and not sandbox_ok:
                needs.asks.append(("--verify", "runs project code and no sandbox is available"))
            if needs.asks and not unattended:
                try:
                    answer = ui.approve(
                        needs.asks, needs.rememberable, diff_text=diff_text,
                        on_view_tree=lambda: ui.show_tree(operations),
                    )
                except (KeyboardInterrupt, EOFError):
                    ui.note("Exited watch mode.", "info")
                    return 0
                if answer == "no":
                    ui.note("Skipped plan. Resuming watch...", "info")
                    continue
                approved = frozenset(needs.commands)
                if answer == "always":
                    remember_commands(root, needs.rememberable)
            auto_args = {"mode": mode, "approved": approved, "remembered": remembered}

        # Apply straight away with --yes, or in auto mode once anything risky is approved
        if unattended or mode == "auto":
            try:
                ret = apply_plan_fn(
                    operations,
                    args.timeout,
                    no_commit=args.no_commit,
                    ask_commit=not unattended,
                    dry_run=args.dry_run,
                    match_cache=match_cache,
                    verify_cmd=getattr(args, "verify", None),
                    **auto_args,
                )
            except Exception as exc:
                ret = 1
                ui.warn(f"Error applying plan: {exc}")

            if ret in (0, None):
                if getattr(args, "notify", True) and hasattr(ui, "watch_plan_ok"):
                    ui.watch_plan_ok(len(operations), unique_files, auto=True)
                else:
                    ui.note("Plan applied automatically. Resuming watch...", "ok")
            else:
                if getattr(args, "notify", True) and hasattr(ui, "watch_plan_error"):
                    ui.watch_plan_error("Plan application or verification failed. Diagnostic copied to clipboard.")
            continue

        # Interactive confirmation loop
        while True:
            try:
                choice = ui.prompt_choice(
                    "Action for detected plan? [y] Apply  [n] Skip  [d] Diff  [t] Tree  [q] Quit watch",
                    default="y",
                ).lower().strip()
            except (KeyboardInterrupt, EOFError):
                ui.note("Exited watch mode.", "info")
                return 0

            if choice in {"y", "yes"}:
                try:
                    ret = apply_plan_fn(
                        operations,
                        args.timeout,
                        no_commit=args.no_commit,
                        dry_run=args.dry_run,
                        match_cache=match_cache,
                        verify_cmd=getattr(args, "verify", None),
                    )
                except Exception as exc:
                    ret = 1
                    ui.warn(f"Error applying plan: {exc}")

                if ret in (0, None):
                    if getattr(args, "notify", True) and hasattr(ui, "watch_plan_ok"):
                        ui.watch_plan_ok(len(operations), unique_files, auto=False)
                    else:
                        ui.note("Resuming watch... Copy another AI reply to apply.", "info")
                else:
                    if getattr(args, "notify", True) and hasattr(ui, "watch_plan_error"):
                        ui.watch_plan_error("Plan application or verification failed. See clipboard diagnostic for the recovery outcome.")
                break
            elif choice in {"n", "no", "skip"}:
                ui.note("Skipped plan. Resuming watch...", "info")
                break
            elif choice in {"d", "diff"}:
                ui.show_diff(diff_text)
            elif choice in {"t", "tree"}:
                ui.show_tree(operations)
            elif choice in {"q", "quit", "exit"}:
                ui.note("Exited watch mode.", "info")
                return 0
            else:
                ui.warn(f"Unknown choice '{choice}'. Enter 'y', 'n', 'd', 't', or 'q'.")

    return 0
