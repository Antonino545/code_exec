"""
src/code_exec/plan/ignore.py - Which files a bundle leaves out, and why.
"""
from __future__ import annotations

import fnmatch
from collections import Counter
from pathlib import Path, PurePosixPath
from code_exec.core.types import PROTECTED_FILE_EXACT, PROTECTED_NAMES, PROTECTED_SUFFIXES

# Everything code-exec writes lives in its own folder, which git ignores.
STATE_DIR = ".code_exec"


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
