"""
src/code_exec/plan/symbols.py - Finds a function, method or class by name, for REPLACE_SYMBOL and FETCH.

Python is read with its own parser. Brace languages are read by blanking comments and strings
and matching braces; Ruby by the `end` at the declaration's indentation. When the end of a
declaration is not certain, it is not reported.
"""
from __future__ import annotations

import ast
import re
import textwrap
from dataclasses import dataclass

from code_exec.core.types import OpError

_JS = (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs")
_BRACE = _JS + (
    ".java", ".c", ".h", ".cpp", ".cc", ".cxx", ".hpp", ".cs", ".go", ".rs",
    ".swift", ".kt", ".kts", ".php", ".scala", ".dart",
)
_KEYWORD_ONLY = (".go", ".rs", ".swift", ".kt", ".kts", ".scala", ".php")
_MARKUP = (".html", ".htm", ".vue", ".svelte")  # only what is inside their <script> blocks
SUPPORTED = (".py", ".pyi", ".rb") + _BRACE + _MARKUP
# A comment comes first in the pattern, so a `<script>` written inside one is not read.
_SCRIPT = re.compile(r"<!--.*?-->|<script\b([^>]*)>(.*?)</script\s*>", re.DOTALL | re.IGNORECASE)
_SCRIPT_TYPE = re.compile(r"""\btype\s*=\s*["']?([^"'\s>]+)""", re.IGNORECASE)

_CONTAINER = r"(?:class|struct|interface|enum|trait|protocol|object|namespace|module|record|extension|impl|union|mod)"
_KEYWORD = rf"(?:function\*?|fun|func|fn|def|type|{_CONTAINER[3:-1]})"
_NOT_A_TYPE = {"return", "if", "else", "while", "for", "switch", "new", "await", "throw", "case", "do", "yield"}
_ANNOTATION = re.compile(r"^\s*(?:@[\w.]+|#\[|\[[A-Z][\w.]*[\](]|template\s*<)")


@dataclass
class Symbol:
    start: int  # first line, 0-based, annotations included
    decl: int  # line of the declaration itself
    end: int  # last line, inclusive
    name: str  # qualified with its containers: `Store.total`


def _suffix(path: str) -> str:
    dot = path.rfind(".")
    return path[dot:].lower() if dot >= 0 else ""


# --------------------------------------------------------------------------- #
# Brace languages
# --------------------------------------------------------------------------- #

def _mask(text: str, suffix: str) -> str:
    """`text` with the contents of comments and strings blanked, same length and lines."""
    out = list(text)
    n = len(text)

    def blank(a: int, b: int) -> None:
        for k in range(a, min(b, n)):
            if out[k] != "\n":
                out[k] = " "

    def end_of(marker: str, i: int) -> int:
        k = text.find(marker, i)
        return n if k < 0 else k + len(marker)

    def regex_allowed(i: int) -> bool:
        before = "".join(out[max(0, i - 40) : i]).rstrip()
        return not before or before[-1] in "(,=:[!&|?{};+-*%<>^~" or bool(re.search(r"\b(?:return|typeof|case)$", before))

    def template(i: int) -> int:
        # i is just past the opening backtick
        while i < n:
            if text[i] == "\\":
                blank(i, i + 2)
                i += 2
            elif text[i] == "`":
                return i + 1
            elif text.startswith("${", i):
                blank(i, i + 2)
                j = code(i + 2, True)
                blank(j - 1, j)
                i = j
            else:
                blank(i, i + 1)
                i += 1
        return n

    def code(i: int, inside_template: bool) -> int:
        depth = 0
        while i < n:
            c = text[i]
            if text.startswith("//", i) or (c == "#" and suffix == ".php" and not text.startswith("#[", i)):
                j = text.find("\n", i)
                j = n if j < 0 else j
            elif text.startswith("/*", i):
                j = end_of("*/", i + 2)
            elif text.startswith('"""', i) or text.startswith("'''", i):
                j = end_of(text[i : i + 3], i + 3)
            elif suffix == ".rs" and (raw := re.compile(r'b?r(#*)"').match(text, i)):
                j = end_of('"' + raw[1], raw.end())
            elif suffix == ".cs" and text.startswith('@"', i):
                m = re.compile(r'(?:[^"]|"")*"').match(text, i + 2)
                j = m.end() if m else n
            elif c == "`" and suffix in _JS:
                i = template(i + 1)
                continue
            elif c == "`":
                j = end_of("`", i + 1)
            elif c == '"' or (c == "'" and suffix in _JS + (".php", ".dart")):
                m = re.compile(rf"{c}(?:\\.|[^{c}\\\n])*{c}").match(text, i)
                if not m:  # an apostrophe in JSX text, not a string
                    i += 1
                    continue
                j = m.end()
            elif c == "'":
                # a char literal; anything else is a lifetime or a digit separator
                m = re.compile(r"'(?:\\[^'\n]+|[^\\'\n])'").match(text, i)
                if not m:
                    i += 1
                    continue
                j = m.end()
            elif c == "/" and suffix in _JS and regex_allowed(i):
                m = re.compile(r"/(?:\\.|\[(?:\\.|[^\]\\\n])*\]|[^/\\\[\n])+/").match(text, i)
                if not m:
                    i += 1
                    continue
                j = m.end()
            else:
                if c == "{":
                    depth += 1
                elif c == "}":
                    if inside_template and depth == 0:
                        return i + 1
                    depth -= 1
                i += 1
                continue
            blank(i, j)
            i = j
        return n

    code(0, False)
    return "".join(out)


def _brace_pairs(masked: str) -> dict[int, int] | None:
    stack: list[int] = []
    pairs: dict[int, int] = {}
    for i, c in enumerate(masked):
        if c == "{":
            stack.append(i)
        elif c == "}":
            if not stack:
                return None
            pairs[stack.pop()] = i
    return None if stack else pairs


def _body_open(masked: str, i: int, pairs: dict[int, int], keyword: str) -> int:
    """Index of the `{` that opens the body of a declaration whose name ends at `i`, or -1."""
    depth = 0
    start = i
    while i < len(masked):
        c = masked[i]
        if c in "([":
            depth += 1
        elif c in ")]":
            depth -= 1
            if depth < 0:
                return -1
        elif depth == 0:
            if c == "{":
                before = masked[start:i].rstrip()
                go_type = keyword == "func" and re.search(r"\b(?:interface|struct)$", before)
                if before.endswith((":", "<", "|", "&", ",")) or go_type:
                    i = pairs[i]  # a type literal in the signature, not the body
                else:
                    header = masked[start:i]
                    # A blank line or another declaration means this brace belongs to something else.
                    if re.search(rf"\n\s*\n|\n[\w \t]*\b{_KEYWORD}\s", header):
                        return -1
                    return i
            elif c in ";}":
                return -1
            elif c == "=" and masked[i + 1 : i + 2] != ">" and keyword in {"fun", "func", "fn", "def"}:
                return -1  # expression body
        i += 1
    return -1


def _declarations(masked: str, pairs: dict[int, int], name: str, suffix: str):
    """Yields (position of the line, body open, extra container) for each declaration of `name`."""
    n = re.escape(name)
    keyword = re.compile(
        rf"^[ \t]*(?:[\w@()]+[ \t]+)*?({_KEYWORD})(?:[ \t]*<[^>\n]*>)?[ \t]+"
        rf"(?:\([^)\n]*?\*?[ \t]*(\w+)(?:\[[^\]\n]*\])?\)[ \t]*)?(?:(\w+)(?:\.|::))?{n}(?![\w$])",
        re.MULTILINE,
    )
    assigned = re.compile(
        rf"^[ \t]*(?:(?:export|default|public|private|protected|static|readonly|const|let|var|val)[ \t]+)*"
        rf"(?:(\w+)\.)?{n}(?![\w$])[ \t]*(?::[^=\n]+)?=(?![=>])",
        re.MULTILINE,
    )
    method = re.compile(
        rf"^[ \t]*((?:[\w$<>\[\]?,*&.]+[ \t*&]+)*?)(?:(\w+)::)?{n}[ \t]*(?:<[^>\n()]*>)?(?=\()",
        re.MULTILINE,
    )
    seen: set[int] = set()
    for m in keyword.finditer(masked):
        brace = _body_open(masked, m.end(), pairs, m[1])
        if brace >= 0:
            seen.add(m.start())
            yield m.start(), brace, m[2] or m[3]
    for m in assigned.finditer(masked):
        brace = _body_open(masked, m.end(), pairs, "=")
        if brace >= 0 and m.start() not in seen:
            seen.add(m.start())
            yield m.start(), brace, m[1]
    # Where every function has a keyword, `name(x) {` is a call with a trailing block.
    for m in () if suffix in _KEYWORD_ONLY else method.finditer(masked):
        words = re.findall(r"\w+", m[1])
        if m.start() in seen or name in _NOT_A_TYPE or _NOT_A_TYPE & set(words):
            continue
        brace = _body_open(masked, m.end(), pairs, "method")
        if brace >= 0:
            yield m.start(), brace, m[2]


def _containers(masked: str, pairs: dict[int, int], position: int) -> list[str]:
    """Names of the class-like blocks around `position`, outermost first."""
    names = []
    for opening in sorted(o for o, c in pairs.items() if o < position < c):
        head_start = max(masked.rfind(ch, 0, opening) for ch in ";{}") + 1
        head = masked[head_start:opening]
        m = re.search(rf"\b{_CONTAINER}\b(?:\s*<[^>]*>)?\s+(?:[^\n{{]*?\bfor\s+)?([\w$]+)", head)
        if m:
            names.append(m[1])
    return names


def _find_brace(content: str, suffix: str, name: str) -> list[Symbol] | None:
    masked = _mask(content, suffix)
    pairs = _brace_pairs(masked)
    if pairs is None:
        return None
    lines = content.split("\n")
    found = []
    for position, brace, owner in _declarations(masked, pairs, name, suffix):
        close = pairs[brace]
        line_end = masked.find("\n", close)
        if masked[close + 1 : len(masked) if line_end < 0 else line_end].strip() not in {"", ";", ","}:
            continue  # the block is only part of a larger statement
        decl = masked.count("\n", 0, position)
        start = decl
        while start > 0:
            above = lines[start - 1].strip()
            type_only = re.fullmatch(r"(?:[\w<>\[\],*&:]+\s*)+", above) and suffix in (".c", ".h", ".cpp", ".cc", ".cxx", ".hpp")
            if not (_ANNOTATION.match(above) or type_only):
                break
            start -= 1
        chain = _containers(masked, pairs, position) + ([owner] if owner else [])
        found.append(Symbol(start, decl, masked.count("\n", 0, close), ".".join(chain + [name])))
    return found


def _find_markup(content: str, name: str) -> list[Symbol] | None:
    found = []
    for m in _SCRIPT.finditer(content):
        if m[2] is None:
            continue
        kind = _SCRIPT_TYPE.search(m[1])
        if kind and not re.search(r"javascript|typescript|ecmascript|^module$|babel", kind[1], re.IGNORECASE):
            continue  # JSON data or an HTML template, not code
        inside = _find_brace(m[2], ".ts", name)
        if inside is None:
            return None
        offset = content.count("\n", 0, m.start(2))
        lines = m[2].split("\n")
        for s in inside:
            # Lines shared with a tag cannot be replaced without losing the tag.
            if s.start == 0 or (s.end == len(lines) - 1 and lines[-1].strip()):
                continue
            found.append(Symbol(s.start + offset, s.decl + offset, s.end + offset, s.name))
    return found


# --------------------------------------------------------------------------- #
# Python and Ruby
# --------------------------------------------------------------------------- #

def _find_python(content: str, name: str) -> list[Symbol] | None:
    try:
        tree = ast.parse(content.lstrip("\ufeff"))
    except (SyntaxError, ValueError):
        return None
    found = []

    def walk(node, chain: list[str]) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                if child.name == name:
                    start = min([child.lineno, *(d.lineno for d in child.decorator_list)])
                    found.append(Symbol(start - 1, child.lineno - 1, child.end_lineno - 1, ".".join(chain + [name])))
                walk(child, chain + [child.name])
            else:
                walk(child, chain)

    walk(tree, [])
    return found


def _find_ruby(content: str, name: str) -> list[Symbol]:
    lines = content.split("\n")
    opener = re.compile(r"^(\s*)(def|class|module)\s+(?:self\.)?([\w:]+[?!=]?)")
    found = []
    for i, line in enumerate(lines):
        m = opener.match(line)
        if not m or m[3] != name or re.search(r"\)\s*=|;\s*end\s*$|\s=\s", line):
            continue
        indent = m[1]
        for j in range(i + 1, len(lines)):
            stripped = lines[j].strip()
            if stripped and len(lines[j]) - len(lines[j].lstrip()) <= len(indent):
                if lines[j].rstrip() == indent + "end":
                    chain = []
                    width = len(indent)
                    for above in reversed(lines[:i]):
                        outer = opener.match(above)
                        if outer and outer[2] != "def" and len(outer[1]) < width:
                            chain.insert(0, outer[3])
                            width = len(outer[1])
                    found.append(Symbol(i, i, j, ".".join(chain + [name])))
                    break
                if not stripped.startswith(("#", "rescue", "ensure", "else", "elsif")):
                    break
    return found


# --------------------------------------------------------------------------- #
# Lookup and replacement
# --------------------------------------------------------------------------- #

def find_symbols(path: str, content: str, symbol: str) -> list[Symbol] | None:
    """Declarations matching `symbol` (`total`, `Store.total`); None if the file can't be read."""
    suffix = _suffix(path)
    parts = [p for p in re.split(r"\.|::|#", symbol.strip().removesuffix("()")) if p]
    if not parts or suffix not in SUPPORTED:
        return None
    content = content.replace("\r\n", "\n")
    if suffix in (".py", ".pyi"):
        found = _find_python(content, parts[-1])
    elif suffix == ".rb":
        found = _find_ruby(content, parts[-1])
    elif suffix in _MARKUP:
        found = _find_markup(content, parts[-1])
    else:
        found = _find_brace(content, suffix, parts[-1])
    if found is None:
        return None
    return sorted((s for s in found if s.name.split(".")[-len(parts) :] == parts), key=lambda s: s.start)


def _indent(line: str) -> str:
    return line[: len(line) - len(line.lstrip())]


def replace_symbol(path: str, content: str, symbol: str, code: str) -> tuple[str, int, int]:
    """`content` with the declaration of `symbol` replaced by `code`; also its 1-based lines."""
    suffix = _suffix(path)
    if suffix not in SUPPORTED:
        raise OpError(f"ERR|SYMBOL_UNSUPPORTED|{path} - REPLACE_SYMBOL cannot read this file type; use EDIT")
    found = find_symbols(path, content, symbol)
    if found is None:
        raise OpError(
            f"ERR|SYMBOL_UNREADABLE|{path} - the file does not parse, so {symbol!r} cannot be located safely; use EDIT"
        )
    if not found:
        raise OpError(
            f"ERR|SYMBOL_NOT_FOUND|{path} - no declaration of {symbol!r} with a clear start and end; "
            "check the name, or use EDIT"
        )
    if len(found) > 1:
        where = ", ".join(f"{s.name} (lines {s.start + 1}-{s.end + 1})" for s in found)
        raise OpError(
            f"ERR|SYMBOL_AMBIGUOUS|{path} - {symbol!r} matches {len(found)} declarations: {where}; "
            "qualify it as Class.method, or use EDIT_RANGE"
        )
    target = found[0]

    new = code.replace("\r\n", "\n").strip("\n").split("\n")
    new_indent = _indent(new[0])
    new = [ln[len(new_indent) :] if ln.startswith(new_indent) else ln for ln in new]
    name = target.name.split(".")[-1]
    # The new code is read on its own, so it must be one complete declaration of the same name.
    body = "\n".join(new)
    # In a markup file the new code is script, without the tags around it.
    code_path, code_suffix = ("new.ts", ".ts") if suffix in _MARKUP else (path, suffix)
    own = find_symbols(code_path, textwrap.dedent(body), name)
    head = next((i for i, ln in enumerate(new) if ln.strip() and not ln.lstrip().startswith(("#", "//", "/*", "*"))), 0)
    if not own or own[0].start > head or (code_suffix not in (".py", ".pyi", ".rb") and _brace_pairs(_mask(body, code_suffix)) is None):
        raise OpError(
            f"ERR|SYMBOL_MISMATCH|{path} - the new code must be the complete declaration of {name!r}, "
            "with the same name and nothing before it; use EDIT to rename or move it"
        )

    newline = "\r\n" if "\r\n" in content else "\n"
    lines = content.replace("\r\n", "\n").split("\n")
    indent = _indent(lines[target.decl])
    new = [indent + ln if ln.strip() else ln for ln in new]
    # Decorators the model left out stay; dropping `@property` silently would change behavior.
    kept = lines[target.start : target.decl] if own[0].start == own[0].decl else []
    lines[target.start : target.end + 1] = kept + new
    return newline.join(lines), target.start + 1, target.end + 1
