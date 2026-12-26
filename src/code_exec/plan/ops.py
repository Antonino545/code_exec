"""
src/code_exec/plan/ops.py - Applies one plan operation to a filesystem.
"""
from __future__ import annotations

import difflib
import hashlib
import os
import re
from pathlib import Path
from code_exec.core.types import PROTECTED_NAMES, MatchResult, OpError, Operation
from code_exec.plan.matcher import _adjust_indentation, _get_leading_indent, apply_unified_patch, find_all, find_unique
from code_exec.io.fs import VirtualFS, newline_style, rel, safe_path, with_newlines
from code_exec.plan.fuzzy_review import AUDIT_FUZZY_RESOLUTIONS, validate_fuzzy_replacement_safety
from code_exec.core.errors import MAX_ATTACH_CHARS
from code_exec.plan.symbols import replace_symbol
from code_exec.plan.guards import (
    reject_already_applied,
    reject_duplicated_tail,
    reject_placeholders,
    strip_line_numbers,
)
from code_exec.core.host import _project_root


def _shifted_range(
    original: str | None, lines: list[str], start: int, end: int, expected: str
) -> tuple[int, int] | None:
    """
    The AI numbers lines from the file as it was before the plan. If earlier operations of
    the same plan moved an untouched range, return where it is now; otherwise None.
    """
    if original is None:
        return None
    before = original.splitlines()
    if end > len(before) or "\n".join(before[start - 1:end]) != expected:
        return None
    for tag, i1, i2, j1, _ in difflib.SequenceMatcher(None, before, lines, autojunk=False).get_opcodes():
        if tag == "equal" and i1 <= start - 1 and end <= i2:
            first = j1 + (start - 1 - i1)
            return first + 1, first + 1 + (end - start)
    return None


def _stale_range_hint(path: str, lines: list[str], start: int, end: int, expected: str) -> str:
    """Tells the AI where the expected lines went, or what the range holds now."""
    wanted = expected.split("\n")
    if wanted and wanted[-1] == "":
        wanted = wanted[:-1]
    size = len(wanted)
    found = [i + 1 for i in range(len(lines) - size + 1) if lines[i:i + size] == wanted] if size else []
    if len(found) == 1:
        return (f"\nThe EXPECT lines are unchanged but now at {found[0]}-{found[0] + size - 1}: "
                f"use EDIT_RANGE {path} {found[0]}-{found[0] + size - 1}")
    block = "\n".join(lines[start - 1:end])
    if end - start >= 80 or len(block) > MAX_ATTACH_CHARS:
        return ""
    return (f"\n----- current lines {start}-{end}, copy exactly into EXPECT -----\n"
            f"{block}\n----- end of current lines -----")


def _cached_match(op: Operation, doc: str, needle: str, label: str, cache: dict | None) -> MatchResult:
    fingerprint = hashlib.sha256(doc.encode("utf-8")).hexdigest()
    match = cache.get(id(op)) if cache is not None else None
    if match is not None and match.source_fingerprint is not None:
        if match.source_fingerprint != fingerprint:
            raise OpError(
                f"ERR|STALE_FILE|{op.args[0]} - File changed since validation; "
                "FETCH current content and rebuild the plan before applying it"
            )
        return match
    # Older callers may supply an unguarded MatchResult. Recompute it rather
    # than trusting offsets without knowing which content they refer to.
    match = find_unique(doc, needle, label, op.args[0])
    match.source_fingerprint = fingerprint
    if cache is not None:
        cache[id(op)] = match
    return match


def _remember_original(op: Operation, fs) -> None:
    """Keeps each file as it was before the plan first edits it."""
    if op.command not in {"EDIT", "EDIT_RANGE", "REPLACE_SYMBOL", "REPLACE_ALL", "INSERT_BEFORE", "INSERT_AFTER",
                          "APPEND", "PREPEND", "PATCH"}:
        return
    path = safe_path(op.args[0])
    if not fs.is_file(path):
        return
    if not hasattr(fs, "plan_originals"):
        fs.plan_originals = {}
    if path not in fs.plan_originals:
        fs.plan_originals[path] = fs.read(path)


def execute(op: Operation, fs, _match_cache: dict | None = None) -> str | None:
    command = op.command
    args = op.args
    _remember_original(op, fs)

    if command == "CREATE":
        path = safe_path(args[0], follow_leaf=False)
        if fs.lexists(path):
            raise OpError(f"ERR|CREATE_EXISTS|{args[0]}")
        text = op.data
        if text and not text.endswith("\n"):
            text += "\n"
        fs.write(path, text)
        return f"Created {args[0]}"

    if command == "PATCH":
        path = safe_path(args[0])
        if not fs.is_file(path):
            raise OpError(f"ERR|FILE_NOT_FOUND|{args[0]}")
        doc = fs.read(path)
        newline = newline_style(doc)
        new_doc, count = apply_unified_patch(doc, op.data or "", args[0], newline)
        fs.write(path, new_doc)
        return f"Patched {args[0]} ({count} hunk{'s' if count != 1 else ''})"

    if command == "REPLACE_SYMBOL":
        path = safe_path(args[0])
        if not fs.is_file(path):
            raise OpError(f"ERR|FILE_NOT_FOUND|{args[0]}")
        doc = fs.read(path)
        reject_placeholders(args[0], doc, op.data)
        new_doc, start, end = replace_symbol(args[0], doc, args[1], op.data)
        fs.write(path, new_doc)
        return f"Replaced {args[1]} (lines {start}-{end}) in {args[0]}"

    if command == "EDIT_RANGE":
        path = safe_path(args[0])
        if not fs.is_file(path):
            raise OpError(f"ERR|FILE_NOT_FOUND|{args[0]}")
        start, end = int(args[1]), int(args[2])
        doc = fs.read(path)
        lines = doc.splitlines()
        original = getattr(fs, "plan_originals", {}).get(path)
        known_length = max(len(lines), len(original.splitlines()) if original is not None else 0)
        if start < 1 or end < start or end > known_length:
            raise OpError(
                f"ERR|STALE_RANGE|{args[0]}|lines {start}-{end} are outside the current "
                f"file range (1-{len(lines)}); FETCH the current file and rebuild this edit"
            )
        data, extra = strip_line_numbers(args[0], doc, op.data, op.extra)
        expected = data.replace("\r\n", "\n").replace("\r", "\n")
        # Prefer the numbering the AI saw: in repeated code the stated lines can also
        # match by coincidence after an earlier operation moved them.
        moved = _shifted_range(original, lines, start, end, expected) if original not in (None, doc) else None
        if moved:
            start, end = moved
        actual = "\n".join(lines[start - 1:end])
        if actual != expected:
            raise OpError(
                f"ERR|STALE_RANGE|{args[0]}|current lines {start}-{end} differ from EXPECT; "
                "FETCH the current range and rebuild this edit"
                + _stale_range_hint(args[0], lines, start, end, expected)
            )
        newline = newline_style(doc)
        replacement = extra.replace("\r\n", "\n").replace("\r", "\n")
        replacement_lines = replacement.splitlines() if replacement else []
        reject_placeholders(args[0], doc, replacement)
        reject_duplicated_tail(args[0], actual, replacement, "\n".join(lines[end:]))
        updated = lines[:start - 1] + replacement_lines + lines[end:]
        new_doc = newline.join(updated)
        if doc.endswith(("\n", "\r")) and updated:
            new_doc += newline
        fs.write(path, new_doc)
        return f"Edited exact lines {start}-{end} in {args[0]}"

    if command in {"EDIT", "INSERT_BEFORE", "INSERT_AFTER", "APPEND", "PREPEND"}:
        path = safe_path(args[0])
        if not fs.is_file(path):
            raise OpError(f"ERR|FILE_NOT_FOUND|{args[0]}")

        doc = fs.read(path)
        newline = newline_style(doc)

        if command == "EDIT":
            data, extra = strip_line_numbers(args[0], doc, op.data, op.extra)
            replacement = with_newlines(extra, newline)
            try:
                match = _cached_match(op, doc, with_newlines(data, newline), "SEARCH", _match_cache)
            except OpError as exc:
                if "_NOT_FOUND" in str(exc) or "_FUZZY_REJECTED" in str(exc):
                    reject_already_applied(args[0], doc, data, replacement)
                raise

            # Auto-align indentation if matching occurred under indentation drift
            if match.fuzzy and match.line_range is not None:
                replacement = _adjust_indentation(doc, match.line_range, data, replacement, newline)

            reject_placeholders(args[0], doc, replacement)
            matched = doc[match.start : match.end]
            rest = doc[match.end :]
            if not rest or rest[0] in "\r\n" or matched.endswith("\n"):
                reject_duplicated_tail(args[0], matched, replacement, rest)

            new = doc[: match.start] + replacement + rest
            if match.fuzzy:
                validate_fuzzy_replacement_safety(args[0], doc, new, match)
                if not isinstance(fs, VirtualFS):
                    AUDIT_FUZZY_RESOLUTIONS.append((args[0], match.line_range, getattr(match, "similarity", 1.0)))
            note = match.note
            done = "Edited"

        elif command in {"INSERT_BEFORE", "INSERT_AFTER"}:
            data, extra = strip_line_numbers(args[0], doc, op.data, op.extra)
            match = _cached_match(op, doc, with_newlines(data, newline), "MARKER", _match_cache)
            content = with_newlines(extra, newline)

            if match.fuzzy and match.line_range is not None:
                doc_lines = doc.split("\n")
                doc_indent = _get_leading_indent(doc_lines[match.line_range[0]])
                content_lines = content.split(newline)
                first_c = next((ln for ln in content_lines if ln.strip()), "")
                if doc_indent and not _get_leading_indent(first_c):
                    content = newline.join((doc_indent + ln if ln.strip() else ln) for ln in content_lines)

            content_clean = content[:-len(newline)] if content.endswith(newline) else content
            if command == "INSERT_BEFORE":
                new = doc[: match.start] + content_clean + newline + doc[match.start :]
                done = "Inserted before marker in"
            else:
                new = doc[: match.end] + newline + content_clean + doc[match.end :]
                done = "Inserted after marker in"
            if match.fuzzy:
                validate_fuzzy_replacement_safety(args[0], doc, new, match)
                if not isinstance(fs, VirtualFS):
                    AUDIT_FUZZY_RESOLUTIONS.append((args[0], match.line_range, getattr(match, "similarity", 1.0)))
            note = match.note

        elif command == "APPEND":
            base = doc if (not doc or doc.endswith("\n")) else doc + newline
            content = with_newlines(op.data, newline)
            if not content.endswith(newline):
                content += newline
            new = base + content
            note = ""
            done = "Appended to"

        else:
            bom = "\ufeff" if doc.startswith("\ufeff") else ""
            content = with_newlines(op.data, newline)
            if not content.endswith(newline):
                content += newline
            new = bom + content + doc[len(bom):]
            note = ""
            done = "Prepended to"

        fs.write(path, new)
        return f"{done} {args[0]}{note}"

    if command == "REPLACE_ALL":
        path = safe_path(args[0])
        if not fs.is_file(path):
            raise OpError(f"ERR|FILE_NOT_FOUND|{args[0]}")
        doc = fs.read(path)
        newline = newline_style(doc)
        search = with_newlines(op.data, newline)
        replace = with_newlines(op.extra, newline)
        if not search:
            raise OpError(f"SEARCH block is empty for REPLACE_ALL in {args[0]}")
        # Use the smart multi-tier matcher so trailing-whitespace / indent drift is tolerated
        spans = find_all(doc, search, args[0])  # returns spans in reverse (right-to-left) order
        count = len(spans)
        reject_placeholders(args[0], doc, replace)
        new = doc
        for start, end in spans:
            new = new[:start] + replace + new[end:]
        fs.write(path, new)
        return f"Replaced {count} occurrence(s) in {args[0]}"

    if command == "TOUCH":
        path = safe_path(args[0], follow_leaf=False)
        fs.touch(path)
        return f"Touched {args[0]}"
    if command == "CHMOD":
        path = safe_path(args[0])
        fs.chmod(path, args[1])
        return f"Changed mode of {args[0]} to {args[1]}"
    if command == "DELETE":
        path = safe_path(args[0], follow_leaf=False)
        if not fs.lexists(path):
            raise OpError(f"ERR|DELETE_NOT_FOUND|{args[0]}")
        fs.delete(path)
        return f"Deleted {args[0]}"

    if command in {"MOVE", "COPY", "RENAME"}:
        pattern = args[0]
        has_wildcard = any(ch in pattern for ch in ("*", "?", "[")) or pattern.startswith("regex:")

        # Handle wildcard / regex pattern move
        if command in {"MOVE", "COPY"} and has_wildcard:
            dst_dir = safe_path(args[1], follow_leaf=False)
            if fs.lexists(dst_dir) and not fs.is_dir(dst_dir):
                raise OpError(f"Target '{args[1]}' exists but is not a directory for pattern {command.lower()}")

            # Resolve matching files
            matched_paths: list[Path] = []
            if pattern.startswith("regex:"):
                rx = re.compile(pattern[6:])
                parent_dir = _project_root()
                for p in parent_dir.rglob("*"):
                    rel_p = rel(p)
                    if rx.search(rel_p) and not any(part in PROTECTED_NAMES for part in p.parts):
                        matched_paths.append(p)
            else:
                for p in _project_root().glob(pattern):
                    if not any(part in PROTECTED_NAMES for part in p.parts):
                        matched_paths.append(p)

            if not matched_paths:
                raise OpError(f"ERR|FILE_NOT_FOUND|{args[0]} - No files matched pattern '{pattern}'")

            # Ensure destination directory exists
            if not fs.lexists(dst_dir):
                fs.mkdir(dst_dir)

            moved_count = 0
            for item in sorted(matched_paths):
                item_safe = safe_path(rel(item), follow_leaf=False)
                item_dest = dst_dir / item.name
                if item_safe.resolve() == item_dest.resolve():
                    continue
                if item_safe.resolve() in item_dest.resolve().parents:
                    continue
                if fs.lexists(item_dest):
                    continue
                if command == "COPY":
                    fs.copy(item_safe, item_dest)
                else:
                    fs.move(item_safe, item_dest)
                moved_count += 1

            verb = "Copied" if command == "COPY" else "Moved"
            return f"{verb} {moved_count} file(s) matching '{pattern}' -> {args[1]}"

        src = safe_path(args[0], follow_leaf=(command == "COPY"))
        dst = safe_path(args[1], follow_leaf=False)
        if not fs.lexists(src):
            raise OpError(f"Source does not exist: {args[0]}")

        # Check identity: prevent operating onto itself before checking dst existence
        src_res = src.resolve()
        dst_res = dst.resolve() if dst.exists() else dst.parent.resolve() / dst.name
        if src_res == dst_res:
            raise OpError(f"Cannot {command.lower()} {args[0]} onto itself")
        if src.exists() and dst.exists():
            try:
                if os.path.samefile(src, dst):
                    raise OpError(f"Cannot {command.lower()} {args[0]} onto itself")
            except OSError:
                pass

        # Check nesting: prevent copying/moving a directory into its own child tree
        if src_res in dst_res.parents or (fs.is_dir(src) and (src in dst.parents or src_res in dst_res.parents)):
            raise OpError(f"Cannot {command.lower()} {args[0]} into itself")

        if fs.lexists(dst):
            raise OpError(f"Destination already exists: {args[1]}")

        if command == "COPY":
            fs.copy(src, dst)
            return f"Copied {args[0]} -> {args[1]}"
        fs.move(src, dst)
        past = "Moved" if command == "MOVE" else "Renamed"
        return f"{past} {args[0]} -> {args[1]}"

    if command == "MKDIR":
        path = safe_path(args[0])
        if fs.lexists(path) and not fs.is_dir(path):
            raise OpError(f"Path exists but is not a directory: {args[0]}")
        fs.mkdir(path)
        return f"Created directory {args[0]}"
    if command == "FETCH":
        path = safe_path(args[0])
        if not fs.is_file(path):
            raise OpError(f"ERR|FILE_NOT_FOUND|{args[0]}")
        range_str = f" ({args[1]})" if len(args) > 1 and args[1] else ""
        return f"Fetched {args[0]}{range_str}"
    if command == "RUN":
        fs.run(args[0])
        return None
    if command == "COMMIT":
        return None
    raise OpError(f"Unsupported command: {command}")
