"""Plan validation and execution workflow for the code-exec CLI.

The public command-line entry point remains in :mod:`code_exec`; this module
owns operation execution, preflight/diff generation, error guidance, context
fetching, and post-apply verification.
"""

from __future__ import annotations

import argparse
import difflib
import hashlib
import io
import os
import re
import shutil
import signal
import subprocess
import sys
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from code_exec_guards import check_python_syntax
from code_exec_ui import ui
# Re-exported so existing callers keep importing these from here.
from code_exec_fetch import _find_symbol_range, handle_fetch_operations
from code_exec_git import generate_commit_prompt, perform_git_commit

# Re-export types, constants, and errors for backward compatibility
from code_exec_types import (
    ALLOWED_RUN_COMMAND_PREFIXES,
    COMMANDS,
    DEFAULT_RUN_TIMEOUT,
    FORBIDDEN_RUN_SUBSTRINGS,
    INTERACTIVE_ONLY_PREFIXES,
    PROTECTED_FILE_EXACT,
    PROTECTED_NAMES,
    PROTECTED_SUFFIXES,
    SHELL_CHAINING_OPERATORS,
    CommandFailed,
    FuzzyCandidate,
    MatchResult,
    OpError,
    Operation,
    ROOT,
    Unverifiable,
    clean_path,
)

# Re-export sandbox and validation
from code_exec_sandbox import (
    build_sandboxed_command,
    build_strict_command,
    sandbox_available,
    validate_run_command,
)

# Re-export matching engine
from code_exec_matcher import (
    CONFIDENT_THRESHOLD,
    RESOLVER_THRESHOLD,
    _adjust_indentation,
    _find_closest_match,
    _find_high_similarity_candidates,
    _find_high_similarity_match,
    _get_leading_indent,
    _match_line_spans,
    _normalize_jsx_line,
    _semantic_similarity,
    _strip_symbols_and_emojis,
    apply_unified_patch,
    find_all,
    find_unique,
    parse_unified_diff,
)

# Re-export parser and clipboard
from code_exec_parser import (
    expect_keyword,
    extract_plan,
    get_clipboard,
    parse_operations,
    read_block,
    set_clipboard,
    set_clipboard_file,
)

# Re-export filesystems and path/text helpers
from code_exec_fs import (
    BACKUP_ROOT,
    NEW_FILE_MODE,
    RealFS,
    VirtualFS,
    _remove,
    atomic_write,
    newline_style,
    read_text,
    rel,
    safe_path,
    undo_last_run,
    with_newlines,
)

# Moved to smaller modules; re-exported so existing imports keep working.
from code_exec_host import (  # noqa: F401
    _project_root,
    get_clipboard,
    set_clipboard,
    set_clipboard_file,
)
from code_exec_fuzzy_review import (  # noqa: F401
    AUDIT_FUZZY_RESOLUTIONS,
    interactive_fuzzy_resolver,
    validate_fuzzy_replacement_safety,
)
from code_exec_errors import (  # noqa: F401
    MAX_ATTACH_CHARS,
    MAX_ATTACH_LINES,
    _error_history,
    _excerpt_section,
    _extract_candidate_diff,
    _extract_operation_context,
    _get_error_guidance,
    _recovery_guidance,
    _trim_output,
    copy_error_to_clipboard,
    copy_verification_error_to_clipboard,
    describe_exception,
)
from code_exec_ops import (  # noqa: F401
    _cached_match,
    _remember_original,
    _shifted_range,
    _stale_range_hint,
    execute,
)
from code_exec_preflight import (  # noqa: F401
    _lines,
    check_paths,
    describe_operation,
    generate_plan_diff,
    preflight,
    should_show_folder_tree,
)


# ============================================================
# Operation execution
# ============================================================

# ============================================================
# Display
# ============================================================

def fail(message: str) -> int:
    copy_error_to_clipboard(message, recovery_state="no_changes")
    ui.error(message)
    return 1


def read_input(args) -> str:
    if args.file == "-":
        return sys.stdin.read()
    if args.file:
        return Path(args.file).read_text(encoding="utf-8")
    return get_clipboard()


def _raise_interrupt(signum, frame):
    raise KeyboardInterrupt


def detect_verification_command() -> str | None:
    """Auto-detects a reasonable lint/typecheck/test command for the project."""
    if (_project_root() / ".code-exec-verify").is_file():
        cmd = (_project_root() / ".code-exec-verify").read_text(encoding="utf-8").strip()
        if cmd:
            return cmd

    if (_project_root() / "package.json").is_file():
        if (_project_root() / "tsconfig.json").is_file():
            return "npx tsc --noEmit"
        return "npm test"
    elif (_project_root() / "Cargo.toml").is_file():
        return "cargo test"
    elif (_project_root() / "pyproject.toml").is_file() or (_project_root() / "setup.py").is_file() or any(_project_root().glob("test*.py")):
        if shutil.which("ruff"):
            return "ruff check ."
        elif shutil.which("pytest") and (_project_root() / "tests").is_dir():
            return "pytest"
        return "python3 -m unittest"
    return None


def _save_recovery(fs: RealFS, *, recovery_required: bool = False) -> tuple[bool, str]:
    if not fs.journal:
        return True, "No journaled file changes to undo."
    try:
        fs.save_backup_manifest(recovery_required=recovery_required)
    except Exception as exc:
        details = (
            f"ERR|RECOVERY_SAVE_FAILED|{exc}. Recovery manifest was not saved. "
            + (f"Backup data retained at {fs.backup_dir}; inspect it before retrying."
               if fs.backup_dir is not None else "No backup directory could be created; inspect current files before retrying.")
        )
        ui.warn(details)
        return False, details
    return True, f"Recovery manifest saved at {fs.backup_dir / 'manifest.json'}. Use code-exec undo to restore journaled file changes."


def apply_plan(operations: list[Operation], timeout: int, no_commit: bool = False, auto_commit: bool = False, dry_run: bool = False, match_cache: dict | None = None, verify_cmd: str | None = None,
               mode: str = "ask", approved: frozenset = frozenset(), remembered: frozenset = frozenset()) -> int:
    AUDIT_FUZZY_RESOLUTIONS.clear()
    fetch_ops = [op for op in operations if op.command == "FETCH"]
    exec_ops = [op for op in operations if op.command not in {"COMMIT", "FETCH"}]

    if fetch_ops:
        try:
            _, count, lines_fetched, tokens = handle_fetch_operations(fetch_ops)
            ui.fetch_success(count, lines_fetched, tokens)
        except OpError as exc:
            return fail(str(exc))
        if not exec_ops:
            return 0

    fs = VirtualFS() if dry_run else RealFS(timeout, mode, approved, remembered)
    if hasattr(signal, "SIGTERM"):
        try:
            signal.signal(signal.SIGTERM, _raise_interrupt)
        except (ValueError, OSError):
            pass
    commit_op = next((op for op in operations if op.command == "COMMIT"), None)
    commit_msg = commit_op.args[0] if commit_op else None
    ui.start_apply(len(exec_ops))
    modified_paths: list[str] = []
    run_outputs: list[tuple[str, str]] = []

    def _loc(op: Operation) -> str:
        return f" [plan line {op.source_line}]" if op.source_line else ""

    try:
        step = 0
        for op in operations:
            if op.command == "COMMIT":
                continue
            step += 1
            try:
                if op.command == "RUN":
                    check_python_syntax(fs)
                    buf = io.StringIO()
                    orig_stdout = sys.stdout

                    class _TeeStdout:
                        def write(self, s):
                            orig_stdout.write(s)
                            return buf.write(s)

                        def flush(self):
                            orig_stdout.flush()
                            return buf.flush()

                        def __getattr__(self, name):  # isatty, encoding, ...
                            return getattr(orig_stdout, name)

                    sys.stdout = _TeeStdout()
                    try:
                        message = execute(op, fs, _match_cache=match_cache)
                    finally:
                        sys.stdout = orig_stdout
                    captured = buf.getvalue().strip()
                    if captured:
                        run_outputs.append((op.args[0], _trim_output(captured, head=40, tail=80, max_chars=4000)))
                else:
                    message = execute(op, fs, _match_cache=match_cache)
            except OpError as exc:
                raise type(exc)(
                    f"Operation {step} ({describe_operation(op)}){_loc(op)}: {exc}"
                ) from None
            if message:
                ui.step_done(step, len(exec_ops), message)
                if op.command in {"CREATE", "EDIT", "EDIT_RANGE", "REPLACE_SYMBOL", "DELETE", "APPEND", "PREPEND", "INSERT_BEFORE", "INSERT_AFTER", "REPLACE_ALL", "TOUCH", "CHMOD", "PATCH", "MKDIR"}:
                    modified_paths.append(op.args[0])
                elif op.command in {"MOVE", "COPY", "RENAME"}:
                    src_arg = op.args[0]
                    if not (any(ch in src_arg for ch in ("*", "?", "[")) or src_arg.startswith("regex:")):
                        modified_paths.append(src_arg)
                    modified_paths.append(op.args[1])

        check_python_syntax(fs)
    except CommandFailed as exc:
        saved, details = _save_recovery(fs)
        state = "retained" if fs.journal else "no_changes"
        ui.command_failed(str(exc), fs.backup_dir, changes_kept=bool(fs.journal), recovery_saved=saved)
        copy_error_to_clipboard(str(exc), recovery_state=state, recovery_details=details)
        return 1
    except (Exception, KeyboardInterrupt) as exc:
        ui.apply_interrupted(exc)
        state, details = "no_changes", ""
        if hasattr(fs, "journal"):
            count = len(fs.journal)
            errors = fs.rollback()
            ui.rollback_report(errors, count, fs.backup_dir, fs.ran_commands)
            if not errors:
                fs.cleanup()
                state = "rolled_back" if count else "no_changes"
            else:
                state = "incomplete_rollback"
                _, details = _save_recovery(fs, recovery_required=True)
                details = "\n".join(errors) + "\n" + details
        copy_error_to_clipboard(describe_exception(exc), recovery_state=state, recovery_details=details)
        return 1

    if dry_run:
        ui.dry_run()
        return 0

    saved, recovery_details = _save_recovery(fs)
    if not saved:
        copy_error_to_clipboard(recovery_details, recovery_state="retained", recovery_details=recovery_details)
        return 1
    ui.done()
    if AUDIT_FUZZY_RESOLUTIONS:
        ui.fuzzy_audit_summary(AUDIT_FUZZY_RESOLUTIONS)
    if mode == "auto":
        ui.auto_summary(len(set(modified_paths)), fs.auto_ran)

    # Post-apply verification hook (--verify)
    if verify_cmd:
        actual_verify_cmd = detect_verification_command() if verify_cmd == "auto" else verify_cmd
        if actual_verify_cmd:
            ui.note(f"Running post-apply verification: {actual_verify_cmd}", "run")
            try:
                run_cmd, run_env = actual_verify_cmd, None
                if mode == "auto" and sandbox_available(_project_root()):
                    run_cmd, run_env = build_strict_command(actual_verify_cmd, _project_root())
                with ui.running(f"Verifying with {actual_verify_cmd}"):
                    res = subprocess.run(
                        run_cmd,
                        env=run_env,
                        shell=True,
                        cwd=str(_project_root()),
                        stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT,
                        text=True,
                        timeout=timeout or 60,
                    )
                if res.returncode != 0:
                    ui.error(f"Verification failed ({actual_verify_cmd}): exit code {res.returncode}")
                    print(res.stdout)
                    unique_modified = list(dict.fromkeys(modified_paths))
                    copy_verification_error_to_clipboard(actual_verify_cmd, res.returncode, res.stdout, unique_modified, recovery_details=recovery_details)
                    ui.note("Verification error and fix prompt copied to clipboard!", "warn")
                    return res.returncode
                else:
                    ui.note("Verification passed cleanly!", "ok")
            except subprocess.TimeoutExpired:
                message = f"Verification timed out after {timeout or 60} seconds."
                ui.error(message)
                copy_error_to_clipboard(message, recovery_state="retained", recovery_details=recovery_details)
                return 1
            except Exception as exc:
                message = f"Failed to execute verification hook: {exc}"
                ui.error(message)
                copy_error_to_clipboard(message, recovery_state="retained", recovery_details=recovery_details)
                return 1

    unique_modified = list(dict.fromkeys(modified_paths))
    summary_lines = [
        "Plan applied: OK",
        f"Operations: {len(exec_ops)}",
        f"Modified files ({len(unique_modified)}):",
    ]
    if unique_modified:
        summary_lines.extend(f"- {p}" for p in unique_modified)
    else:
        summary_lines.append("- (none)")
    if run_outputs:
        summary_lines.append(f"RUN outputs ({len(run_outputs)}):")
        for cmd, out in run_outputs:
            summary_lines.append(f"$ {cmd}")
            summary_lines.append(out)
    try:
        set_clipboard("\n".join(summary_lines))
    except Exception:
        pass
    if commit_msg and not no_commit:
        should_commit = auto_commit or (not exec_ops) or ui.prompt_commit(commit_msg)
        if should_commit:
            unique_paths = list(dict.fromkeys(modified_paths))
            success, out = perform_git_commit(commit_msg, unique_paths)
            if success:
                ui.commit_success(out, commit_msg)
            else:
                ui.commit_failed(out)

    return 0
