"""
src/code_exec/io/git.py - Commit-message prompt and scoped git commits.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

from code_exec.core.host import _project_root, set_clipboard, set_clipboard_file
from code_exec.core.types import OpError


def generate_commit_prompt() -> tuple[str, int, Path | None]:
    """Collects git diff and untracked files into an AI prompt, saving to file if too large."""
    from code_exec.plan.export import estimate_tokens

    if not (_project_root() / ".git").exists():
        raise OpError("ERR|NOT_GIT_REPO|Current directory is not a git repository (.git missing)")
    diff_res = subprocess.run(["git", "diff", "HEAD"], cwd=_project_root(), capture_output=True, text=True)
    diff_text = diff_res.stdout.strip()
    if not diff_text:
        diff_cached = subprocess.run(["git", "diff", "--cached"], cwd=_project_root(), capture_output=True, text=True)
        diff_unstaged = subprocess.run(["git", "diff"], cwd=_project_root(), capture_output=True, text=True)
        diff_text = f"{diff_cached.stdout}\n{diff_unstaged.stdout}".strip()
    status_res = subprocess.run(["git", "status", "--porcelain"], cwd=_project_root(), capture_output=True, text=True)
    untracked = [line[3:].strip() for line in status_res.stdout.splitlines() if line.startswith("?? ")]
    if not diff_text and not untracked:
        raise OpError("No changes detected in git repository (working tree clean)")
    sections = []
    if diff_text:
        sections.append(f"```diff\n{diff_text}\n```")
    if untracked:
        untracked_list = "\n".join(f"- {p}" for p in untracked)
        sections.append(f"Untracked new files:\n{untracked_list}")
    changes_body = "\n\n".join(sections)
    prompt_body = (
        "Generate a concise, scoped conventional commit message for the following repository changes.\n\n"
        f"{changes_body}\n\n"
        "Output ONLY a single executable `code_exec` block:\n"
        "```code_exec\n"
        "COMMIT type(scope): concise summary\n"
        "```"
    )

    tokens = estimate_tokens(prompt_body)
    MAX_CLIPBOARD_TOKENS = 18000
    MAX_CLIPBOARD_BYTES = 75 * 1024

    dump_file = None

    if tokens > MAX_CLIPBOARD_TOKENS or len(prompt_body.encode("utf-8")) > MAX_CLIPBOARD_BYTES:
        from code_exec.plan.export import CONTEXT_DIR, STATE_DIR, ensure_git_exclude_entry
        ensure_git_exclude_entry(_project_root(), STATE_DIR)
        out_folder = _project_root() / CONTEXT_DIR
        out_folder.mkdir(parents=True, exist_ok=True)
        dump_path = out_folder / "COMMIT_DIFF.md"
        dump_path.write_text(prompt_body, encoding="utf-8")
        copied_file = set_clipboard_file(dump_path)
        if not copied_file:
            set_clipboard(prompt_body)
        dump_file = dump_path.relative_to(_project_root())
    else:
        set_clipboard(prompt_body)

    return prompt_body, tokens, dump_file


def _git_paths(*args: str) -> list[str]:
    result = subprocess.run(["git", *args], cwd=_project_root(), capture_output=True, text=True, check=True)
    return [path for path in result.stdout.split("\0") if path]


def uncommitted_paths() -> list[str]:
    """Every changed, new or deleted file below the project root that git does not ignore."""
    try:
        try:
            changed = _git_paths("diff", "HEAD", "--name-only", "--no-renames", "--relative", "-z")
        except subprocess.CalledProcessError:  # no commit yet
            changed = _git_paths("ls-files", "--cached", "-z")
        return list(dict.fromkeys(changed + _git_paths("ls-files", "--others", "--exclude-standard", "-z")))
    except (subprocess.CalledProcessError, OSError):
        return []


def perform_git_commit(message: str, paths: list[str]) -> tuple[bool, str]:
    try:
        if not paths:
            status_res = subprocess.run(
                ["git", "status", "--porcelain"],
                cwd=_project_root(), capture_output=True, text=True, check=True
            )
            if not status_res.stdout.strip():
                return False, "No changes detected in git repository to commit."
            subprocess.run(["git", "add", "-A"], cwd=_project_root(), check=True)
            diff_cached = subprocess.run(
                ["git", "diff", "--cached", "--name-only"],
                cwd=_project_root(), capture_output=True, text=True, check=True
            )
            if not diff_cached.stdout.strip():
                return False, "No staged changes detected in repository."
            res = subprocess.run(
                ["git", "commit", "-m", message],
                cwd=_project_root(), capture_output=True, text=True, check=True
            )
            return True, res.stdout.strip()

        # `git add` refuses a file whose deletion is already staged.
        tracked = set(_git_paths("ls-files", "--cached", "-z", "--", *paths))
        addable = [path for path in paths if path in tracked or os.path.lexists(_project_root() / path)]
        if addable:
            subprocess.run(["git", "add", "--", *addable], cwd=_project_root(), check=True)
        diff_cached = subprocess.run(
            ["git", "diff", "--cached", "--name-only", "--", *paths],
            cwd=_project_root(), capture_output=True, text=True, check=True
        )
        if not diff_cached.stdout.strip():
            return False, "No staged changes detected for modified files."
        res = subprocess.run(
            ["git", "commit", "-m", message, "--", *paths],
            cwd=_project_root(), capture_output=True, text=True, check=True
        )
        return True, res.stdout.strip()
    except subprocess.CalledProcessError as exc:
        err = exc.stderr.strip() if exc.stderr else (exc.stdout.strip() if exc.stdout else str(exc))
        return False, err
    except OSError as exc:
        return False, str(exc)
