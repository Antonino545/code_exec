"""
src/code_exec/plan/sanitize.py - Repairs common glitches and paths in AI-written plans.
"""
from __future__ import annotations

import os
import re
import textwrap
from pathlib import Path
from code_exec.core.types import COMMANDS, clean_path
from code_exec.plan.syntax import COMMAND_ALIASES, _THINK_TAG, _ZERO_WIDTH, _warn


def _first_token(text: str) -> str:
    m = re.match(r"\s*([A-Za-z_]+)", text)
    return m.group(1) if m else ""


def _known_line_tokens() -> set[str]:
    return set(COMMANDS) | set(COMMAND_ALIASES) | {"SEARCH", "REPLACE", "MARKER", "CONTENT"}


def _fix_line(line: str) -> str:
    """Restore escaped delimiters and typographic characters on delimiter / command lines only."""
    s = line.rstrip()

    # A delimiter that is the whole line: `&lt;&lt;&lt;`, `\<\<\<`, `&gt;&gt;&gt;`, `\>\>\>`
    m = re.fullmatch(r"\s*((?:&lt;|\\<){3,})", s)
    if m:
        return "<" * len(re.findall(r"&lt;|\\<", m.group(1)))
    m = re.fullmatch(r"\s*((?:&gt;|\\>){2,})", s)
    if m:
        return ">" * len(re.findall(r"&gt;|\\>", m.group(1)))

    # Command / keyword lines: escaped trailing opener, smart quotes, unicode arrows.
    if _first_token(s).upper() in _known_line_tokens():
        m = re.search(r"(?:&lt;|\\<){1,5}\s*$", s)
        if m:
            s = s[: m.start()] + "<" * len(re.findall(r"&lt;|\\<", m.group(0)))
        s = s.replace("“", '"').replace("”", '"').replace("‘", "'").replace("’", "'")
        s = re.sub(r"\s[–—−]+>", " ->", s)
        return s if s != line.rstrip() else line
    return line


def _dedent_plan(text: str) -> str:
    """If the whole plan is uniformly indented (e.g. pasted from a list), remove the indent."""
    nonblank = [ln for ln in text.split("\n") if ln.strip()]
    if not nonblank:
        return text
    indent = min(len(ln) - len(ln.lstrip()) for ln in nonblank)
    if indent > 0 and _is_strict_command(nonblank[0]):
        return textwrap.dedent(text)
    return text


_TEX_EXTENSIONS = {".tex", ".latex", ".sty", ".cls", ".dtx", ".ins", ".bib"}


_HTML_EXTENSIONS = {".html", ".htm", ".xml", ".svg", ".xhtml"}


def _sanitize_universal_glitches(text: str) -> tuple[str, int]:
    """
    Sanitize unambiguous LaTeX and HTML entity glitches that should never appear in code/plans:
    - `\\vert{}\\vert{}`, `\\vert\\vert`, `\\Vert`, `&#124;&#124;` -> `||`
    - `\\vert{}`, `&#124;`, `&vert;` -> `|`
    - `&amp;&amp;`, `\\&\\&`, `\\& \\&` -> `&&`
    - `&lt;=`, `&gt;=`, `&ne;`, `&#8800;` -> `<=`, `>=`, `!=`
    - `\\textasciitilde{}`, `\\textasciicircum{}` -> `~`, `^`
    """
    count = 0
    patterns = [
        # Double pipes (logical OR / bitwise OR)
        (r"\\vert\{\}\s*\\vert\{\}", "||"),
        (r"\\vert\s*\\vert(?![A-Za-z])", "||"),
        (r"\\Vert(?:\{\})?(?![A-Za-z])", "||"),
        (r"&#124;\s*&#124;|&vert;\s*&vert;", "||"),
        # Single pipes
        (r"\\vert\{\}", "|"),
        (r"&#124;|&vert;", "|"),
        # Double ampersand (logical AND)
        (r"&amp;\s*&amp;", "&&"),
        (r"\\&\s*\\&", "&&"),
        # Comparisons & relations
        (r"&lt;=", "<="),
        (r"&gt;=", ">="),
        (r"&ne;|&#8800;", "!="),
        # Typography / special escapes
        (r"\\textasciitilde(?:\{\})?", "~"),
        (r"\\textasciicircum(?:\{\})?", "^"),
    ]
    cur = text
    for pat, rep in patterns:
        cur, n = re.subn(pat, rep, cur)
        count += n
    return cur, count


def _sanitize_file_glitches(text: str, filename: str) -> tuple[str, int]:
    """
    Sanitize language-specific glitched escapes for non-TeX and non-HTML files.
    """
    ext = Path(filename).suffix.lower() if filename else ""
    is_tex = ext in _TEX_EXTENSIONS
    is_html = ext in _HTML_EXTENSIONS
    count = 0
    cur = text

    if not is_tex:
        tex_patterns = [
            (r"\\leq(?![A-Za-z])", "<="),
            (r"\\geq(?![A-Za-z])", ">="),
            (r"\\neq(?![A-Za-z])", "!="),
            (r"\\vert(?![A-Za-z])", "|"),
            (r"(?<!\\)\\&", "&"),
            (r"(?<!\\)\\%", "%"),
            (r"\\sim(?![A-Za-z])", "~"),
        ]
        for pat, rep in tex_patterns:
            cur, n = re.subn(pat, rep, cur)
            count += n

    if not is_html:
        html_patterns = [
            (r"&amp;", "&"),
            (r"&quot;", '"'),
            (r"&#39;|&apos;", "'"),
            (r"&lt;&lt;", "<<"),
            (r"&gt;&gt;", ">>"),
            (r"&lt;", "<"),
            (r"&gt;", ">"),
        ]
        for pat, rep in html_patterns:
            cur, n = re.subn(pat, rep, cur)
            count += n

    return cur, count


def _normalize(text: str) -> str:
    text = (
        text.replace("\r\n", "\n").replace("\r", "\n").replace("\u00a0", " ").translate(_ZERO_WIDTH)
    )
    text, removed = _THINK_TAG.subn("", text)
    if removed:
        _warn(f"ignored {removed} <thinking> block(s)")

    text, n_glitches = _sanitize_universal_glitches(text)
    if n_glitches:
        _warn(f"restored {n_glitches} LaTeX / entity glitch(es) (e.g. \\vert{{}}\\vert{{}} -> ||, \\&\\& -> &&)")

    fixed = 0
    lines = []
    for line in text.split("\n"):
        new = _fix_line(line)
        if new != line:
            fixed += 1
        lines.append(new)
    if fixed:
        _warn(f"restored {fixed} escaped or typographic delimiter/command line(s)")
    return _dedent_plan("\n".join(lines))


_PROJECT_FILES_CACHE: list[str] | None = None


def clear_path_cache() -> None:
    global _PROJECT_FILES_CACHE
    _PROJECT_FILES_CACHE = None


def _get_project_files(root: Path) -> list[str]:
    global _PROJECT_FILES_CACHE
    if _PROJECT_FILES_CACHE is not None:
        return _PROJECT_FILES_CACHE

    files_list: list[str] = []
    ignored = {".git", ".code_exec", "__pycache__", "node_modules", ".venv", "venv", ".idea", ".vscode", "context"}
    try:
        for r, dirs, files in os.walk(root):
            dirs[:] = [d for d in dirs if d not in ignored and not d.startswith(".")]
            rel_dir = Path(r).relative_to(root)
            for f in files:
                if not f.startswith(".") and not f.endswith((".pyc", ".pyo")):
                    rel_file = (rel_dir / f).as_posix() if str(rel_dir) != "." else f
                    files_list.append(rel_file)
    except OSError:
        pass
    _PROJECT_FILES_CACHE = sorted(files_list)
    return _PROJECT_FILES_CACHE


def _resolve_hallucinated_path(p: str, root: Path, for_existing: bool = True) -> tuple[str | None, str]:
    if not for_existing:
        return None, ""

    if (root / p).exists():
        return p, ""

    parts = p.split("/")
    filename = parts[-1]

    # 1. Progressive prefix stripping
    # Handles: `src/foo.py` -> `foo.py`, `code_exec/foo.py` -> `foo.py`, `src/app/bar.py` -> `app/bar.py`
    for i in range(1, len(parts)):
        sub = "/".join(parts[i:])
        if (root / sub).exists():
            prefix = "/".join(parts[:i])
            return sub, f"path prefix '{prefix}/' stripped (file found at '{sub}')"

    # 2. Case and hyphen/underscore variations in same relative directory
    cand_variants = [
        p.replace("-", "_"),
        p.replace("_", "-"),
    ]
    for cand in cand_variants:
        if cand != p and (root / cand).exists():
            return cand, f"path separator adjusted (file found at '{cand}')"

    # Case-insensitive match in parent directory
    parent = root / Path(p).parent
    if parent.is_dir():
        target_lower = filename.lower()
        try:
            for item in parent.iterdir():
                if item.is_file() and item.name.lower() == target_lower:
                    rel = item.relative_to(root).as_posix()
                    return rel, f"path casing adjusted (file found at '{rel}')"
        except OSError:
            pass

    # 3. Omitted extension recovery (e.g. `src/app` -> `src/app.py`)
    if "." not in filename:
        for ext in [".py", ".ts", ".js", ".jsx", ".tsx", ".go", ".rs", ".json", ".md", ".sh"]:
            cand = p + ext
            if (root / cand).exists():
                return cand, f"missing extension '{ext}' added (file found at '{cand}')"

    # 4. Project-wide lookup (suffix match and unique basename match)
    project_files = _get_project_files(root)

    # 4a. Suffix match (e.g. `test_code_exec_parser.py` -> `tests/test_code_exec_parser.py`)
    suffix_matches = [f for f in project_files if f.endswith("/" + p)]
    if len(suffix_matches) == 1:
        return suffix_matches[0], f"path resolved to '{suffix_matches[0]}' (omitted directory restored)"

    # 4b. Unique basename match (e.g. `Header.jsx` -> `src/components/Header.jsx`)
    if "/" not in p or p.startswith("src/") or p.startswith("app/") or p.startswith("lib/"):
        basename_matches = [f for f in project_files if Path(f).name == filename]
        if len(basename_matches) == 1:
            return basename_matches[0], f"resolved to unique project file '{basename_matches[0]}'"

    # 4c. Fuzzy basename match (case-insensitive + hyphen/underscore)
    norm_fn = filename.lower().replace("-", "_")
    fuzzy_matches = [f for f in project_files if Path(f).name.lower().replace("-", "_") == norm_fn]
    if len(fuzzy_matches) == 1:
        return fuzzy_matches[0], f"resolved fuzzy path to '{fuzzy_matches[0]}'"

    return None, ""


def _norm_path(raw: str, for_existing: bool = True) -> str:
    """`**./src\\a.js**` -> `src/a.js`; absolute paths inside the project become relative."""
    p = raw.strip().strip("*`'\"").strip()
    if p.startswith("regex:"):
        return p
    if "\\" in p and "/" not in p:
        p = p.replace("\\", "/")
    while p.startswith("./"):
        p = p[2:]
    if p.startswith("~/"):
        # Home-relative paths are never valid in a project plan
        _warn(f"home-relative path rejected (will fail as INVALID_PATH): {p}")
        return p
    if p.startswith("/"):
        try:
            rel = Path(p).resolve().relative_to(Path.cwd().resolve())
        except (ValueError, OSError):
            return p  # leave it: the executor rejects it as INVALID_PATH
        _warn(f"absolute path made project-relative: {rel.as_posix()}")
        return rel.as_posix()

    from code_exec.core.types import ROOT as _ROOT
    resolved, reason = _resolve_hallucinated_path(p, _ROOT, for_existing=for_existing)
    if resolved:
        if reason:
            _warn(reason)
        return resolved

    return p


def _path(raw: str, for_existing: bool = True) -> str:
    return clean_path(_norm_path(raw, for_existing=for_existing))


def _is_strict_command(line: str) -> bool:
    """`EDIT path`, `RUN pytest` ... : exact upper-case command followed by an argument."""
    m = re.match(r"^([A-Z_]+):?\s+\S", line.strip())
    return bool(m) and (m.group(1) in COMMANDS or m.group(1) in COMMAND_ALIASES)
