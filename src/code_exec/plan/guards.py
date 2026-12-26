"""
src/code_exec/plan/guards.py - Checks around an edit: refuses damaging ones and repairs or explains
the mistakes that would otherwise cost a retry.
"""
from __future__ import annotations

import ast
import re

from code_exec.core.types import OpError

_DOTS = r"(?:\.{3}|…)"
_SKIPPED = r"(?:existing|rest of|remaining|unchanged|previous)"
# A line that stands in for code the model did not write out.
_PLACEHOLDER = re.compile(
    rf"^\s*(?:"
    rf"(?:#|//|/\*|<!--|\{{/\*)\s*(?:{_DOTS}\s*(?:{_SKIPPED}|rest|same|other)\b.*"
    rf"|.*\b{_SKIPPED}\b.*{_DOTS}.*"
    rf"|(?:existing code|rest of (?:the )?(?:code|file|function|class|method))\b.*(?:unchanged|remains|here|same).*)"
    rf"|{_DOTS}\s*{_SKIPPED}\b.*)$",
    re.IGNORECASE,
)


def reject_placeholders(path: str, doc: str, replacement: str) -> None:
    """`# ... existing code ...` in new code would be written literally over the real code."""
    present = {line.strip() for line in doc.splitlines()}
    for line in replacement.splitlines():
        if _PLACEHOLDER.match(line) and line.strip() not in present:
            raise OpError(
                f"ERR|PLACEHOLDER|{path} - {line.strip()[:80]!r} stands for code that was not written out; "
                "write every line, or use a smaller edit that leaves that code alone"
            )


def _code_lines(text: str) -> list[str]:
    return [line.rstrip() for line in text.splitlines() if line.strip()]


def reject_duplicated_tail(path: str, old_lines: str, replacement: str, following: str) -> None:
    """
    `old_lines` is what is being replaced and `following` is the file text after it.
    New code that ends with lines which already come next would leave them twice.
    """
    old, new, after = _code_lines(old_lines), _code_lines(replacement), _code_lines(following)
    if len(new) <= len(old):
        return
    for size in range(min(len(new), len(after)), 0, -1):
        tail = new[-size:]
        if tail != after[:size] or old[-size:] == tail:
            continue
        # Short closers such as `}` or `)` repeat legitimately.
        if any(len(line.strip()) >= 8 and re.search(r"\w", line) for line in tail):
            raise OpError(
                f"ERR|DUPLICATE_LINES|{path} - the new code ends with {tail[0].strip()[:80]!r}, which already "
                "follows the replaced lines, so it would appear twice; include those lines in SEARCH too"
            )
        return


# `19 | code`, `19|code`, `19: code`, `19<tab>code`
# A space after the separator belongs to it only where that style writes one.
_NUMBERED = re.compile(r"^ *(\d+)(?: [|│] ?|[|│]|: ?|\t)(.*)$")


def strip_line_numbers(path: str, doc: str, search: str, replacement: str) -> tuple[str, str]:
    """
    Removes line numbers copied into SEARCH/REPLACE. Only when SEARCH is not in the file as
    written and every one of its lines carries a consecutive number.
    """
    matches = [_NUMBERED.match(line) for line in search.splitlines()]
    if len(matches) < 2 or not all(matches) or search.replace("\r\n", "\n") in doc.replace("\r\n", "\n"):
        return search, replacement
    first = int(matches[0][1])
    if [int(m[1]) for m in matches] != list(range(first, first + len(matches))):
        return search, replacement

    newline = "\r\n" if "\r\n" in search + replacement else "\n"
    new = [(line, _NUMBERED.match(line)) for line in replacement.splitlines()]
    numbered = [m for line, m in new if m]
    if numbered:
        if any(line.strip() and not m for line, m in new):
            raise OpError(
                f"ERR|LINE_NUMBERS|{path} - only some REPLACE lines start with a line number; "
                "write the new code without line numbers"
            )
        replacement = newline.join(m[2] if m else line for line, m in new)
    return newline.join(m[2] for m in matches), replacement


def reject_already_applied(path: str, doc: str, search: str, replacement: str) -> None:
    """Call when SEARCH was not found: says so if the new code is already in the file."""
    old = [line.strip() for line in search.splitlines() if line.strip()]
    new = [line.strip() for line in replacement.splitlines() if line.strip()]
    size = len(new)
    if not new or (size < 2 and len(new[0]) < 12):
        return  # too little to recognise
    if any(old[i : i + size] == new for i in range(len(old) - size + 1)):
        return  # a deletion: what is left over proves nothing
    have = [(number, line.strip()) for number, line in enumerate(doc.splitlines(), 1) if line.strip()]
    for i in range(len(have) - size + 1):
        if [line for _, line in have[i : i + size]] == new:
            start, end = have[i][0], have[i + size - 1][0]
            raise OpError(
                f"ERR|ALREADY_APPLIED|{path} - the new code is already at lines {start}-{end}, so this "
                f"edit was probably applied before; drop it from the plan, or FETCH {path}:{start}-{end} to check"
            )


def check_python_syntax(fs) -> None:
    """Refuses a plan that turns a Python file which parsed into one which does not."""
    for path, original in getattr(fs, "plan_originals", {}).items():
        if path.suffix != ".py" or not fs.is_file(path):
            continue
        current = fs.read(path)
        if current == original:
            continue
        try:
            ast.parse(original.lstrip("\ufeff"))
        except (SyntaxError, ValueError):
            continue  # already broken, so the plan may be repairing it
        try:
            ast.parse(current.lstrip("\ufeff"))
        except (SyntaxError, ValueError) as exc:
            raise OpError(
                f"ERR|SYNTAX_ERROR|{path.name} - the edit would break Python syntax at line "
                f"{getattr(exc, 'lineno', '?')}: {getattr(exc, 'msg', exc)}"
            ) from None
