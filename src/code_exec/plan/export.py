"""
src/code_exec/plan/export.py - Write the project bundle and plan folders.
"""
from __future__ import annotations

import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path
from code_exec.plan.parser import extract_plan, parse_operations
from code_exec.core.types import PROTECTED_NAMES
from code_exec.plan.ignore import (
    BINARY_REASON,
    DEFAULT_IGNORE_PATTERNS,
    IGNORE_FILE,
    STATE_DIR,
    add_ignore_entries,
    ignore_reason,
    is_path_ignored,
    load_ignore_patterns,
    write_ignored_list,
)
from code_exec.plan.skeleton import (
    _code_fence,
    estimate_tokens,
    file_purpose,
    generate_skeleton,
    is_binary_file,
    is_guide_file,
    project_imports,
)

BUNDLE_FILE = f"{STATE_DIR}/PROJECT_CONTEXT.md"


CONTEXT_DIR = f"{STATE_DIR}/context"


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
    # Guides first: they say what the project is before the model meets its files
    included_files.sort(key=lambda p: (not is_guide_file(p.relative_to(root).as_posix()), p.relative_to(root).as_posix()))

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
            "> using each path exactly as listed. README, agent instruction files and pyproject.toml are included whole.",
        ]
    imports = project_imports([fp.relative_to(root).as_posix() for fp in included_files], root)
    for fp in included_files:
        if fp in path_only:
            continue
        rel_posix = fp.relative_to(root).as_posix()
        purpose = file_purpose(fp)
        entry = f"- `{rel_posix}`" + (f": {purpose}" if purpose else "")
        if rel_posix in imports:
            entry += f" (imports {', '.join(imports[rel_posix])})"
        bundle_sections.append(entry)
    if any(fp in path_only for fp in included_files):
        bundle_sections.extend(["", "Test files (not outlined; FETCH one to see it):"])
        bundle_sections.extend(f"- `{fp.relative_to(root).as_posix()}`" for fp in included_files if fp in path_only)

    bundle_sections.extend(["", "---", ""])

    for fp in included_files:
        if fp in path_only:
            continue
        rel_posix = fp.relative_to(root).as_posix()
        body = bodies[fp]
        fence = _code_fence(body)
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
