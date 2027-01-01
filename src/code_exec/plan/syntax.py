"""
src/code_exec/plan/syntax.py - Command names, block markers and parser warnings.
"""
from __future__ import annotations

import re
import sys


COMMAND_ALIASES = {
    "UPDATE": "EDIT",
    "MODIFY": "EDIT",
    "CHANGE": "EDIT",
    "WRITE": "CREATE",
    "NEW": "CREATE",
    "ADD": "CREATE",
    "REMOVE": "DELETE",
    "RM": "DELETE",
    "DEL": "DELETE",
    "MV": "MOVE",
    "CP": "COPY",
    "APPEND_LINE": "APPEND",
    "PREPEND_LINE": "PREPEND",
    "RUN_COMMAND": "RUN",
    "EXEC": "RUN",
    "EXECUTE": "RUN",
    "SSH_EXEC": "SSH",
    "READ": "FETCH",
    "READ_FILE": "FETCH",
    "FETCH_FILE": "FETCH",
    "FETCH_FUNCTION": "FETCH",
    "FETCH_FUNC": "FETCH",
    "FETCH_DEF": "FETCH",
    "FETCH_CLASS": "FETCH",
    "GET": "FETCH",
}


# Print tolerance warnings (through code_exec_ui when available). Tests turn this off.
PRINT_WARNINGS = True


# Everything the parser tolerated ("restored escaped delimiters", "ignored prose", ...).
# Read and clear it with take_warnings().
WARNINGS: list[str] = []


_PRINTED: set[str] = set()


def _warn(message: str) -> None:
    if message not in WARNINGS:
        WARNINGS.append(message)
    if PRINT_WARNINGS and message not in _PRINTED:
        _PRINTED.add(message)
        try:
            from code_exec.ui.terminal import ui

            ui.warn(message)
        except Exception:  # noqa: BLE001 - UI is optional
            print(f"  ▲ {message}", file=sys.stderr)


def take_warnings() -> list[str]:
    """Return and clear the tolerance warnings collected since the last call."""
    out = WARNINGS[:]
    WARNINGS.clear()
    return out


# --------------------------------------------------------------------------- #
# Block delimiters
#
# Two block styles are accepted:
#
# 1. Keyword style (canonical)
#        EDIT path
#        SEARCH <<<        ...        >>>
#        REPLACE <<<       ...        >>>
#    Chats and markdown renderers often eat or shorten the brackets, so an
#    opener may be 1-5 `<` and a closer 2-5 `>`. A lone `>` is deliberately NOT
#    a closer: it is very common on its own line in JSX/HTML
#    (`<div\n  className="x"\n>`), so accepting it would truncate blocks.
#
# 2. Conflict-marker style (git / aider), no SEARCH/REPLACE keywords
#        EDIT path
#        <<     (2-5 `<`, or <<<<<<< SEARCH)
#        old text
#        ==     (2-5 `=`)
#        new text
#        >>     (2-5 `>`, or >>>>>>> REPLACE)
#
# Either style can be repeated under one command to express several edits.
# --------------------------------------------------------------------------- #
_OPEN_LINE = re.compile(r"^<{1,5}$")          # opener on its own line


_OPEN_SUFFIX = re.compile(r"^(.*?)\s*<{1,5}$")  # opener at the end of a command line


_NEST_OPEN = re.compile(r"^<{3,5}$")          # nested block inside content


_CLOSE_STRICT = re.compile(r"^>{2,5}$")


_DIFF_OPEN = re.compile(r"^(?:(?:SEARCH|MARKER)\s*:?\s*)?<{2,}\s*(?:SEARCH|ORIGINAL|OLD|MARKER)?\s*:?\s*$", re.IGNORECASE)


_DIFF_SEP = re.compile(r"^={2,}\s*$")


_DIFF_CLOSE = re.compile(r"^>{2,}\s*(?:REPLACE|UPDATED|NEW|CONTENT)?\s*:?\s*$", re.IGNORECASE)


_ARROW = re.compile(r"^(.+?)\s*(?:-+>|=+>|→|➜)\s*(.+)$")


_PAIR_COMMANDS = {"EDIT", "REPLACE_ALL", "INSERT_BEFORE", "INSERT_AFTER"}


_BLOCK_KEYWORDS = {"SEARCH", "EXPECT", "REPLACE", "MARKER", "CONTENT", "END_OF_FILE"}


_SHELL_WORDS = {
    "npm", "npx", "pnpm", "yarn", "pytest", "python", "python3", "pip", "pip3", "uv", "cargo", "go",
    "ruff", "black", "git", "node", "make", "bash", "sh", "cd", "ls", "cat", "echo",
}


_PROSE_STOPWORDS = {
    "the", "a", "an", "this", "that", "these", "those", "after", "before", "manually",
    "please", "now", "should", "would", "will", "then", "once", "when", "and", "with",
    "to", "for", "of", "in", "on", "it", "we", "you", "i", "so", "still", "also",
}


_ZERO_WIDTH = dict.fromkeys(map(ord, "\u200b\u200c\u200d\u2060\ufeff"))


_THINK_TAG = re.compile(r"(?ims)^[ \t]*<(think(?:ing)?)>.*?</\1>[ \t]*\n?")
