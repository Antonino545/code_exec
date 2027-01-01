from __future__ import annotations

import difflib
import re
from typing import Callable

from code_exec.core.types import COMMANDS, Operation, OpError

# Moved to smaller modules; re-exported so existing imports keep working.
from code_exec.plan.syntax import (  # noqa: F401 (re-export)
    COMMAND_ALIASES,
    PRINT_WARNINGS,
    _ARROW,
    _CLOSE_STRICT,
    _DIFF_CLOSE,
    _DIFF_OPEN,
    _DIFF_SEP,
    _NEST_OPEN,
    _OPEN_LINE,
    _OPEN_SUFFIX,
    _PAIR_COMMANDS,
    _SHELL_WORDS,
    _warn,
    take_warnings,
)
from code_exec.io.clipboard import (  # noqa: F401 (re-export)
    get_clipboard,
    get_clipboard_change_count,
    set_clipboard,
    set_clipboard_file,
)
from code_exec.plan.sanitize import _is_strict_command, _normalize, _path, _sanitize_file_glitches
from code_exec.plan.extract import _has_later_command, _is_prose, extract_plan, has_plan  # noqa: F401 (re-export)

# A reply with no plan at all (a normal answer, a question...) is not an error: extract_plan
# returns "" and parse_operations("") returns []. A plan that was started but is broken or cut
# off still raises. Set to True to restore the old hard ERR|PLAN_NOT_FOUND.
# Several `code_exec` blocks in one reply are merged in order (with a warning).
# Set to False to restore the old hard ERR|MULTIPLE_PLANS failure.
MERGE_MULTIPLE_PLANS = True
NO_PLAN_IS_ERROR = False

# --------------------------------------------------------------------------- #
# Tunables
# --------------------------------------------------------------------------- #

# --------------------------------------------------------------------------- #
# Clipboard
# --------------------------------------------------------------------------- #

# --------------------------------------------------------------------------- #
# Normalisation: undo damage done by chats / renderers / copy-paste
# --------------------------------------------------------------------------- #

# --------------------------------------------------------------------------- #
# Line classification
# --------------------------------------------------------------------------- #

# --------------------------------------------------------------------------- #
# Plan extraction
# --------------------------------------------------------------------------- #

# --------------------------------------------------------------------------- #
# Block reading
# --------------------------------------------------------------------------- #

def _at_boundary(lines: list[str], k: int) -> bool:
    """True if what follows line `k` is something that can follow a closed block."""
    for line in lines[k + 1:]:
        s = line.strip()
        if s and not s.startswith("#"):
            return bool(
                s.startswith(("```", "~~~"))
                or s == "END_OF_FILE"
                or _is_strict_command(s)
                or _BOUNDARY_KEYWORD.match(s)
                or _DIFF_OPEN.match(s)
            )
    return True


def _find_close(lines: list[str], start: int, closer: re.Pattern[str], nested: bool = True) -> int:
    """
    Index of the line that closes a block whose content begins at `start`, or -1.
    A `>>>` line can also be part of the content, so the closer is the first one followed by
    a keyword, a command or the end. If none is, the first one wins.
    """
    depth = 1
    first = -1
    for k in range(start, len(lines)):
        line_str = lines[k].strip()
        if nested and _NEST_OPEN.match(line_str):
            depth += 1
        elif closer.match(line_str):
            if depth > 1:
                depth -= 1
            elif _at_boundary(lines, k):
                return k
            elif first < 0:
                first = k
        elif first >= 0 and _is_strict_command(line_str):
            break  # never swallow the next operation
    return first


def _read_delimited(lines: list[str], start: int) -> tuple[str, int]:
    """Read block content beginning at `start` (the opener line is already consumed)."""
    k = _find_close(lines, start, _CLOSE_STRICT)
    if k < 0:
        raise ValueError(f"Missing >>> for block opened at line {start}")
    return "\n".join(lines[start:k]), k + 1


_BOUNDARY_KEYWORD = re.compile(r"^(?:SEARCH|REPLACE|MARKER|CONTENT|EXPECT)\s*:?\s*(?:<{1,5})?\s*$", re.IGNORECASE)


def read_block(lines: list[str], i: int, inline_started: bool = False) -> tuple[str, int]:
    """Read a `<<< ... >>>` block (any `<`/`>` run) or raw lines up to END_OF_FILE."""
    if inline_started:
        return _read_delimited(lines, i)

    j = i
    while j < len(lines) and (not lines[j].strip() or lines[j].strip().startswith("#")):
        j += 1
    if j < len(lines) and _OPEN_LINE.match(lines[j].strip()):
        return _read_delimited(lines, j + 1)

    k = i
    while k < len(lines) and lines[k].strip() != "END_OF_FILE":
        k += 1
    if k >= len(lines):
        # Missing END_OF_FILE: tolerate it if no further command follows (last block in plan)
        has_later_cmd = any(_is_strict_command(ln) for ln in lines[i:])
        if not has_later_cmd:
            _warn(
                f"Missing END_OF_FILE for block starting at line {i + 1}; "
                "treating end of plan as implicit closer"
            )
            return "\n".join(lines[i:]), len(lines)
        raise ValueError(f"Missing END_OF_FILE for block starting at line {i + 1}")
    return "\n".join(lines[i:k]), k + 1


def expect_keyword(lines: list[str], i: int, keyword: str, command: str) -> tuple[int, bool]:
    """
    Accept `SEARCH`, `SEARCH <<<`, `SEARCH <`, `search:`, `Search: <<<` ... (case-insensitive).
    Returns (next line index, whether the block opener was on the keyword line).
    """
    while i < len(lines) and (not lines[i].strip() or lines[i].strip().startswith("#")):
        i += 1
    if i >= len(lines):
        raise ValueError(f"{command} requires {keyword} <<< ... >>> (plan ended before it)")
    line = lines[i].strip()
    m = re.match(rf"^{keyword}\s*:?\s*(<{{1,5}})?\s*$", line, re.IGNORECASE)
    if m:
        return i + 1, bool(m.group(1))
    raise ValueError(
        f"{command} requires {keyword} <<< ... >>> or a <<<< / ==== / >>>> block "
        f"(line {i + 1}, found {line[:40]!r})"
    )


def _try_diff_pair(lines: list[str], i: int, command: str) -> tuple[str, str, int] | None:
    """
    Read a conflict-marker pair (`<<<<` old `====` new `>>>>`) starting at line `i`.
    Returns (first, second, next_index), or None if the next line is not an opener.
    The closer is located first so a stray `====` in a later operation is never mistaken
    for this block's separator.
    """
    j = i
    while j < len(lines) and (not lines[j].strip() or lines[j].strip().startswith("#")):
        j += 1
    if j >= len(lines) or not _DIFF_OPEN.match(lines[j].strip()):
        return None

    start = j + 1
    end = _find_close(lines, start, _DIFF_CLOSE, nested=False)
    if end < 0:
        raise ValueError(f"{command}: missing >>>> for block opened at line {j + 1}")
    sep = next((k for k in range(start, end) if _DIFF_SEP.match(lines[k].strip())), -1)
    keyword_opened = not lines[j].strip().startswith("<")
    if keyword_opened:
        # `SEARCH <<<` is only a hybrid (keyword opener + ==== separator) when the block has a
        # separator AND is not followed by the matching REPLACE/CONTENT keyword; otherwise it is
        # a normal keyword block whose text merely contains a `====` line.
        second_kw = "CONTENT" if command.startswith("INSERT") else "REPLACE"
        nxt = end + 1
        while nxt < len(lines) and (not lines[nxt].strip() or lines[nxt].strip().startswith("#")):
            nxt += 1
        followed = nxt < len(lines) and re.match(rf"^{second_kw}\s*:?\s*(<{{1,5}})?\s*$", lines[nxt].strip(), re.IGNORECASE)
        if sep < 0 or followed:
            return None
        _warn(f"line {j + 1}: mixed block styles ('{lines[j].strip()}' with '===='); read as conflict-marker block")
    if sep < 0:
        raise ValueError(f"{command}: missing ==== separator in block opened at line {j + 1}")
    return "\n".join(lines[start:sep]), "\n".join(lines[sep + 1:end]), end + 1


def _read_pair(lines: list[str], i: int, command: str) -> tuple[str, str, int]:
    """One (search, replace) or (marker, content) pair, in either block style."""
    pair = _try_diff_pair(lines, i, command)
    if pair:
        return pair
    first_kw, second_kw = ("MARKER", "CONTENT") if command.startswith("INSERT") else ("SEARCH", "REPLACE")
    i, first_inline = expect_keyword(lines, i, first_kw, command)
    first, i = read_block(lines, i, inline_started=first_inline)
    i, second_inline = expect_keyword(lines, i, second_kw, command)
    second, i = read_block(lines, i, inline_started=second_inline)
    return first, second, i


def _peek_pair(lines: list[str], i: int, command: str) -> tuple[str, str, int] | None:
    """If another pair follows the one just read, read it (same command and path)."""
    j = i
    while j < len(lines) and (not lines[j].strip() or lines[j].strip().startswith("#")):
        j += 1
    if j >= len(lines):
        return None
    s = lines[j].strip()
    keyword = "MARKER" if command.startswith("INSERT") else "SEARCH"
    if not (_DIFF_OPEN.match(s) or re.match(rf"^{keyword}\s*:?\s*(<{{1,5}})?\s*$", s, re.IGNORECASE)):
        return None
    return _read_pair(lines, j, command)


# --------------------------------------------------------------------------- #
# Instruction parsing
# --------------------------------------------------------------------------- #

def _unwrap(text: str) -> str:
    """Drop a leading `$ ` prompt and wrapping quotes/backticks around a one-line argument."""
    text = text.strip()
    if text.startswith("$ "):
        text = text[2:].strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "`'\"":
        text = text[1:-1].strip()
    return text


def _resolve_command(raw: str, rest: str) -> str | None:
    """Canonical command for `raw` (case-insensitive, aliases allowed) or None."""
    upper = raw.strip().upper()
    if upper in COMMANDS:
        return upper
    alias = COMMAND_ALIASES.get(upper)
    # `rm -rf x` / `cp -r a b` are shell commands, not plan commands.
    if alias and not rest.lstrip().startswith("-"):
        return alias
    return None


def _parse_instruction(lines: list[str], i: int) -> tuple[Operation, int]:
    line = lines[i].strip()
    match = re.match(r"^([A-Za-z_]+):?(?:\s+(.*))?$", line)
    raw_cmd = (match.group(1) if match else line.split()[0]).strip()
    rest = (match.group(2) or "").strip() if match else ""

    command = _resolve_command(raw_cmd, rest) if match else None
    if command is None:
        cmd_upper = raw_cmd.upper()
        if cmd_upper in COMMAND_ALIASES:
            hint = f" Did you mean '{COMMAND_ALIASES[cmd_upper]}'?"
        elif raw_cmd.lower() in _SHELL_WORDS:
            hint = f" Shell commands must be prefixed with RUN. Did you mean 'RUN {line}'?"
        else:
            matches = difflib.get_close_matches(cmd_upper, sorted(COMMANDS), n=1, cutoff=0.6)
            hint = f" Did you mean '{matches[0]}'?" if matches else ""
            if not matches:
                hint = " If this is commentary, put it outside the code_exec block."
        raise OpError(f"ERR|UNKNOWN_COMMAND|{raw_cmd} - Unsupported command.{hint}")

    if command == "COMMIT":
        raise OpError(
            "ERR|COMMIT_REMOVED|COMMIT is no longer a command. "
            "Use: RUN git add <files> && git commit -m '<message>'"
        )

    i += 1

    if not rest:
        raise ValueError(f"{command} requires an argument")

    if command not in {"RUN", "COMMIT"}:
        # Strip a trailing inline `# comment` some models add after a path/argument.
        # RUN/COMMIT are exempt since their whole argument is free text (a shell
        # command or commit message) that may legitimately contain '#'.
        m_comment = re.search(r"\s+#.*$", rest)
        if m_comment and m_comment.start() > 0:
            trimmed = rest[: m_comment.start()].rstrip()
            if trimmed:
                _warn(f"line {i}: ignored trailing comment on a {command} line")
                rest = trimmed

    if command in {"RUN", "COMMIT"}:
        return Operation(command, (_unwrap(rest),)), i

    if command == "SSH":
        if " -- " not in rest:
            raise ValueError("SSH requires '<host> [--sudo] -- <command>'")
        prefix, raw_cmd = rest.split(" -- ", 1)
        tokens = prefix.split()
        if not tokens:
            raise ValueError("SSH requires a target host before '--'")
        elevated = "--sudo" in tokens[1:]
        extra_flags = [tok for tok in tokens[1:] if tok != "--sudo"]
        if extra_flags:
            raise ValueError(f"Unsupported SSH option(s): {' '.join(extra_flags)}")
        host = tokens[0].strip()
        cmd = _unwrap(raw_cmd)
        if not host or not cmd:
            raise ValueError("SSH requires both host and command")
        if any(ch in cmd for ch in ("\n", "\r", "\x00")):
            raise ValueError("SSH command cannot contain newlines or NUL bytes")
        return Operation("SSH", (host, elevated, cmd)), i

    if command in {"MOVE", "COPY", "RENAME"}:
        pair = _ARROW.match(rest) or re.match(r"^(\S.*?)\s+to\s+(\S.*)$", rest, re.IGNORECASE)
        if not pair:
            raise ValueError(f"{command} requires 'source -> destination'")
        return Operation(command, (_path(pair[1], for_existing=True), _path(pair[2], for_existing=False))), i

    if command == "CHMOD":
        parts = rest.rsplit(None, 1)
        if len(parts) != 2:
            raise ValueError("CHMOD requires 'path mode' (e.g. CHMOD run.sh +x or 755)")
        return Operation("CHMOD", (_path(parts[0], for_existing=True), parts[1].strip())), i
    if command == "EDIT_RANGE":
        parts = rest.rsplit(None, 1)
        if len(parts) != 2 or not re.fullmatch(r"\d+-\d+", parts[1]):
            raise ValueError("EDIT_RANGE requires 'path start-end' (inclusive, 1-based line numbers)")
        start_s, end_s = parts[1].split("-", 1)
        start, end = int(start_s), int(end_s)
        if start < 1 or end < start:
            raise ValueError("EDIT_RANGE line range must be positive and start <= end")
        path = _path(parts[0], for_existing=True)
        i, expected_inline = expect_keyword(lines, i, "EXPECT", command)
        expected, i = read_block(lines, i, inline_started=expected_inline)
        i, replacement_inline = expect_keyword(lines, i, "REPLACE", command)
        replacement, i = read_block(lines, i, inline_started=replacement_inline)
        return Operation(command, (path, str(start), str(end)), expected, replacement), i
    if command == "REPLACE_SYMBOL":
        opener = _OPEN_SUFFIX.match(rest)
        inline = bool(opener and opener.group(1))
        target = (opener.group(1) if inline else rest).strip()
        parts = target.split(None, 1)
        if len(parts) == 1:
            parts = target.split(":", 1)
        if len(parts) != 2 or not parts[1].strip(": "):
            raise ValueError("REPLACE_SYMBOL requires 'path:Symbol' (e.g. src/app.py:Store.total)")
        path = _path(parts[0].rstrip(":"), for_existing=True)
        content, i = read_block(lines, i, inline_started=inline)
        return Operation(command, (path, parts[1].strip(": ")), content), i
    if command == "FETCH":
        # Supports:
        #   FETCH path
        #   FETCH path:10-50 or FETCH path 10-50
        #   FETCH path:function_name or FETCH path function_name
        #   FETCH path:Class.method
        parts = rest.split(None, 1)
        if len(parts) == 2:
            target_arg = parts[1].strip()
            # If second part is 'from path' style or a target specifier
            if parts[0].lower() in {"function", "func", "def", "class"}:
                # e.g., FETCH func my_func: path
                target_arg = parts[1].strip()
                p_arg = _path(parts[0], for_existing=True)
            else:
                p_arg = _path(parts[0].rstrip(":"), for_existing=True)
                r_arg = target_arg
        elif ":" in parts[0]:
            p_cand, r_cand = parts[0].rsplit(":", 1)
            p_arg = _path(p_cand, for_existing=True)
            r_arg = r_cand.strip()
        else:
            p_arg = _path(rest.rstrip(":"), for_existing=True)
            r_arg = ""
        return Operation("FETCH", (p_arg, r_arg) if r_arg else (p_arg,)), i
    if command == "DELETE":
        return Operation(command, (_path(rest.rstrip(":"), for_existing=True),)), i
    if command in {"MKDIR", "TOUCH"}:
        return Operation(command, (_path(rest.rstrip(":"), for_existing=False),)), i

    # Commands that carry a content block. The opener may trail the path: `CREATE a.py <<<`.
    inline_block = False
    opener = _OPEN_SUFFIX.match(rest)
    if opener and opener.group(1):
        rest = opener.group(1)
        inline_block = True

    raw_target = rest.rstrip(":").strip()
    if command in {"CREATE", "APPEND", "PREPEND", "PATCH"}:
        is_quoted = (
            len(raw_target) >= 2
            and raw_target[0] == raw_target[-1]
            and raw_target[0] in "\"'`"
        )
        if not is_quoted and re.search(r"\s", raw_target):
            raise ValueError(
                f"{command} expects a single file path (quote paths with spaces): {raw_target!r}"
            )
        has_opener = inline_block
        if not has_opener:
            j = i
            while j < len(lines) and (not lines[j].strip() or lines[j].strip().startswith("#")):
                j += 1
            has_opener = j < len(lines) and bool(_OPEN_LINE.match(lines[j].strip()))
        has_eof = any(ln.strip() == "END_OF_FILE" for ln in lines[i:])
        if not has_opener and not has_eof:
            raise ValueError(f"{command} requires a <<< ... >>> block or END_OF_FILE")

    for_exist = command != "CREATE"
    path = _path(raw_target, for_existing=for_exist)

    if command in {"CREATE", "APPEND", "PREPEND", "PATCH"}:
        content, i = read_block(lines, i, inline_started=inline_block)
        return Operation(command, (path,), content), i

    # EDIT / REPLACE_ALL (search, replace) and INSERT_BEFORE / INSERT_AFTER (marker, content)
    first, second, i = _read_pair(lines, i, command)
    return Operation(command, (path,), first, second), i


def _sanitize_operation(op: Operation, lineno: int, warn: Callable[[str], None]) -> Operation:
    if op.command in {"RUN", "COMMIT"}:
        cmd_text = op.args[0]
        cleaned, n = _sanitize_file_glitches(cmd_text, "command.sh")
        if n:
            warn(f"line {lineno}: sanitized {n} escaped symbol(s) in {op.command} argument")
            return Operation(op.command, (cleaned,), source_line=op.source_line)
        return op

    if op.command == "SSH" and len(op.args) >= 3:
        host, elevated, cmd_text = op.args[0], bool(op.args[1]), str(op.args[2])
        cleaned, n = _sanitize_file_glitches(cmd_text, "command.sh")
        if n:
            warn(f"line {lineno}: sanitized {n} escaped symbol(s) in SSH argument")
            return Operation("SSH", (host, elevated, cleaned), source_line=op.source_line)
        return op

    if op.args:
        path = op.args[0]
        cleaned_data, n1 = _sanitize_file_glitches(op.data, path) if op.data else (op.data, 0)
        cleaned_extra, n2 = _sanitize_file_glitches(op.extra, path) if op.extra else (op.extra, 0)
        if n1 or n2:
            warn(f"line {lineno}: sanitized {n1 + n2} escaped symbol(s) in {op.command} {path}")
            return Operation(op.command, op.args, cleaned_data, cleaned_extra, source_line=op.source_line)
    return op


def _parse_text(text: str, warn: Callable[[str], None]) -> list[Operation]:
    lines = text.split("\n")
    operations: list[Operation] = []
    leading_skipped = 0
    i = 0

    while i < len(lines):
        line = lines[i].strip()

        if not line or line.startswith(("```", "~~~")) or line.startswith("#"):
            i += 1
            continue

        lineno = i + 1

        # Commentary before the first command, or after the last one, is skipped (and
        # reported) instead of being misread as a command. Checked proactively (not just
        # on a parse failure below) because RUN/COMMIT take free text and always succeed
        # to parse, so a stray trailing sentence would otherwise become a real operation.
        if _is_prose(line):
            if not operations:
                leading_skipped += 1
                i += 1
                continue
            if not _has_later_command(lines, i + 1):
                warn(f"ignored trailing text after the plan (from line {lineno})")
                break

        # If a bare SEARCH/MARKER block appears after an EDIT/INSERT operation,
        # attach it to the preceding operation instead of failing as an unknown command.
        if operations and operations[-1].command in _PAIR_COMMANDS:
            last_cmd = operations[-1].command
            kw = "MARKER" if last_cmd.startswith("INSERT") else "SEARCH"
            if _DIFF_OPEN.match(line) or re.match(rf"^{kw}\s*:?\s*(<{{1,5}})?\s*$", line, re.IGNORECASE):
                try:
                    first, second, i = _read_pair(lines, i, last_cmd)
                    op_bare = _sanitize_operation(
                        Operation(last_cmd, operations[-1].args, first, second, source_line=lineno),
                        lineno,
                        warn,
                    )
                    operations.append(op_bare)
                    continue
                except ValueError as exc:
                    raise ValueError(f"line {lineno}: {exc}") from None

        try:
            operation, i = _parse_instruction(lines, i)
        except OpError as exc:
            # Commentary after the last command is skipped; mid-plan surprises still fail.
            if operations and _is_prose(line) and not _has_later_command(lines, i + 1):
                warn(f"ignored trailing text after the plan (from line {lineno})")
                break
            raise OpError(f"line {lineno}: {exc}") from None
        except ValueError as exc:
            raise ValueError(f"line {lineno}: {exc}") from None
        operation.source_line = lineno
        operation = _sanitize_operation(operation, lineno, warn)
        operations.append(operation)

        # Several SEARCH/REPLACE (or MARKER/CONTENT) pairs under one command become
        # separate operations on the same path.
        if operation.command in _PAIR_COMMANDS:
            extra = 0
            while True:
                try:
                    nxt = _peek_pair(lines, i, operation.command)
                except ValueError as exc:
                    raise ValueError(f"line {lineno}: {exc}") from None
                if nxt is None:
                    break
                first, second, i = nxt
                child = Operation(operation.command, operation.args, first, second, source_line=lineno)
                child = _sanitize_operation(child, lineno, warn)
                operations.append(child)
                extra += 1
            if extra:
                warn(
                    f"line {lineno}: {extra + 1} blocks under one {operation.command} "
                    f"applied as {extra + 1} separate operations"
                )

    if leading_skipped:
        warn(f"ignored {leading_skipped} line(s) of text before the plan")
    return operations


def parse_operations(text: str) -> list[Operation]:
    return _parse_text(_normalize(text), _warn)
