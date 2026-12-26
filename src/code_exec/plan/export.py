from __future__ import annotations

import fnmatch
import re
import shutil
import subprocess
import warnings
from collections import Counter
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from code_exec.plan.parser import extract_plan, parse_operations
from code_exec.core.types import PROTECTED_FILE_EXACT, PROTECTED_NAMES, PROTECTED_SUFFIXES

# Everything code-exec writes lives in its own folder, which git ignores.
STATE_DIR = ".code_exec"
BUNDLE_FILE = f"{STATE_DIR}/PROJECT_CONTEXT.md"
CONTEXT_DIR = f"{STATE_DIR}/context"
IGNORE_FILE = f"{STATE_DIR}/ignore"
IGNORED_LIST = f"{STATE_DIR}/ignored_files.txt"

PROTECTED_REASON = "protected (secrets)"
BINARY_REASON = "binary files"

DEFAULT_IGNORE_PATTERNS = [
    ".git",
    ".git/",
    ".code_exec",
    ".code_exec/",
    ".plan-only",
    ".plan-only/",
    ".context",
    ".context/",
    "context",
    "context/",
    ".idea",
    ".idea/",
    ".vscode",
    ".vscode/",
    ".storage",
    ".storage/",
    "secrets",
    "secrets/",
    "*.secret*",
    "node_modules",
    "node_modules/",
    "dist",
    "dist/",
    "build",
    "build/",
    "coverage",
    "coverage/",
    ".tmp",
    ".tmp/",
    "temp",
    "temp/",
    ".cache",
    ".cache/",
    "*.tmp",
    "*.log",
    "*.bak",
    "*.pyc",
    "__pycache__",
    "__pycache__/",
    ".venv/",
    "venv/",
    ".pytest_cache/",
    ".ruff_cache/",
    ".mypy_cache/",
    ".tox/",
    "target/",
    ".env*",
    # Lockfiles & package manager state
    "package-lock.json",
    "pnpm-lock.yaml",
    "yarn.lock",
    "bun.lockb",
    "poetry.lock",
    "Cargo.lock",
    "composer.lock",
    "Gemfile.lock",
    # OS & editor metadata
    ".DS_Store",
    "Thumbs.db",
    # Minified assets & sourcemaps
    "*.min.js",
    "*.min.css",
    "*.map",
    # Archives & binaries
    "*.tar",
    "*.tar.gz",
    "*.zip",
    "*.rar",
    "*.7z",
    "*.gz",
    "*.pdf",
    # Media & fonts
    "*.png",
    "*.jpg",
    "*.jpeg",
    "*.gif",
    "*.ico",
    "*.svg",
    "*.webp",
    "*.mp3",
    "*.mp4",
    "*.mov",
    "*.avi",
    "*.woff",
    "*.woff2",
    "*.ttf",
    "*.eot",
]


def load_ignore_patterns(root: Path | None = None, ignore_filename: str | None = ".code-exec-ignore") -> tuple[list[str], str]:
    """
    Loads exclusion patterns, always preserving DEFAULT_IGNORE_PATTERNS (caches, temp, artifacts).
    Checks candidate ignore files in priority order:
      1. Explicitly provided filename (if valid)
      2. .code-exec-ignore
      3. code-exec-ignore
      4. .ignorefile
    The choices saved in .code_exec/ignore and the project's .gitignore always apply too.
    """
    if root is None:
        root = Path.cwd().resolve()
    patterns: list[str] = list(DEFAULT_IGNORE_PATTERNS)
    candidates: list[str] = []
    if ignore_filename and ignore_filename != ".code-exec-ignore":
        candidates.append(ignore_filename)
    candidates.extend([".code-exec-ignore", "code-exec-ignore", ".ignorefile"])

    found = next((name for name in candidates if name and (root / name).is_file()), None)
    used = [found] if found else []
    used.extend(name for name in (IGNORE_FILE, ".gitignore") if name != found and (root / name).is_file())
    if not used:
        return patterns, "(built-in defaults)"

    for name in used:
        try:
            lines = (root / name).read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        patterns.extend(line for line in map(str.strip, lines) if line and not line.startswith("#"))

    return patterns, " + ".join(used)


def add_ignore_entries(root: Path, entries: list[str]) -> list[str]:
    """Appends to IGNORE_FILE the entries not listed yet, keeping existing lines. Returns those added."""
    path = root / IGNORE_FILE
    content = path.read_text(encoding="utf-8") if path.is_file() else ""
    present = {line.strip() for line in content.splitlines()}
    added = [entry for entry in dict.fromkeys(entries) if entry not in present]
    if added:
        separator = "" if not content or content.endswith("\n") else "\n"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(separator + "\n".join(added) + "\n")
    return added


def _pattern_matches(rel_path_posix: str, is_dir: bool, pattern: str) -> bool:
    pattern = pattern.strip()
    if not pattern:
        return False

    clean_pat = pattern.rstrip("/")
    pat_clean = clean_pat.lstrip("/")

    # Check exact match or prefix directory match (matches all files under that folder)
    if rel_path_posix == pat_clean or rel_path_posix.startswith(f"{pat_clean}/"):
        return True
    if clean_pat.startswith("/"):  # anchored to the project root, as in git
        return fnmatch.fnmatch(rel_path_posix, pat_clean) or fnmatch.fnmatch(rel_path_posix, f"{pat_clean}/*")
    if fnmatch.fnmatch(rel_path_posix, f"*/{pat_clean}") or fnmatch.fnmatch(rel_path_posix, f"*/{pat_clean}/*"):
        return True

    parts = rel_path_posix.split("/")
    filename = parts[-1]

    if "/" not in clean_pat:
        if fnmatch.fnmatch(filename, clean_pat):
            return True
        # If any directory segment matches the pattern
        for part in parts:
            if fnmatch.fnmatch(part, clean_pat):
                return True
    else:
        if fnmatch.fnmatch(rel_path_posix, pat_clean) or fnmatch.fnmatch(rel_path_posix, f"{pat_clean}/*"):
            return True

    return False


def ignore_reason(rel_path: Path, is_dir: bool, patterns: list[str]) -> str | None:
    """The rule that keeps a path out of an export, or None when it is exported."""
    rel_posix = rel_path.as_posix()
    parts = [p.lower() for p in rel_path.parts]

    if any(part in PROTECTED_NAMES for part in parts):
        return PROTECTED_REASON
    file_name = rel_path.name.lower()
    if file_name in PROTECTED_FILE_EXACT or any(file_name.endswith(ext) for ext in PROTECTED_SUFFIXES):
        return PROTECTED_REASON

    for pat in patterns:
        if _pattern_matches(rel_posix, is_dir, pat):
            return pat
    return None


def is_path_ignored(rel_path: Path, is_dir: bool, patterns: list[str]) -> bool:
    return ignore_reason(rel_path, is_dir, patterns) is not None


def _parent_folders(path: str) -> list[str]:
    """Folders containing a relative path, topmost first."""
    return [folder.as_posix() for folder in reversed(list(PurePosixPath(path).parents)[:-1])]


def write_ignored_list(root: Path, ignored: dict[str, list[str]], included: list[Path]) -> str:
    """Saves which files an export left out and the rule behind each. Returns its path, or "" if none."""
    path = root / IGNORED_LIST
    kept_folders = {folder for fp in included for folder in _parent_folders(fp.relative_to(root).as_posix())}
    whole: Counter[str] = Counter()  # folders with nothing exported: one line each, whatever the rules
    single: dict[str, dict[str, list[str]]] = {}  # rule -> folder -> file names
    for rule, files in ignored.items():
        for name in files:
            top = next((folder for folder in _parent_folders(name) if folder not in kept_folders), None)
            if top:
                whole[top] += 1
            else:
                folder, _, base = name.rpartition("/")
                single.setdefault(rule, {}).setdefault(folder, []).append(base)

    try:
        if not any(ignored.values()):
            path.unlink(missing_ok=True)
            return ""
        lines = [f"Files left out of the last export: {sum(map(len, ignored.values()))}"]
        if whole:
            lines.extend(["", "== Whole folders"])
            lines.extend(f"{count:>5}  {folder}/" for folder, count in sorted(whole.items(), key=lambda i: (-i[1], i[0])))
        if single:
            lines.extend(["", "== Single files, by rule"])
        for rule, folders in sorted(single.items()):
            lines.append(f"  {rule}")
            for folder, names in sorted(folders.items()):
                prefix = f"{folder}/" if folder else ""
                if len(names) > 5:
                    lines.append(f"    {prefix}  ({len(names)} files)")
                else:
                    lines.extend(f"    {prefix}{base}" for base in sorted(names))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(lines) + "\n", encoding="utf-8", errors="replace")
        return IGNORED_LIST
    except OSError:
        return ""  # the list is a convenience; the export itself must not fail


def extract_files_from_plan(plan_text: str) -> list[str]:
    """Extracts target file paths explicitly referenced in plan instructions."""
    if not plan_text or not plan_text.strip():
        return []

    try:
        clean_plan = extract_plan(plan_text)
        operations = parse_operations(clean_plan)
    except Exception:
        return []

    targets = []
    for op in operations:
        if op.command in {"RUN", "COMMIT"} or not op.args:
            continue
        if op.command in {"FETCH", "CHMOD"}:
            targets.append(str(op.args[0]))
            continue
        for arg in op.args:
            arg_str = str(arg).strip().replace("\\", "/").rstrip("/")
            if arg_str and not any(ch in arg_str for ch in ("*", "?", "[")) and not arg_str.startswith("regex:"):
                targets.append(arg_str)
    return list(dict.fromkeys(targets))


def estimate_tokens(text: str) -> int:
    """Estimates LLM token count using a blend of whitespace splits and character length."""
    if not text:
        return 0
    words = len(text.split())
    chars = len(text)
    # Heuristic: ~4 chars per token for code/prose, blended with word count
    return max(words, int(chars / 3.8))


def _skeleton_header(rel_name: str, lines: list[str], comment: str = "//") -> list[str]:
    return [
        f"{comment} Skeleton: {rel_name} ({len(lines)} lines)",
        f"{comment} Use 'FETCH {rel_name}:<start>-<end>' to inspect full implementation\n",
    ]


def _flush_doc(out_lines: list[str], curr_doc: list[str], keep: int) -> None:
    """Attaches the last `keep` pending doc lines to the declaration that follows them."""
    out_lines.extend(curr_doc[-keep:])
    curr_doc.clear()


def _finish_skeleton(out_lines: list[str], lines: list[str], comment: str = "//") -> str | None:
    """None when nothing beyond the header was found, so the caller can fall back."""
    if len(out_lines) <= 2:
        return None
    return "\n".join(out_lines) + f"\n\n{comment} ... [{len(lines)} total lines]\n"


def _extract_go_skeleton(rel_name: str, lines: list[str]) -> str | None:
    out_lines = _skeleton_header(rel_name, lines)
    curr_doc: list[str] = []
    in_import_block = False
    in_const_var_block = False
    import_count = 0

    fn_pattern = re.compile(r"^func\s+(?:\([^)]+\)\s+)?([A-Za-z0-9_]+)\s*\([^)]*\)")
    type_pattern = re.compile(r"^type\s+([A-Za-z0-9_]+)\s+(struct|interface|[A-Za-z0-9_*\[\]]+)")

    for idx, ln in enumerate(lines, 1):
        raw_stripped = ln.strip()

        if ln.startswith("//"):
            curr_doc.append(raw_stripped)
            continue

        if ln.startswith("package "):
            out_lines.append(ln.rstrip())
            curr_doc.clear()
            continue

        if ln.startswith("import ("):
            in_import_block = True
            out_lines.append("import ( ... )")
            curr_doc.clear()
            continue
        if in_import_block:
            if ln.startswith(")"):
                in_import_block = False
            continue
        if ln.startswith("import "):
            if import_count == 0:
                out_lines.append(ln.rstrip())
            import_count += 1
            curr_doc.clear()
            continue

        if ln.startswith("const (") or ln.startswith("var ("):
            in_const_var_block = True
            out_lines.append(f"{ln.split()[0]} ( ... )")
            curr_doc.clear()
            continue
        if in_const_var_block:
            if ln.startswith(")"):
                in_const_var_block = False
            continue

        if ln and not ln[0].isspace():
            if fn_pattern.match(ln) or type_pattern.match(ln):
                _flush_doc(out_lines, curr_doc, 4)
                sig = ln.split("{")[0].rstrip()
                out_lines.append(f"{sig} ... (line {idx})")
                continue

            if ln.startswith("const ") or ln.startswith("var "):
                out_lines.append(f"{ln.rstrip()} (line {idx})")
                curr_doc.clear()
                continue

        if raw_stripped:
            curr_doc.clear()

    return _finish_skeleton(out_lines, lines)


def _extract_rust_skeleton(rel_name: str, lines: list[str]) -> str | None:
    out_lines = _skeleton_header(rel_name, lines)
    curr_doc: list[str] = []

    decl_pattern = re.compile(
        r"^(?:pub(?:\([^)]+\))?\s+)?(?:async\s+)?(?:unsafe\s+)?(fn|struct|enum|trait|type|impl|mod|const|static)\s+([A-Za-z0-9_]+)?"
    )

    for idx, ln in enumerate(lines, 1):
        raw_stripped = ln.strip()

        if ln.startswith("///") or ln.startswith("//!"):
            curr_doc.append(raw_stripped)
            continue
        if ln.startswith("#["):
            curr_doc.append(raw_stripped)
            continue

        if ln.startswith("use ") or (ln.startswith("pub use ") and ";" in ln):
            out_lines.append(raw_stripped)
            curr_doc.clear()
            continue

        if ln and not ln[0].isspace():
            m = decl_pattern.match(ln)
            if m:
                _flush_doc(out_lines, curr_doc, 4)
                sig = ln.split("{")[0].split(";")[0].rstrip()
                out_lines.append(f"{sig} ... (line {idx})")
                continue

        if raw_stripped:
            curr_doc.clear()

    return _finish_skeleton(out_lines, lines)


def _extract_jvm_csharp_skeleton(rel_name: str, lines: list[str], suffix: str) -> str | None:
    out_lines = _skeleton_header(rel_name, lines)
    curr_doc: list[str] = []
    in_block_doc = False

    class_pattern = re.compile(
        r"^(?:(?:public|protected|private|internal|abstract|final|sealed|static|open|data|value)\s+)*(class|interface|enum|record|object|trait|struct)\s+([A-Za-z0-9_]+)"
    )
    method_pattern = re.compile(
        r"^(?:(?:public|protected|private|internal|abstract|final|static|override|virtual|suspend|async|inline)\s+)*(?:fun\s+([A-Za-z0-9_]+)|(?:[A-Za-z0-9_<>,\[\]?]+)\s+([A-Za-z0-9_]+)\s*\([^)]*\))"
    )

    for idx, ln in enumerate(lines, 1):
        raw_stripped = ln.strip()

        if ln.startswith("/**") or (in_block_doc and ln.startswith(" *")):
            in_block_doc = True
            curr_doc.append(raw_stripped)
            continue
        if in_block_doc and (ln.startswith(" */") or raw_stripped.endswith("*/")):
            curr_doc.append(raw_stripped)
            in_block_doc = False
            continue
        if ln.startswith("///"):
            curr_doc.append(raw_stripped)
            continue

        if ln.startswith("package ") or ln.startswith("namespace ") or ln.startswith("import ") or ln.startswith("using "):
            out_lines.append(raw_stripped)
            curr_doc.clear()
            continue

        if ln.startswith("@") or (suffix == ".cs" and ln.startswith("[") and ln.endswith("]")):
            curr_doc.append(raw_stripped)
            continue

        if ln and (not ln[0].isspace() or ln.startswith("    ") or ln.startswith("\t")):
            indent = "    " if (ln.startswith("    ") or ln.startswith("\t")) else ""
            m_class = class_pattern.match(raw_stripped)
            if m_class:
                _flush_doc(out_lines, curr_doc, 4)
                sig = raw_stripped.split("{")[0].rstrip()
                out_lines.append(f"{indent}{sig} ... (line {idx})")
                continue

            m_method = method_pattern.match(raw_stripped)
            if m_method and ("(" in raw_stripped and ")" in raw_stripped):
                _flush_doc(out_lines, curr_doc, 2)
                sig = raw_stripped.split("{")[0].split(";")[0].rstrip()
                out_lines.append(f"{indent}{sig} ... (line {idx})")
                continue

        if raw_stripped and not in_block_doc:
            curr_doc.clear()

    return _finish_skeleton(out_lines, lines)


def _extract_c_cpp_skeleton(rel_name: str, lines: list[str]) -> str | None:
    out_lines = _skeleton_header(rel_name, lines)
    curr_doc: list[str] = []

    type_pattern = re.compile(r"^(?:typedef\s+)?(struct|class|enum|union)\s+([A-Za-z0-9_]+)?")
    func_pattern = re.compile(r"^(?:[A-Za-z0-9_*&:]+\s+)+([A-Za-z0-9_:]+)\s*\([^)]*\)\s*(?:const)?\s*(?:noexcept)?\s*[{;]?")

    for idx, ln in enumerate(lines, 1):
        raw_stripped = ln.strip()

        if ln.startswith("//") or ln.startswith("/*") or ln.startswith(" *"):
            curr_doc.append(raw_stripped)
            continue

        if ln.startswith("#include") or ln.startswith("#define"):
            out_lines.append(raw_stripped)
            curr_doc.clear()
            continue

        if ln and not ln[0].isspace():
            m_type = type_pattern.match(ln)
            if m_type:
                _flush_doc(out_lines, curr_doc, 4)
                sig = ln.split("{")[0].rstrip()
                out_lines.append(f"{sig} ... (line {idx})")
                continue

            m_func = func_pattern.match(ln)
            if m_func and ("(" in ln and ")" in ln):
                _flush_doc(out_lines, curr_doc, 3)
                sig = ln.split("{")[0].split(";")[0].rstrip()
                out_lines.append(f"{sig} ... (line {idx})")
                continue

        if raw_stripped:
            curr_doc.clear()

    return _finish_skeleton(out_lines, lines)


def _extract_ruby_skeleton(rel_name: str, lines: list[str]) -> str | None:
    out_lines = _skeleton_header(rel_name, lines, "#")
    curr_doc: list[str] = []

    for idx, ln in enumerate(lines, 1):
        raw_stripped = ln.strip()

        if ln.startswith("#"):
            curr_doc.append(raw_stripped)
            continue

        if ln.startswith("require ") or ln.startswith("require_relative "):
            out_lines.append(raw_stripped)
            curr_doc.clear()
            continue

        if ln and (not ln[0].isspace() or ln.startswith("  ") or ln.startswith("\t")):
            indent = "  " if (ln.startswith("  ") or ln.startswith("\t")) else ""
            if raw_stripped.startswith("class ") or raw_stripped.startswith("module "):
                _flush_doc(out_lines, curr_doc, 3)
                out_lines.append(f"{indent}{raw_stripped} ... (line {idx})")
                continue
            if raw_stripped.startswith("def "):
                _flush_doc(out_lines, curr_doc, 2)
                out_lines.append(f"{indent}{raw_stripped} ... (line {idx})")
                continue

        if raw_stripped:
            curr_doc.clear()

    return _finish_skeleton(out_lines, lines, "#")


def _extract_php_skeleton(rel_name: str, lines: list[str]) -> str | None:
    out_lines = _skeleton_header(rel_name, lines)
    curr_doc: list[str] = []

    decl_pattern = re.compile(r"^(?:(?:final|abstract|readonly)\s+)?(class|interface|trait|enum)\s+([A-Za-z0-9_]+)")
    func_pattern = re.compile(r"^(?:(?:public|protected|private|static|abstract|final)\s+)*function\s+([A-Za-z0-9_]+)\s*\([^)]*\)")

    for idx, ln in enumerate(lines, 1):
        raw_stripped = ln.strip()

        if ln.startswith("//") or ln.startswith("/*") or ln.startswith(" *") or ln.startswith("#"):
            curr_doc.append(raw_stripped)
            continue

        if ln.startswith("<?php") or ln.startswith("namespace ") or ln.startswith("use "):
            out_lines.append(raw_stripped)
            curr_doc.clear()
            continue

        if ln and (not ln[0].isspace() or ln.startswith("    ") or ln.startswith("\t")):
            indent = "    " if (ln.startswith("    ") or ln.startswith("\t")) else ""
            m_decl = decl_pattern.match(raw_stripped)
            if m_decl:
                _flush_doc(out_lines, curr_doc, 3)
                sig = raw_stripped.split("{")[0].rstrip()
                out_lines.append(f"{indent}{sig} ... (line {idx})")
                continue

            m_func = func_pattern.match(raw_stripped)
            if m_func:
                _flush_doc(out_lines, curr_doc, 2)
                sig = raw_stripped.split("{")[0].split(";")[0].rstrip()
                out_lines.append(f"{indent}{sig} ... (line {idx})")
                continue

        if raw_stripped:
            curr_doc.clear()

    return _finish_skeleton(out_lines, lines)


def _extract_python_skeleton(rel_name: str, lines: list[str], content: str) -> str | None:
    import ast

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")  # the project's own SyntaxWarnings are not ours to report
            tree = ast.parse(content)
        skel_lines = _skeleton_header(rel_name, lines, "#")
        doc = ast.get_docstring(tree)
        if doc:
            first_doc = doc.strip().split("\n")[0]
            skel_lines.append(f'"""{first_doc}"""\n')
        for node in ast.iter_child_nodes(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
                args = [a.arg for a in node.args.args]
                fdoc = ast.get_docstring(node)
                doc_hint = f'  # """{fdoc.strip().splitlines()[0][:50]}..."""' if fdoc else ""
                skel_lines.append(f"{prefix} {node.name}({', '.join(args)}): ... (lines {node.lineno}-{node.end_lineno}){doc_hint}")
            elif isinstance(node, ast.ClassDef):
                bases = [getattr(b, "id", getattr(b, "attr", "...")) for b in node.bases]
                base_str = f"({', '.join(bases)})" if bases else ""
                skel_lines.append(f"class {node.name}{base_str}: ... (lines {node.lineno}-{node.end_lineno})")
                for sub in node.body:
                    if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        mprefix = "async def" if isinstance(sub, ast.AsyncFunctionDef) else "def"
                        margs = [a.arg for a in sub.args.args]
                        skel_lines.append(f"    {mprefix} {sub.name}({', '.join(margs)}): ... (lines {sub.lineno}-{sub.end_lineno})")
        if len(skel_lines) > 2:
            return "\n".join(skel_lines) + "\n"
    except Exception:
        pass
    return None


def _extract_js_skeleton(rel_name: str, lines: list[str]) -> str | None:
    out_lines = _skeleton_header(rel_name, lines)

    # 1. Capture imports and top-level JSDocs
    in_jsdoc = False
    curr_doc: list[str] = []

    # Regex matching ONLY top-level declarations (no leading spaces/tabs)
    top_decl_pattern = re.compile(
        r"^(export\s+)?(default\s+)?(async\s+)?(function\*?|class|interface|type|const|let|var)\s+([A-Za-z0-9_$]+)(\s*:\s*[^=]+)?(\s*=\s*(?:React\.(?:memo|forwardRef)|use[A-Z0-9]\w*|\([^)]*\)\s*=>|\w+))?"
    )
    export_named_pattern = re.compile(r"^export\s+\{([^}]+)\}")

    for idx, ln in enumerate(lines, 1):
        raw_stripped = ln.strip()

        # Track block comments / JSDocs at top level
        if ln.startswith("/**") or (in_jsdoc and ln.startswith(" *")):
            in_jsdoc = True
            curr_doc.append(raw_stripped)
            continue
        if in_jsdoc and (ln.startswith(" */") or raw_stripped.endswith("*/")):
            curr_doc.append(raw_stripped)
            in_jsdoc = False
            continue

        # Capture imports
        if ln.startswith("import ") or ln.startswith("import{"):
            clean_imp = re.sub(r"\s+", " ", raw_stripped)
            out_lines.append(clean_imp)
            curr_doc.clear()
            continue

        # Only inspect statements starting at column 0 (indentation == 0)
        if ln and not ln[0].isspace():
            m = top_decl_pattern.match(ln)
            if m:
                # Append associated doc if present
                _flush_doc(out_lines, curr_doc, 6)

                # Clean signature
                sig = ln.split("{")[0].split(";")[0].rstrip()
                if "=>" in sig:
                    sig = sig.split("=>")[0].strip() + " => ..."
                elif "=" in sig and not ("(" in sig and ")" in sig):
                    sig = sig.split("=")[0].strip()
                else:
                    sig = sig.rstrip()
                out_lines.append(f"{sig} ... (line {idx})")
                continue

            m_exp = export_named_pattern.match(ln)
            if m_exp:
                exported_names = re.sub(r"[ \t\n]+", " ", m_exp.group(1)).strip()
                out_lines.append(f"export {{ {exported_names} }} (line {idx})")
                curr_doc.clear()
                continue

        # Reset doc if normal line encountered
        if not in_jsdoc and raw_stripped:
            curr_doc.clear()

    return _finish_skeleton(out_lines, lines)


_SKELETON_EXTRACTORS = {
    **dict.fromkeys((".c", ".cpp", ".cc", ".cxx", ".h", ".hpp", ".hxx"), _extract_c_cpp_skeleton),
    **dict.fromkeys((".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"), _extract_js_skeleton),
    ".go": _extract_go_skeleton,
    ".rs": _extract_rust_skeleton,
    ".rb": _extract_ruby_skeleton,
    ".php": _extract_php_skeleton,
}


MAX_OUTLINE_LINE = 500


def _clip_long_lines(text: str) -> str:
    """Shortens data-like lines (embedded images, one-line JSON) that would swamp an outline."""
    if len(text) <= MAX_OUTLINE_LINE:
        return text
    return "\n".join(
        line if len(line) <= MAX_OUTLINE_LINE
        else f"{line[:MAX_OUTLINE_LINE]}... [{len(line) - MAX_OUTLINE_LINE} chars omitted]"
        for line in text.split("\n")
    )


def is_binary_file(path: Path) -> bool:
    """A NUL byte near the start means binary data, the same test git uses."""
    try:
        with path.open("rb") as handle:
            return b"\0" in handle.read(8192)
    except OSError:
        return False


def generate_skeleton(
    file_path: Path, max_lines: int = 40, root: Path | None = None, fetch_hint: bool = True
) -> str:
    """
    Outlines a file. With `root`, FETCH hints use the project-relative path.
    `fetch_hint=False` drops the per-file hint when the caller states it once.
    """
    rel_name = file_path.relative_to(root).as_posix() if root else file_path.name
    skeleton = _clip_long_lines(_build_skeleton(file_path, max_lines, rel_name))
    if not fetch_hint:
        for marker in ("#", "//"):
            hint = f"{marker} Use 'FETCH {rel_name}:<start>-<end>' to inspect full implementation\n"
            skeleton = skeleton.replace(hint, "", 1)
    return skeleton


def _build_skeleton(file_path: Path, max_lines: int, rel_name: str) -> str:
    """Generates a compact structural outline of a file to minimize prompt tokens."""
    try:
        content = file_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""

    lines = content.splitlines()
    if len(lines) <= max_lines:
        return content

    suffix = file_path.suffix.lower()
    if suffix == ".py":
        res = _extract_python_skeleton(rel_name, lines, content)
    elif suffix in {".java", ".kt", ".kts", ".cs"}:
        res = _extract_jvm_csharp_skeleton(rel_name, lines, suffix)
    else:
        extractor = _SKELETON_EXTRACTORS.get(suffix)
        res = extractor(rel_name, lines) if extractor else None
    if res:
        return res

    # Default fallback: keep header lines + truncation hint
    head = lines[:15]
    tail = lines[-3:] if len(lines) > 20 else []
    sep = [f"\n... [{len(lines) - len(head) - len(tail)} lines omitted. Request full content with: FETCH {rel_name}]\n"]
    return "\n".join(head + sep + tail) + "\n"


# Calls the code-exec skill in chats that support `@` mentions when the context is pasted.
SKILL_MENTION = "@code-exec"


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args], cwd=root, capture_output=True, encoding="utf-8", errors="replace", timeout=10
    )


def ensure_git_exclude_entry(root: Path, entry: str) -> bool:
    """
    Ensures git ignores an entry (e.g. '.code_exec/') by listing it
    in the clone-local .git/info/exclude, so the project's .gitignore is never touched.
    """
    clean_entry = entry.strip()
    is_file = clean_entry.endswith(".md") or (root / clean_entry).is_file()
    clean_formatted = clean_entry.rstrip("/") if is_file else (clean_entry.rstrip("/") + "/")

    # Outside a repository there is nothing to exclude, so do not spawn git at all
    if not any((folder / ".git").exists() for folder in (root, *root.parents)):
        return False

    try:
        # Already covered by any ignore rule (.gitignore, exclude or global)
        if _git(root, "check-ignore", "-q", clean_formatted).returncode == 0:
            return False
        repo = _git(root, "rev-parse", "--git-path", "info/exclude", "--show-prefix")
        if repo.returncode != 0:
            return False  # Not a git repository
        git_path, prefix = (repo.stdout.split("\n") + [""])[:2]
        # A pattern containing a slash is anchored to the repository top level
        if "/" in clean_formatted.rstrip("/"):
            clean_formatted = prefix + clean_formatted.lstrip("/")

        exclude_path = root / git_path
        content = exclude_path.read_text(encoding="utf-8", errors="replace") if exclude_path.is_file() else ""
        if clean_formatted in (line.strip() for line in content.splitlines()):
            return False
        delimiter = "" if content.endswith("\n") or not content else "\n"
        exclude_path.parent.mkdir(parents=True, exist_ok=True)
        exclude_path.write_text(f"{content}{delimiter}{clean_formatted}\n", encoding="utf-8")
        return True
    except (OSError, subprocess.SubprocessError):
        return False


def _collect_export_files(
    root: Path,
    plan_text: str | None,
    export_all: bool,
    patterns: list[str],
    exclude: tuple[Path, ...],
) -> tuple[list[Path], dict[str, list[str]]]:
    """
    Returns (files to export, ignored files by rule): the files a plan names (plus project
    manifests), or everything under `root`. `exclude` holds the export's own outputs.
    """
    candidate_files: list[Path] = []
    requested_paths = extract_files_from_plan(plan_text or "") if not export_all else []

    if requested_paths:
        for p_str in requested_paths:
            p = root / p_str
            if p.is_file():
                candidate_files.append(p)
            elif p.is_dir():
                candidate_files.extend(sub for sub in p.rglob("*") if sub.is_file())

        for manifest in ("package.json", "pyproject.toml", "Cargo.toml", "go.mod", "README.md"):
            m_path = root / manifest
            if m_path.is_file() and m_path not in candidate_files:
                candidate_files.append(m_path)
    else:
        excluded = {path.resolve() for path in exclude}
        for p in root.rglob("*"):
            # Internals of git and code-exec are not project files, so they are not even counted
            if not PROTECTED_NAMES.isdisjoint(p.relative_to(root).parts):
                continue
            # Never include the output, even if partially created
            try:
                if any(path in p.parents for path in exclude) or p.resolve() in excluded:
                    continue
            except (OSError, RuntimeError):
                pass
            if p.is_file():
                candidate_files.append(p)

    included_files: list[Path] = []
    ignored: dict[str, list[str]] = {}
    for file_path in candidate_files:
        try:
            rel_path = file_path.relative_to(root)
        except ValueError:
            continue
        reason = ignore_reason(rel_path, is_dir=False, patterns=patterns)
        if reason is not None:
            ignored.setdefault(reason, []).append(rel_path.as_posix())
        else:
            included_files.append(file_path)
    return included_files, ignored


def _remove_legacy_exports(root: Path) -> None:
    """
    Deletes what older versions generated in the project root. Only files that are surely
    ours: a project may have a context/ folder of its own.
    """
    legacy = [root / "context" / "FETCHED_CONTEXT.md", root / "context" / "COMMIT_DIFF.md"]
    bundle = root / "PROJECT_CONTEXT.md"
    try:
        if bundle.is_file():
            with bundle.open(encoding="utf-8", errors="replace") as handle:
                if "Auto-generated by `code-exec" in handle.read(2000):
                    legacy.append(bundle)
        for path in legacy:
            path.unlink(missing_ok=True)
        (root / "context").rmdir()  # only succeeds when nothing else is in it
    except OSError:
        pass


def create_plan_folder(
    plan_text: str | None = None,
    output_dirname: str = CONTEXT_DIR,
    ignore_filename: str | None = ".code-exec-ignore",
    root: Path | None = None,
    export_all: bool = True,
    compact: bool = False,
) -> dict[str, int | str | bool]:
    """
    Creates or cleanly refreshes a clean project context folder,
    excluding temporary files, caches, and build artifacts.
    Computes total file count and estimated LLM tokens.
    """
    if root is None:
        root = Path.cwd().resolve()
    target_dir = root / output_dirname

    # Automatically ensure both .code_exec/ and the context folder are ignored in git
    ensure_git_exclude_entry(root, ".code_exec")
    ensure_git_exclude_entry(root, output_dirname)

    patterns, used_ignore = load_ignore_patterns(root, ignore_filename)

    # 1. Immediately wipe any existing context folder and bundle file first to avoid scanning old exports
    if target_dir.exists():
        shutil.rmtree(target_dir, ignore_errors=True)
    (root / BUNDLE_FILE).unlink(missing_ok=True)
    _remove_legacy_exports(root)
    target_dir.mkdir(parents=True, exist_ok=True)

    # 2. Collect candidate files from clean workspace
    included_files, ignored = _collect_export_files(
        root, plan_text, export_all, patterns, exclude=(target_dir,)
    )
    binary_files = {fp for fp in included_files if is_binary_file(fp)}
    if compact:  # an outline of binary data is meaningless
        included_files = [fp for fp in included_files if fp not in binary_files]
    ignored_count = sum(map(len, ignored.values()))
    if compact:
        ignored[BINARY_REASON] = [fp.relative_to(root).as_posix() for fp in binary_files]
    total_bytes = 0
    total_tokens = 0

    index_entries = []
    for file_path in included_files:
        rel_path = file_path.relative_to(root)
        dest_file = target_dir / rel_path
        dest_file.parent.mkdir(parents=True, exist_ok=True)
        if compact:
            file_body = generate_skeleton(file_path, root=root)
            dest_file.write_text(file_body, encoding="utf-8")
        else:
            shutil.copy2(file_path, dest_file)
            try:
                # Binaries are copied, but they are not text an AI would read
                file_body = "" if file_path in binary_files else file_path.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                file_body = ""
        toks = estimate_tokens(file_body)
        total_tokens += toks
        total_bytes += len(file_body.encode("utf-8"))
        index_entries.append((rel_path.as_posix(), len(file_body.splitlines()), toks))

    if compact:
        index_lines = [
            SKILL_MENTION,
            "",
            "# Project Skeleton Index (Token-Optimized)",
            "",
            "This context was generated in **compact skeleton mode** to conserve tokens.",
            "Files contain function and class signatures, docstrings, and line ranges.",
            "",
            "### Instructions for the AI:",
            "1. Formulate your modification plan.",
            "2. If you need the full verbatim content or exact lines of any file to construct precise `SEARCH` blocks, request them first:",
            "   ```code_exec",
            "   FETCH path/to/file.py",
            "   FETCH path/to/file.py:50-100",
            "   ```",
            "3. The user or runner will return the exact file contents in the next turn.",
            "",
            "### File Overview:",
            "| Path | Lines | Est. Tokens |",
            "| :--- | :--- | :--- |",
        ]
        for ipath, ilines, itoks in sorted(index_entries):
            index_lines.append(f"| `{ipath}` | {ilines} | ~{itoks:,} |")
        (target_dir / "PROJECT_INDEX.md").write_text("\n".join(index_lines) + "\n", encoding="utf-8")

    return {
        "location": f"{output_dirname}/",
        "included": len(included_files),
        "ignored": ignored_count,
        "ignored_list": write_ignored_list(root, ignored, included_files),
        "binary": len(binary_files) if compact else 0,
        "tokens": total_tokens,
        "size_kb": round(total_bytes / 1024, 1),
        "ignore_file": used_ignore,
        "compact": compact,
    }


def _is_test_file(rel_path: Path) -> bool:
    if any(part.lower() in {"tests", "test", "__tests__", "spec"} for part in rel_path.parts[:-1]):
        return True
    name = rel_path.name.lower()
    return (
        name.startswith("test_")
        or any(mark in name for mark in ("_test.", ".test.", ".spec.", "_spec."))
        or rel_path.stem.endswith(("Test", "Tests"))
    )


REVIEW_BYTES = 1024 * 1024


class ExportCancelled(Exception):
    """The user declined a large export; nothing on disk was changed."""


def heavy_items(sizes: dict[str, int], limit: int = 5) -> list[tuple[str, int]]:
    """
    The few folders (ending in "/") or files that make up most of an export, heaviest
    first. A folder is replaced by its contents when one child holds most of it, so the
    culprit is named rather than its parents. Entries never overlap.
    """
    total = sum(sizes.values())

    def children(prefix: str) -> list[tuple[str, int]]:
        found: dict[str, int] = {}
        for path, size in sizes.items():
            if path.startswith(prefix):
                head, slash, _ = path[len(prefix):].partition("/")
                found[prefix + head + slash] = found.get(prefix + head + slash, 0) + size
        return sorted(found.items(), key=lambda item: (-item[1], item[0]))

    def expand(items: list[tuple[str, int]]) -> list[tuple[str, int]]:
        result = []
        for name, size in items:
            if size < total * 0.05:
                continue
            inner = children(name) if name.endswith("/") else []
            if inner and inner[0][1] >= size * 0.75:
                result.extend(expand(inner))
            else:
                result.append((name, size))
        return result

    top = children("")
    items = sorted(expand(top), key=lambda item: (-item[1], item[0]))
    return items[:limit] or top[:3]


def create_plan_bundle(
    plan_text: str | None = None,
    output_file: str = BUNDLE_FILE,
    ignore_filename: str | None = ".code-exec-ignore",
    root: Path | None = None,
    export_all: bool = True,
    compact: bool = True,
    with_tests: bool = False,
    review: Callable[[dict[str, int], str], list[str] | None] | None = None,
) -> dict[str, int | str | bool]:
    """
    Creates a single consolidated markdown bundle (.code_exec/PROJECT_CONTEXT.md) containing
    a directory outline, compact file skeletons, and AI instructions.
    Ideal for single-file drag-and-drop into chat LLMs (Claude, ChatGPT, etc.).

    Above REVIEW_BYTES, `review` gets the size each file would take before anything is
    written, and the ignore file its answer is saved to. It returns patterns to ignore
    from now on ([] keeps the rest) or None to cancel.
    """
    if root is None:
        root = Path.cwd().resolve()
    target_path = root / output_file

    ensure_git_exclude_entry(root, ".code_exec")
    ensure_git_exclude_entry(root, output_file)

    patterns, used_ignore = load_ignore_patterns(root, ignore_filename)

    context_dir = root / CONTEXT_DIR
    # 1. Collect candidate files, never reading a previous export
    included_files, ignored = _collect_export_files(
        root, plan_text, export_all, patterns, exclude=(target_path, root / "PROJECT_CONTEXT.md")
    )
    binary_files = [fp.relative_to(root).as_posix() for fp in included_files if is_binary_file(fp)]
    ignored_binary = set(binary_files)
    included_files = [fp for fp in included_files if fp.relative_to(root).as_posix() not in ignored_binary]
    included_files.sort(key=lambda p: p.relative_to(root).as_posix())

    path_only = {
        fp for fp in included_files
        if compact and not with_tests and _is_test_file(fp.relative_to(root))
    }

    # 2. Render the bodies, so the review shows what each file really adds
    bodies: dict[Path, str] = {}
    for fp in included_files:
        if fp in path_only:
            continue
        if compact:
            bodies[fp] = generate_skeleton(fp, root=root, fetch_hint=False)
        else:
            try:
                bodies[fp] = fp.read_text(encoding="utf-8", errors="replace")
            except OSError:
                bodies[fp] = ""

    ignore_added: list[str] = []
    if review is not None:
        sizes = {fp.relative_to(root).as_posix(): len(body.encode("utf-8")) for fp, body in bodies.items()}
        if sum(sizes.values()) > REVIEW_BYTES:
            chosen = review(sizes, IGNORE_FILE)
            if chosen is None:
                raise ExportCancelled
            if chosen:
                kept = []
                for fp in included_files:
                    reason = ignore_reason(fp.relative_to(root), False, chosen)
                    if reason is None:
                        kept.append(fp)
                    else:
                        ignored.setdefault(reason, []).append(fp.relative_to(root).as_posix())
                included_files = kept
                ignore_added = add_ignore_entries(root, chosen)
                used_ignore = load_ignore_patterns(root, ignore_filename)[1]

    ignored_count = sum(map(len, ignored.values()))
    ignored[BINARY_REASON] = binary_files

    # 3. Replace previous exports, now that the new one is going ahead
    if context_dir.exists():
        shutil.rmtree(context_dir, ignore_errors=True)
    _remove_legacy_exports(root)
    target_path.parent.mkdir(parents=True, exist_ok=True)

    bundle_sections = [
        SKILL_MENTION,
        "",
        f"# Project Context: {root.name}",
        "",
        "> Auto-generated by `code-exec export-context --bundle`.",
        "> When generating code changes, respond with a single fenced ````code_exec```` block.",
        "",
        "## File Index",
        "",
    ]

    if compact:
        bundle_sections[6:6] = [
            "> Files below are outlines. To read code, emit `FETCH <path>:<start>-<end>` in a `code_exec` block,",
            "> using each path exactly as listed.",
        ]
    bundle_sections.extend(f"- `{fp.relative_to(root).as_posix()}`" for fp in included_files if fp not in path_only)
    if any(fp in path_only for fp in included_files):
        bundle_sections.extend(["", "Test files (not outlined; FETCH one to see it):"])
        bundle_sections.extend(f"- `{fp.relative_to(root).as_posix()}`" for fp in included_files if fp in path_only)

    bundle_sections.extend(["", "---", ""])

    for fp in included_files:
        if fp in path_only:
            continue
        rel_posix = fp.relative_to(root).as_posix()
        body = bodies[fp]
        fence = "```"
        ext = fp.suffix.lstrip(".").lower() or "text"
        bundle_sections.append(f"### File: `{rel_posix}`")
        bundle_sections.append(f"{fence}{ext}\n{body}\n{fence}")
        bundle_sections.append("")

    content = "\n".join(bundle_sections)
    target_path.write_text(content, encoding="utf-8")
    total_tokens = estimate_tokens(content)
    total_bytes = len(content.encode("utf-8"))

    return {
        "location": output_file,
        "included": len(included_files),
        "ignored": ignored_count,
        "ignored_list": write_ignored_list(root, ignored, included_files),
        "binary": len(binary_files),
        "ignore_added": ignore_added,
        "tokens": total_tokens,
        "size_kb": round(total_bytes / 1024, 1),
        "ignore_file": used_ignore,
        "compact": compact,
        "bundle": True,
    }

