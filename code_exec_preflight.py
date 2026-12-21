"""
code_exec_preflight.py - Dry run, diffs and path checks done before a plan is applied.
"""
from __future__ import annotations

import difflib
from code_exec_ui import ui
from code_exec_types import OpError, Operation, Unverifiable
from code_exec_sandbox import validate_run_command
from code_exec_fs import VirtualFS, read_text, safe_path
from code_exec_guards import check_python_syntax
from code_exec_host import _project_root
from code_exec_ops import execute


def should_show_folder_tree(operations: list[Operation]) -> bool:
    for op in operations:
        cmd = op.command
        if cmd in {"MKDIR", "MOVE", "RENAME", "COPY"}:
            return True
        if cmd == "DELETE" and op.args:
            path_str = str(op.args[0])
            if "/" in path_str or (_project_root() / path_str).is_dir():
                return True
        if cmd in {"CREATE", "TOUCH"} and op.args:
            if "/" in str(op.args[0]):
                return True
    return False


def check_paths(op: Operation) -> None:
    if op.command in {"RUN", "COMMIT"}:
        return
    for idx, value in enumerate(op.args):
        # Skip path normalization on source wildcard patterns
        if idx == 0 and op.command in {"MOVE", "COPY"} and any(ch in value for ch in ("*", "?", "[")):
            continue
        if idx == 0 and op.command in {"MOVE", "COPY"} and value.startswith("regex:"):
            continue
        if op.command in {"FETCH", "CHMOD", "EDIT_RANGE", "REPLACE_SYMBOL"} and idx > 0:
            continue
        safe_path(value, follow_leaf=(op.command != "FETCH"))


def generate_plan_diff(operations: list[Operation], _match_cache: dict | None = None) -> str:
    """Generates unified diff text for all planned file modifications."""
    vfs = VirtualFS()
    diff_lines = []

    for op in operations:
        cmd = op.command
        if cmd == "CREATE":
            target = op.args[0]
            new_text = op.data or ""
            diff = difflib.unified_diff(
                [],
                new_text.splitlines(keepends=True),
                fromfile="/dev/null",
                tofile=f"b/{target}",
            )
            diff_lines.extend(diff)
            try:
                execute(op, vfs, _match_cache=_match_cache)
            except Exception:
                pass
        elif cmd in {"EDIT", "EDIT_RANGE", "REPLACE_SYMBOL", "INSERT_BEFORE", "INSERT_AFTER", "APPEND", "PREPEND", "REPLACE_ALL", "PATCH"}:
            target = op.args[0]
            try:
                target_path = safe_path(target)
                old_text = ""
                if vfs.lexists(target_path):
                    old_text = vfs.read(target_path)
                elif target_path.is_file():
                    old_text = read_text(target_path)
                execute(op, vfs, _match_cache=_match_cache)
                new_text = vfs.read(target_path)
                diff = difflib.unified_diff(
                    old_text.splitlines(keepends=True),
                    new_text.splitlines(keepends=True),
                    fromfile=f"a/{target}",
                    tofile=f"b/{target}",
                )
                diff_lines.extend(diff)
            except OpError as exc:
                if "ERR|STALE_FILE|" in str(exc):
                    raise
            except Exception:
                pass
        elif cmd in {"TOUCH", "CHMOD", "MKDIR"}:
            try:
                execute(op, vfs, _match_cache=_match_cache)
            except Exception:
                pass
        elif cmd == "DELETE":
            target = op.args[0]
            try:
                target_path = safe_path(target)
                old_text = ""
                if target_path.is_file():
                    old_text = read_text(target_path)
                diff = difflib.unified_diff(
                    old_text.splitlines(keepends=True),
                    [],
                    fromfile=f"a/{target}",
                    tofile="/dev/null",
                )
                diff_lines.extend(diff)
                execute(op, vfs, _match_cache=_match_cache)
            except Exception:
                pass
        elif cmd in {"MOVE", "RENAME"}:
            diff_lines.append(f"--- a/{op.args[0]}\n+++ b/{op.args[1]}\n@@ move/rename @@\n")
            try:
                execute(op, vfs, _match_cache=_match_cache)
            except Exception:
                pass
        elif cmd == "COPY":
            diff_lines.append(f"--- /dev/null\n+++ b/{op.args[1]}\n@@ copy from {op.args[0]} @@\n")
            try:
                execute(op, vfs, _match_cache=_match_cache)
            except Exception:
                pass
    return "".join(diff_lines)


def preflight(operations: list[Operation]) -> tuple[str | None, int, dict]:
    """
    Validate and dry-run the operation list.

    Returns (deferred_reason, deferred_count, match_cache).
    match_cache maps id(op) -> MatchResult with a source fingerprint for
    EDIT/INSERT ops. Preview and apply reuse offsets only for that content.
    """
    vfs = VirtualFS()
    reason = None
    trigger = 0
    match_cache: dict = {}

    def _loc(op: Operation) -> str:
        return f" [plan line {op.source_line}]" if op.source_line else ""

    # Phase 1: Static Consistency & Conflict Verification
    file_history: dict[str, list[str]] = {}
    for number, op in enumerate(operations, 1):
        if op.command == "RUN":
            validate_run_command(op.args[0])
        elif op.command not in {"RUN", "COMMIT"}:
            args_to_check = []
            for idx, path_arg in enumerate(op.args):
                if op.command in {"FETCH", "CHMOD", "EDIT_RANGE", "REPLACE_SYMBOL"} and idx > 0:
                    continue
                if idx == 0 and op.command in {"MOVE", "COPY"} and (any(ch in path_arg for ch in ("*", "?", "[")) or path_arg.startswith("regex:")):
                    continue
                args_to_check.append(path_arg)
            for path_arg in args_to_check:
                path_str = str(safe_path(path_arg, follow_leaf=False))
                history = file_history.setdefault(path_str, [])
                if op.command == "CREATE" and "CREATE" in history:
                    raise OpError(f"Operation {number} ({describe_operation(op)}){_loc(op)}: ERR|CONFLICTING_OPERATIONS|{path_arg} - multiple CREATE commands for same file")
                if op.command in {"EDIT", "EDIT_RANGE", "REPLACE_SYMBOL", "APPEND", "PREPEND", "INSERT_BEFORE", "INSERT_AFTER", "REPLACE_ALL", "CHMOD", "PATCH"}:
                    if "DELETE" in history:
                        raise OpError(f"Operation {number} ({describe_operation(op)}){_loc(op)}: ERR|CONFLICTING_OPERATIONS|{path_arg} - attempting to operate on a file that was DELETED in the same plan")
                history.append(op.command)

    # Phase 2: Virtual Simulation — also builds the match_cache
    for number, op in enumerate(operations, 1):
        try:
            if reason is not None:
                check_paths(op)
            elif op.command == "RUN":
                reason, trigger = "a RUN command", number
            else:
                try:
                    execute(op, vfs, _match_cache=match_cache)
                except Unverifiable as exc:
                    reason, trigger = str(exc), number
        except OpError as exc:
            raise OpError(
                f"Operation {number} ({describe_operation(op)}){_loc(op)}: {exc}"
            ) from None

    # A deferred plan is only half simulated, so apply_plan checks the finished files.
    if reason is None:
        check_python_syntax(vfs)

    return reason, (len(operations) - trigger if reason else 0), match_cache


def _lines(text: str | None) -> int:
    return 0 if not text else text.count("\n") + 1


def describe_operation(op: Operation) -> str:
    return ui.describe_op(op)
