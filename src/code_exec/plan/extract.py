"""
src/code_exec/plan/extract.py - Finds the plan inside an AI reply.
"""
from __future__ import annotations

import difflib
import re
from code_exec.core.types import COMMANDS, OpError
from code_exec.plan.syntax import COMMAND_ALIASES, _BLOCK_KEYWORDS, _CLOSE_STRICT, _NEST_OPEN, _PROSE_STOPWORDS, _SHELL_WORDS, _warn
from code_exec.plan.sanitize import _first_token, _is_strict_command, _normalize






def _is_prose(line: str) -> bool:
    """
    True for commentary that can safely be skipped at the edges of a plan.
    Anything that could be a (mistyped) command, shell command or structural marker is
    NOT prose, so real mistakes still produce an error instead of vanishing silently.
    """
    s = line.strip()
    if s.startswith(("<", "=", ">")):
        return False
    tok = _first_token(s)
    if not tok:
        return True
    up = tok.upper()
    if up in _BLOCK_KEYWORDS or tok.lower() in _SHELL_WORDS:
        return False
    if up in COMMANDS or up in COMMAND_ALIASES:
        # "Create a new file called foo" is a sentence; "Create src/a.py <<<" is a command.
        words = s.split()
        pathlike = "/" in s or "\\" in s or "->" in s or s.endswith("<")
        if pathlike or len(words) < 4:
            return False
        if tok.istitle():
            return True
        if tok.islower():
            # A lowercase command word leading free text is genuinely ambiguous: RUN and
            # COMMIT accept arbitrary text and always "succeed" to parse, so a stray
            # sentence like "run the tests manually after this lands" would otherwise
            # become a real (and possibly executed) operation. Only call it prose when it
            # also reads like English, not a shell command.
            rest_words = {w.strip(".,:;!?").lower() for w in words[1:]}
            return bool(rest_words & _PROSE_STOPWORDS)
        return False
    if difflib.get_close_matches(up, sorted(COMMANDS), n=1, cutoff=0.8):
        return False  # probably a typo of a command
    return True


def _has_later_command(lines: list[str], start: int) -> bool:
    return any(_is_strict_command(ln) for ln in lines[start:])


def _is_code_exec_fence(info: str) -> bool:
    """Accept `code_exec`, `code-exec`, `code exec`, `CODE_EXEC`, `code_exec plan`, `code_exec:` ..."""
    return re.sub(r"[^a-z]", "", info.lower()).startswith("codeexec")


def _parses_cleanly(text: str) -> bool:
    from code_exec.plan.parser import _parse_text

    try:
        return bool(_parse_text(text, lambda _msg: None))
    except (OpError, ValueError):
        return False


def _find_plan_start(lines: list[str]) -> int | None:
    """Index of the first line of an unfenced plan (skipping leading prose), or None."""
    first: int | None = None
    for idx, raw in enumerate(lines):
        s = raw.strip()
        if not s or s.startswith("#"):
            continue
        if first is None:
            first = idx
        if _is_strict_command(s):
            # A plan must start the reply; after leading prose it must also parse cleanly,
            # so a sentence like "RUN the tests now" can never be mistaken for a plan.
            # RUN/COMMIT take free text, so they are only trusted as the very first line.
            # Block-content commands (CREATE, APPEND, PREPEND, PATCH) must always parse
            # cleanly so SQL snippets like "CREATE TEMP TABLE ..." are never treated as plans.
            cmd_tok = s.split()[0].rstrip(":")
            free_text = cmd_tok in {"RUN", "COMMIT", "EXEC", "EXECUTE", "RUN_COMMAND"}
            block_cmd = cmd_tok in {"CREATE", "APPEND", "PREPEND", "PATCH"}
            if (
                idx == first
                and not (free_text and len(lines) > idx + 1 and _is_prose(lines[idx]))
                and (not block_cmd or _parses_cleanly("\n".join(lines[idx:])))
            ) or (
                idx != first and not free_text and _parses_cleanly("\n".join(lines[idx:]))
            ):
                return idx
    return None


def extract_plan(text: str) -> str:
    """
    Extract the executable code_exec plan block from an AI response.
    Ignores conversational explanations, Markdown prose, and unrelated code blocks.
    """
    import code_exec.plan.parser as code_exec_parser

    sanitized = _normalize(text)
    lines = sanitized.split("\n")

    plans: list[str] = []
    unclosed: list[str] = []

    def keep_unclosed(block: str, what: str) -> None:
        # Forgot the closing fence, but every operation is complete: accept it.
        cleaned_block = block.rstrip("`~ \t\n")
        if _parses_cleanly(block):
            _warn(f"closing marker missing for {what}; plan is complete, applying it")
            plans.append(block)
        elif _parses_cleanly(cleaned_block):
            _warn(f"closing marker missing for {what}; plan is complete, applying it")
            plans.append(cleaned_block)
        else:
            unclosed.append(f"unclosed {what}")

    i = 0
    while i < len(lines):
        line = lines[i]
        stripped = line.strip()

        # Format 2: CODE_EXEC_PLAN ... END_CODE_EXEC_PLAN
        if stripped.upper().replace(" ", "_") == "CODE_EXEC_PLAN":
            i += 1
            block_lines = []
            found_end = False
            while i < len(lines):
                curr_stripped = lines[i].strip().upper().replace(" ", "_")
                if curr_stripped == "END_CODE_EXEC_PLAN":
                    found_end = True
                    i += 1
                    break
                if curr_stripped == "CODE_EXEC_PLAN" and _parses_cleanly("\n".join(block_lines)):
                    found_end = True
                    break
                block_lines.append(lines[i])
                i += 1
            block = "\n".join(block_lines)
            if found_end:
                plans.append(block)
            else:
                keep_unclosed(block, "CODE_EXEC_PLAN block")
            continue

        # Format 1: Code fences (``` or ~~~)
        fence_match = re.match(r"^[ \t]*(`{3,}|~{3,})(.*)$", line)
        if fence_match:
            fence_chars = fence_match.group(1)
            fence_char = fence_chars[0]
            fence_len = len(fence_chars)
            is_code_exec = _is_code_exec_fence(fence_match.group(2).strip())

            i += 1
            block_lines = []
            found_end = False
            content_depth = 0

            while i < len(lines):
                curr = lines[i]
                curr_stripped = curr.strip()

                if is_code_exec:
                    if _NEST_OPEN.match(curr_stripped):
                        content_depth += 1
                    elif _CLOSE_STRICT.match(curr_stripped):
                        if content_depth > 0:
                            content_depth -= 1

                if content_depth == 0:
                    close_match = re.match(r"^[ \t]*(`{3,}|~{3,})([a-zA-Z0-9_-]*)[ \t]*$", curr)
                    if close_match:
                        c_chars = close_match.group(1)
                        c_tag = close_match.group(2).strip()
                        c_len = len(c_chars)
                        if c_chars[0] == fence_char:
                            # 1. New code_exec block starting immediately without preceding closer:
                            if is_code_exec and _is_code_exec_fence(c_tag):
                                if _parses_cleanly("\n".join(block_lines)) and _has_later_command(lines, i + 1):
                                    found_end = True
                                    # Do not advance i; outer loop will process this new fence
                                    break

                            # 2. Closer: matching fence length, or relaxed fence length (e.g. 4-backtick open, 3-backtick close)
                            if c_len >= fence_len or c_len >= 3:
                                if not is_code_exec or _parses_cleanly("\n".join(block_lines)):
                                    found_end = True
                                    i += 1
                                    break

                if is_code_exec:
                    block_lines.append(curr)
                i += 1

            if is_code_exec:
                block = "\n".join(block_lines)
                if found_end:
                    plans.append(block)
                else:
                    keep_unclosed(block, "code_exec block")
            continue

        i += 1

    if unclosed:
        if not code_exec_parser.MERGE_MULTIPLE_PLANS:
            if len(plans) == 0:
                raise OpError(f"ERR|PLAN_NOT_FOUND|{unclosed[0]}")
            raise OpError(f"ERR|MULTIPLE_PLANS|{len(plans) + len(unclosed)}")
        else:
            if len(plans) == 0:
                raise OpError(f"ERR|PLAN_NOT_FOUND|{unclosed[0]}")
            _warn(f"{len(unclosed)} incomplete block(s) skipped; merged {len(plans)} complete plan block(s)")

    if len(plans) == 1:
        return plans[0]

    if len(plans) > 1:
        if code_exec_parser.MERGE_MULTIPLE_PLANS:
            _warn(f"{len(plans)} plan blocks found; merged in order (prefer a single block)")
            return "\n\n".join(p.strip() for p in plans if p.strip())
        raise OpError(f"ERR|MULTIPLE_PLANS|{len(plans)}")

    # Format 3: unfenced plan (optionally wrapped in a plain fence, optionally after some prose)
    trimmed = sanitized.strip()
    candidate = trimmed

    m_wrap = re.match(r"^(`{3,}|~{3,})(?:[a-zA-Z0-9_-]*)\n(.*)\n\1$", trimmed, re.DOTALL)
    if m_wrap:
        candidate = m_wrap.group(2).strip()

    cand_lines = candidate.split("\n")
    start = _find_plan_start(cand_lines)
    if start is not None:
        if start > 0:
            _warn(f"ignored {start} line(s) of text before the plan")
        return "\n".join(cand_lines[start:])
    if code_exec_parser.NO_PLAN_IS_ERROR:
        raise OpError("ERR|PLAN_NOT_FOUND")
    return ""


def has_plan(text: str) -> bool:
    """True if the reply contains a plan (used to skip the run silently when it does not)."""
    try:
        return bool(extract_plan(text).strip())
    except OpError:
        return True  # a plan was attempted but is broken: let the caller report the error
