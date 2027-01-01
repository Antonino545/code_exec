"""Plan validation and execution workflow for the code-exec CLI.

The public command-line entry point remains in :mod:`code_exec`; this module
owns operation execution, preflight/diff generation, error guidance, context
fetching, and post-apply verification.
"""

from __future__ import annotations

import io
import shutil
import signal
import subprocess
import sys
from pathlib import Path

from code_exec.plan.guards import check_python_syntax
from code_exec.ui.terminal import emit_event, ui
# Re-exported so existing callers keep importing these from here.
from code_exec.io.fetch import _find_symbol_range, handle_fetch_operations  # noqa: F401 (re-export)
from code_exec.io.git import generate_commit_prompt, perform_git_commit  # noqa: F401 (re-export)

from code_exec.core.types import CommandFailed, OpError, Operation, ROOT  # noqa: F401 (re-export)
from code_exec.runtime.sandbox import build_strict_command, sandbox_available
from code_exec.plan.matcher import find_unique  # noqa: F401 (re-export)

from code_exec.io.fs import RealFS, VirtualFS

# Moved to smaller modules; re-exported so existing imports keep working.
from code_exec.core.host import _project_root, get_clipboard, set_clipboard
from code_exec.plan.fuzzy_review import (  # noqa: F401
    AUDIT_FUZZY_RESOLUTIONS,
    interactive_fuzzy_resolver,
    validate_fuzzy_replacement_safety,
)
from code_exec.core.errors import (  # noqa: F401 (re-export)
    _error_history,
    _extract_candidate_diff,
    _extract_operation_context,
    _get_error_guidance,
    _trim_output,
    copy_error_to_clipboard,
    copy_verification_error_to_clipboard,
    describe_exception,
)
from code_exec.plan.ops import _stale_range_hint, execute  # noqa: F401 (re-export)
from code_exec.plan.preflight import (  # noqa: F401
    check_paths,
    describe_operation,
    generate_plan_diff,
    preflight,
    should_show_folder_tree,
)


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


def apply_plan(operations: list[Operation], timeout: int, no_commit: bool = False, ask_commit: bool = True, dry_run: bool = False, match_cache: dict | None = None, verify_cmd: str | None = None,
               approved: frozenset = frozenset(), remembered: frozenset = frozenset()) -> int:
    AUDIT_FUZZY_RESOLUTIONS.clear()
    fetch_ops = [op for op in operations if op.command == "FETCH"]
    exec_ops = [op for op in operations if op.command not in {"COMMIT", "FETCH"}]

    if fetch_ops:
        try:
            _, count, lines_fetched, tokens = handle_fetch_operations(fetch_ops)
            ui.fetch_success(count, lines_fetched, tokens)
            emit_event("step", text=f"Loaded {count} requested file{'' if count == 1 else 's'} ({lines_fetched} lines)")
        except OpError as exc:
            emit_event("failure", message=str(exc), state="no_changes")
            return fail(str(exc))
        if not exec_ops:
            return 0

    fs = VirtualFS() if dry_run else RealFS(timeout, approved, remembered)
    if hasattr(signal, "SIGTERM"):
        try:
            signal.signal(signal.SIGTERM, _raise_interrupt)
        except (ValueError, OSError):
            pass
    commit_op = next((op for op in operations if op.command == "COMMIT"), None)
    commit_msg = commit_op.args[0] if commit_op else None
    ui.start_apply(len(exec_ops))
    if commit_msg and not exec_ops:
        emit_event("step", text="No file changes in this plan, only a commit")
    modified_paths: list[str] = []
    run_outputs: list[tuple[str, str]] = []
    ssh_runs: list[dict] = []

    def _loc(op: Operation) -> str:
        return f" [plan line {op.source_line}]" if op.source_line else ""

    try:
        step = 0
        for op in operations:
            if op.command == "COMMIT":
                continue
            step += 1
            try:
                if op.command == "SSH":
                    from code_exec.runtime.policy import validate_ssh_operation
                    from code_exec.core.settings import allowed_ssh_hosts

                    host, ssh_cmd, elevated = validate_ssh_operation(op, allowed_ssh_hosts(_project_root()))
                    if dry_run:
                        message = f"Dry-run SSH {'--sudo ' if elevated else ''}{host} -- {ssh_cmd}"
                    else:
                        record = fs.run_ssh(host, ssh_cmd, elevated=elevated)
                        ssh_runs.append(record)
                        message = f"SSH {'sudo ' if elevated else ''}{host} (exit 0; not undoable)"
                elif op.command == "RUN":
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
        # The command output was already streamed: the first line says what went wrong.
        emit_event("failure", message=str(exc).split("\n", 1)[0], state=state)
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
        emit_event("failure", message=describe_exception(exc), state=state)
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
    ui.auto_summary(len(set(modified_paths)), fs.auto_ran)

    # Post-apply verification hook (--verify)
    if verify_cmd:
        actual_verify_cmd = detect_verification_command() if verify_cmd == "auto" else verify_cmd
        if actual_verify_cmd:
            ui.note(f"Running post-apply verification: {actual_verify_cmd}", "run")
            try:
                run_cmd, run_env = actual_verify_cmd, None
                if sandbox_available(_project_root()):
                    run_cmd, run_env = build_strict_command(actual_verify_cmd, _project_root())
                with ui.running(f"Verifying with {actual_verify_cmd}"):
                    res = subprocess.run(
                        run_cmd,
                        env=run_env,
                        shell=True,
                        cwd=str(_project_root()),
                        stdin=subprocess.DEVNULL,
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
    emit_event("changed", paths=[str(path) for path in unique_modified], message=commit_msg or "")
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
    if ssh_runs:
        summary_lines.append(f"SSH runs ({len(ssh_runs)} — not reversible by code-exec undo):")
        for rec in ssh_runs:
            elev = " --sudo" if rec.get("elevated") else ""
            summary_lines.append(f"- {rec.get('host')}{elev} -- {rec.get('command')} (exit {rec.get('exit_code')})")
    try:
        set_clipboard("\n".join(summary_lines))
    except Exception:
        pass
    if commit_msg and not no_commit:
        # Committing is never automatic: unattended runs (--yes) leave it to you.
        if not ask_commit:
            ui.note(f"Not committed. Suggested message: {commit_msg}", "info")
        elif ui.prompt_commit(commit_msg):
            unique_paths = list(dict.fromkeys(modified_paths))
            success, out = perform_git_commit(commit_msg, unique_paths)
            if success:
                ui.commit_success(out, commit_msg)
            else:
                ui.commit_failed(out)

    return 0
