"""
src/code_exec/core/errors.py - Builds the retry prompts copied to the clipboard when something fails.
"""
from __future__ import annotations

import re
import traceback
from pathlib import Path
from code_exec.ui.terminal import ui
from code_exec.core.types import COMMANDS, CommandFailed, OpError
from code_exec.core.host import _project_root, set_clipboard


# ============================================================
# Session-level error history — tracks (file, error_code) → failure count
# so repeated failures on the same file trigger full file attachment.
# ============================================================
_error_history: dict[tuple[str, str], int] = {}


# Above either limit a file is never pasted whole into a retry prompt: web chats
# truncate long replies and the retry then fails again.
MAX_ATTACH_LINES = 300


MAX_ATTACH_CHARS = 12000


def _excerpt_section(path: str, raw: str, error: str, attempt: int) -> str:
    """For long files: only the part around the failure, or a request to FETCH it."""
    lines = raw.splitlines()
    head = (f"\n\n---\n### Repeated failure (attempt {attempt}) on a long file\n\n"
            f"`{path}` has {len(lines)} lines, so it is not attached whole. "
            "Keep the next plan small: one short EDIT or EDIT_RANGE per change.\n")
    match = re.search(r"lines (\d+)-(\d+)", error)
    if not match:
        return head + f"FETCH only the function or line range you need from `{path}`.\n"
    start = max(1, int(match.group(1)) - 20)
    end = min(len(lines), int(match.group(2)) + 20, start + 119)
    excerpt = "\n".join(lines[start - 1:end])[:MAX_ATTACH_CHARS]
    fence = "`" * 4
    return head + f"Current lines {start}-{end}:\n\n{fence}\n{excerpt}\n{fence}\n"


# ============================================================
# Main
# ============================================================
def _get_error_guidance(error_msg: str) -> str:
    hints = []
    if "ERR|SEARCH_NOT_FOUND" in error_msg:
        hints.append(
            "- **SEARCH_NOT_FOUND**: The SEARCH block does not exist verbatim in the file.\n"
            "  ✅ **Do**: Copy the real lines from the file content provided in context "
            "(the 'current lines' block, or the `+` lines of a 'Closest candidate' diff, "
            "show what is actually there). "
            "Update your SEARCH block to match those exact lines.\n"
            "  ❌ **Do NOT**: Write the SEARCH block from memory, paraphrase it, "
            "or copy it from a previous version of the file."
        )
    if "ERR|SEARCH_AMBIGUOUS" in error_msg:
        hints.append(
            "- **SEARCH_AMBIGUOUS**: The SEARCH snippet matched in multiple places.\n"
            "  ✅ **Do**: Make your SEARCH block more precise by including unique surrounding context.\n"
            "  ❌ **Do NOT**: Try to guess which match is correct. Read the structured DUPLICATE_MATCH error "
            "details to decide how to proceed safely."
        )
    if "ERR|SEARCH_TOO_BIG" in error_msg:
        hints.append(
            "- **SEARCH_TOO_BIG**: The SEARCH block exceeds the 60-line / 4000-char limit.\n"
            "  ✅ **Do**: Shrink the SEARCH block to a 3–6 line unique anchor. "
            "For large regions, FETCH the current numbered lines and use EDIT_RANGE with exact EXPECT text.\n"
            "  ❌ **Do NOT**: Include entire functions, classes, or components in a SEARCH block."
        )
    if "ERR|SYMBOL_" in error_msg:
        hints.append(
            "- **REPLACE_SYMBOL**: Use `path:Class.method` naming one existing declaration, and send that "
            "whole declaration with the same name. If it cannot be located, use EDIT or EDIT_RANGE."
        )
    if "ERR|ALREADY_APPLIED" in error_msg:
        hints.append(
            "- **ALREADY_APPLIED**: The file already contains the new code. Do not send this edit "
            "again; keep only the changes that are still missing."
        )
    if "ERR|LINE_NUMBERS" in error_msg:
        hints.append("- **LINE_NUMBERS**: Write SEARCH and REPLACE as plain code, without line numbers.")
    if "ERR|PLACEHOLDER" in error_msg:
        hints.append(
            "- **PLACEHOLDER**: REPLACE stands in for code with a comment such as `... existing code ...`. "
            "Write every line, or shrink the edit so that code is not replaced."
        )
    if "ERR|DUPLICATE_LINES" in error_msg:
        hints.append(
            "- **DUPLICATE_LINES**: REPLACE repeats lines that follow SEARCH. "
            "Add those lines to SEARCH, or remove them from REPLACE."
        )
    if "ERR|SYNTAX_ERROR" in error_msg:
        hints.append(
            "- **SYNTAX_ERROR**: The edited Python file would no longer parse. "
            "Check indentation, brackets and quotes in the new code."
        )
    if "ERR|STALE_RANGE" in error_msg:
        hints.append(
            "- **STALE_RANGE**: The numbered lines no longer contain the exact EXPECT text, or "
            "the range is outside the current file. Do not broaden the match or move the edit "
            "automatically. Request the current lines with `FETCH path:start-end`, then rebuild "
            "EDIT_RANGE using the returned line numbers and exact text."
        )
    if "ERR|STALE_FILE" in error_msg:
        hints.append(
            "- **STALE_FILE**: File content changed after validation or preview. "
            "FETCH the current file and rebuild the plan; do not reuse cached positions "
            "or broaden the match to force the old plan through."
        )
    if "ERR|CREATE_EXISTS" in error_msg:
        hints.append(
            "- **CREATE_EXISTS**: The file already exists — CREATE only works for new files.\n"
            "  ✅ **Do**: Use `EDIT <file>` with SEARCH/REPLACE to modify it, "
            "or `REPLACE_ALL <file>` to replace every occurrence of a pattern.\n"
            "  ❌ **Do NOT**: Use CREATE on a file that already exists."
        )
    if "ERR|FILE_NOT_FOUND" in error_msg:
        nearby: list[str] = []
        parent_dir = ""
        m = re.search(r"ERR\|FILE_NOT_FOUND\|([^\s|]+)", error_msg)
        req_file = m.group(1) if m else '?'
        if m:
            try:
                missing_path = Path(req_file)
                parent = (_project_root() / missing_path.parent) if missing_path.parent != Path(".") else _project_root()
                if parent.is_dir():
                    parent_dir = missing_path.parent.as_posix() + "/"
                    candidates = sorted(
                        p.relative_to(_project_root()).as_posix()
                        for p in parent.iterdir()
                        if not p.name.startswith(".")
                    )[:10]
                    if candidates:
                        nearby = candidates
            except Exception:
                pass

        possible_files = "\n".join(f"- {Path(p).name}" for p in nearby) if nearby else "No files found."

        struct_err = (
            "CODE_EXEC_ERROR\n"
            "status: error\n"
            "type: FILE_NOT_FOUND\n"
            "operation: EDIT\n"
            f"requested_file: {req_file}\n\n"
            "The requested file does not exist.\n\n"
            f"Existing parent folder:\n{parent_dir or 'N/A'}\n\n"
            f"Possible files/folders:\n{possible_files}\n\n"
            "Confirm which file should be used.\n"
            "  ✅ **Do**: Verify the exact relative path from the project root.\n"
            "  ❌ **Do NOT**: Guess paths. Only use paths that appear in the file list provided in context."
        )
        hints.append(struct_err)
    if "ERR|CONFLICTING_OPERATIONS" in error_msg:
        hints.append(
            "- **CONFLICTING_OPERATIONS**: The plan has contradictory operations on the same file.\n"
            "  ✅ **Do**: Combine edits sequentially under a single EDIT block, "
            "or order operations so dependencies exist first.\n"
            "  ❌ **Do NOT**: EDIT or APPEND a file after DELETE, or CREATE a file twice."
        )
    if "ERR|MULTIPLE_PLANS" in error_msg:
        hints.append(
            "- **MULTIPLE_PLANS**: More than one `code_exec` block was detected.\n"
            "  ✅ **Do**: Output exactly ONE single `code_exec` block. "
            "Merge all operations into it.\n"
            "  ❌ **Do NOT**: Split operations across multiple code blocks or add a second block "
            "as a 'correction' — combine them into one."
        )
    if "ERR|PLAN_NOT_FOUND" in error_msg:
        hints.append(
            "- **PLAN_NOT_FOUND**: No executable plan block was detected (output may be cut off, "
            "or the block was never opened/closed).\n"
            "  ✅ **Do**: Wrap your plan in a fenced block with ````code_exec` as the language. "
            "Use 4+ backticks if your content itself contains triple backticks.\n"
            "  ❌ **Do NOT**: Place operations outside the fence, or start a block without closing it."
        )
    if "ERR|FORBIDDEN_COMMAND" in error_msg:
        hints.append(
            "- **FORBIDDEN_COMMAND**: The RUN command uses a forbidden or destructive pattern.\n"
            "  ✅ **Do**: Use standard safe runners: `pytest`, `python3 -m unittest`, "
            "`npm test`, `cargo test`, `ruff`, `black`.\n"
            "  ❌ **Do NOT**: Use `rm -rf`, `sudo`, `curl | sh`, or `wget`."
        )
    if "ERR|UNKNOWN_COMMAND" in error_msg:
        hints.append(
            f"- **UNKNOWN_COMMAND**: An unrecognized command was used. "
            f"Supported commands: {', '.join(sorted(COMMANDS))}.\n"
            "  ✅ **Do**: Check the suggested command hint in the error and update your instruction. "
            "Shell commands must be prefixed with `RUN`.\n"
            "  ❌ **Do NOT**: Place prose, comments, or explanations inside the `code_exec` block — "
            "put them outside it."
        )
    if "ERR|FUZZY_SYNTAX_ERROR" in error_msg:
        hints.append(
            "- **FUZZY_SYNTAX_ERROR**: The replacement caused syntax errors or broken bracket balance in the file.\n"
            "  ✅ **Do**: Look at the current file content provided below. Write an exact, verbatim SEARCH block "
            "with balanced opening and closing braces/brackets.\n"
            "  ❌ **Do NOT**: Rely on fuzzy matching for large code blocks. Never omit closing brackets."
        )
    if "ERR|PATCH_FAILED" in error_msg:
        hints.append(
            "- **PATCH_FAILED**: A unified diff hunk could not be applied.\n"
            "  ✅ **Do**: Verify the context lines match current file contents exactly. "
            "Alternatively, switch to `EDIT` with SEARCH/REPLACE instead of PATCH.\n"
            "  ❌ **Do NOT**: Generate a unified diff from memory — always base it on the actual file."
        )
    # Parser syntax errors are ValueErrors rather than ERR| codes. Match their
    # stable message fragments so the copied retry prompt can explain the
    # exact syntax expected instead of falling back to generic advice.
    parser_hints = []
    if "requires SEARCH" in error_msg or "requires MARKER" in error_msg:
        parser_hints.append(
            "- **Missing search/marker block**: EDIT and REPLACE_ALL require SEARCH then REPLACE; "
            "INSERT_BEFORE and INSERT_AFTER require MARKER then CONTENT. Put each keyword on its "
            "own line and close each block with `>>>`, or use the `<<<< / ==== / >>>>` style."
        )
    if "requires EXPECT" in error_msg:
        parser_hints.append(
            "- **EDIT_RANGE block syntax**: After `EDIT_RANGE path start-end`, provide an `EXPECT` "
            "block containing the exact current text for those inclusive 1-based lines, followed "
            "by a `REPLACE` block. Use a recent FETCH for both the line numbers and expected text."
        )
    if "requires REPLACE" in error_msg or "requires CONTENT" in error_msg:
        parser_hints.append(
            "- **Missing replacement/content block**: After the first closed SEARCH or MARKER block, "
            "include the matching REPLACE or CONTENT block. Do not mix keyword blocks with `====` "
            "conflict-marker blocks."
        )
    if any(fragment in error_msg for fragment in ("Missing >>>", "missing >>>>", "missing ====")):
        parser_hints.append(
            "- **Unclosed block**: Close every `<<<` block with a line containing `>>>`. For "
            "conflict-marker style, use `<<<<`, `====`, and `>>>>` in that order. Check the "
            "reported line number and keep code content between the delimiters."
        )
    if "requires 'source -> destination'" in error_msg:
        parser_hints.append(
            "- **MOVE/COPY/RENAME syntax**: Use `MOVE source -> destination` (likewise COPY or RENAME) "
            "with both paths on the command line."
        )
    if "CHMOD requires 'path mode'" in error_msg:
        parser_hints.append(
            "- **CHMOD syntax**: Include both the relative path and mode, for example "
            "`CHMOD scripts/run.sh +x`."
        )
    if "requires an argument" in error_msg:
        parser_hints.append(
            "- **Missing command argument**: Add the required path or value after the command. "
            "For example, use `DELETE path/to/file` or `MKDIR path/to/folder`."
        )
    if parser_hints:
        hints.extend(parser_hints)
        hints.append(
            "- **Before retrying**: Correct only the reported syntax issue, preserve the intended "
            "operation, and do not invent file contents or paths. The parser's line number and "
            "error text are the source of truth."
        )
    if not hints:
        hints.append(
            "- Review the error details above and fix the problematic command or target block. "
            "Use its reported line number; do not guess file contents or paths."
        )
    return "\n\n".join(hints)


def _extract_operation_context(error_msg: str) -> str:
    """Extract the failing operation description from the error message for the retry prompt."""
    # Look for "Operation N (COMMAND path):" pattern
    m = re.search(r"Operation\s+(\d+)\s+\(([^)]+)\)", error_msg)
    if m:
        return f"The failing operation was **Operation {m.group(1)}** (`{m.group(2)}`)."
    return ""


def _extract_candidate_diff(error_msg: str) -> str:
    """Pull the closest-candidate diff block out of the error message if present."""
    # The diff is injected by _find_closest_match between dashed lines
    m = re.search(
        r"(Closest candidate found at lines .+?)\n-{40,}\n(.+?)\n-{40,}",
        error_msg,
        re.DOTALL,
    )
    if m:
        header = m.group(1).strip()
        diff_body = m.group(2).strip()
        return (
            f"\n\n### File content at the closest match ({header}):\n"
            "```diff\n"
            f"{diff_body}\n"
            "```\n"
            "> Lines starting with `+` are the **actual current file content**. "
            "Your SEARCH block must match those lines exactly."
        )
    return ""


def _recovery_guidance(state: str) -> str:
    messages = {
        "no_changes": "No changes applied by journaled file operations. Correct the error and rebuild the full intended plan using current context.",
        "rolled_back": "Complete rollback. Earlier file operations were reverted. Correct the error and rebuild the full intended plan, including the reverted operations.",
        "retained": "Changes retained. FETCH current content and resume only unfinished work; do not repeat file operations whose changes remain. Use code-exec undo to revert journaled file changes if needed.",
        "incomplete_rollback": "Incomplete rollback. Recover the files using the retained backup information before another executable plan. Inspect current context; do not assume earlier operations remain or were reverted.",
        "unknown": "Recovery outcome unknown. FETCH current content and establish which changes remain before emitting another executable plan.",
    }
    return messages[state] + " Command side effects are not automatically reversed."


def describe_exception(exc: BaseException) -> str:
    """Exception text for the AI prompt; unexpected errors also carry their type and traceback."""
    if isinstance(exc, KeyboardInterrupt):
        return str(exc) or "Execution interrupted by user."
    if isinstance(exc, (OpError, CommandFailed)):
        return str(exc)
    # File names only: full paths would leak the user's home directory into the AI chat.
    frames = traceback.extract_tb(exc.__traceback__)[-6:]
    trace = "\n".join(
        f"  {Path(f.filename).name}:{f.lineno} in {f.name}: {f.line}" for f in frames
    )
    return f"{type(exc).__name__}: {exc}\nTraceback (most recent call last):\n{trace}"


def copy_error_to_clipboard(error_msg: str, *, recovery_state: str = "unknown", recovery_details: str = "") -> None:
    clean_err = error_msg.strip()
    guidance = _get_error_guidance(clean_err)
    fence = chr(96) * 3
    op_context = _extract_operation_context(clean_err)
    candidate_diff = _extract_candidate_diff(clean_err)

    op_section = f"\n{op_context}\n" if op_context else ""

    # ---- Target file resolution & context attachment ----
    file_section = ""
    affected_file: str | None = None
    attempt = 1

    err_code = "UNKNOWN"
    err_code_m = re.search(r"ERR\|(\w+)", clean_err)
    if err_code_m:
        err_code = err_code_m.group(1)

    # 1. Look for Operation N (CMD path)
    op_m = re.search(
        r"Operation\s+\d+\s+\(\s*(?:EDIT|EDIT_RANGE|CREATE|APPEND|PREPEND|INSERT_\w+|REPLACE_ALL|PATCH)\s+([^\s)]+)",
        clean_err,
    )
    if op_m:
        cand = op_m.group(1).split(":")[0].strip()
        if (_project_root() / cand).is_file():
            affected_file = cand

    # 2. Look for ERR|CODE|filepath
    if not affected_file:
        raw_m = re.search(r"ERR\|\w+\|([^\s|]+)", clean_err)
        if raw_m:
            cand = raw_m.group(1).split(":")[0].strip()
            if (_project_root() / cand).is_file():
                affected_file = cand

    # 3. Look for 'in <filepath>'
    if not affected_file:
        in_m = re.search(r"\bin\s+([a-zA-Z0-9_\-./\\]+\.[a-zA-Z0-9_]+)", clean_err)
        if in_m:
            cand = in_m.group(1).strip()
            if (_project_root() / cand).is_file():
                affected_file = cand

    if affected_file:
        key = (affected_file, err_code)
        _error_history[key] = _error_history.get(key, 0) + 1
        attempt = _error_history[key]

    if affected_file and attempt >= 2:
        try:
            file_path = _project_root() / affected_file
            if file_path.is_file():
                raw = file_path.read_text(encoding="utf-8", errors="replace")
                if len(raw.splitlines()) > MAX_ATTACH_LINES or len(raw) > MAX_ATTACH_CHARS:
                    file_section = _excerpt_section(affected_file, raw, clean_err, attempt)
                else:
                    line_count = raw.count("\n") + 1
                    size_kb = round(len(raw.encode()) / 1024, 1)
                    file_section = (
                        f"\n\n---\n"
                        f"### ⚠️ Repeated failure (attempt {attempt}) — full file attached\n\n"
                        f"The SEARCH block in `{affected_file}` has now failed **{attempt} times**. "
                        f"The complete current content of that file is shown below "
                        f"({line_count} lines, {size_kb} KB) so you can read the exact lines "
                        f"before writing any SEARCH block. Do **not** write from memory.\n\n"
                        f"```\n{raw}\n```\n"
                        f"\n> **Do NOT copy lines from the snippet above into a SEARCH block by retyping "
                        f"them.** Select and paste the verbatim lines exactly as they appear.\n"
                    )
                    ui.repeated_error_file_attached(affected_file, attempt, line_count, size_kb)
        except Exception:
            pass

    prompt = (
        "The previous `code_exec` plan failed with the following error:\n\n"
        f"{fence}\n{clean_err}\n{fence}\n"
        f"{op_section}"
        f"{candidate_diff}\n\n"
        "### Recovery outcome:\n\n"
        f"{_recovery_guidance(recovery_state)}\n{recovery_details}\n\n"
        "### Troubleshooting Guidance:\n\n"
        f"{guidance}\n\n"
        "### Instructions for the fix:\n"
        "- Follow the recovery outcome above when deciding which operations to include. Preserve the intended change and use current file content.\n"
        "- You may explain your analysis outside the code block.\n"
        f"- Then output a single revised {fence}code_exec ...{fence} block that corrects the issue."
        f"{file_section}"
    )
    try:
        set_clipboard(prompt)
    except Exception:
        pass


def _trim_output(output: str, head: int = 40, tail: int = 150, max_chars: int = 24000) -> str:
    """Keeps the start and end of long command output so retry prompts stay small."""
    text = output.strip()
    lines = text.splitlines()
    if len(lines) > head + tail:
        omitted = len(lines) - head - tail
        text = "\n".join(lines[:head] + [f"... [{omitted} lines omitted] ..."] + lines[-tail:])
    if len(text) > max_chars:
        # Very long lines: cap by size too, favouring the end where summaries appear.
        keep_head = max_chars // 4
        keep_tail = max_chars - keep_head
        omitted = len(text) - max_chars
        text = f"{text[:keep_head]}\n... [{omitted} characters omitted] ...\n{text[-keep_tail:]}"
    return text


def copy_verification_error_to_clipboard(cmd: str, returncode: int, output: str, modified_files: list[str], *, recovery_details: str = "") -> None:
    """Formats verification failure into a structured AI retry prompt on the clipboard."""
    fence = chr(96) * 3
    file_list = ", ".join(f"`{f}`" for f in modified_files) if modified_files else "the modified files"
    prompt = (
        f"The previous `code_exec` changes were applied, but the verification hook failed.\n\n"
        f"**Command executed:** `{cmd}` (exit code {returncode})\n\n"
        f"**Error Output:**\n"
        f"{fence}\n"
        f"{_trim_output(output)}\n"
        f"{fence}\n\n"
        f"### Recovery outcome:\n\n{_recovery_guidance('retained')}\n{recovery_details}\n\n"
        f"### Instructions for the fix:\n"
        f"- Analyze the compiler, linter, or test failures shown above.\n"
        f"- FETCH current content before editing; the applied file changes remain and no commit was made by this plan.\n"
        f"- Fix only the errors in {file_list}.\n"
        f"- Provide an updated {fence}code_exec ...{fence} plan block with the necessary EDITs."
    )
    try:
        set_clipboard(prompt)
    except Exception:
        pass
