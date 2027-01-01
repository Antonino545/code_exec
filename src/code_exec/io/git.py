"""
src/code_exec/io/git.py - Commit-message prompt.
"""
from __future__ import annotations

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
        "RUN git add -A && git commit -m 'type(scope): concise summary'\n"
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
