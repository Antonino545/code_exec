from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

from code_exec.ui.terminal import ui

GITHUB_REPO = "Antonino545/code_exec"
GITHUB_API_URL = f"https://api.github.com/repos/{GITHUB_REPO}/commits/main"
GITHUB_RAW_BASE = f"https://raw.githubusercontent.com/{GITHUB_REPO}/main"

CORE_MODULES = [
    "code_exec.py",
    "src/code_exec/__init__.py",
    "src/code_exec/runtime/terminal_handoff.py",
    "src/code_exec/_version.py",
    "src/code_exec/cli.py",
    "src/code_exec/core/__init__.py",
    "src/code_exec/core/completions.py",
    "src/code_exec/core/errors.py",
    "src/code_exec/core/host.py",
    "src/code_exec/core/settings.py",
    "src/code_exec/core/types.py",
    "src/code_exec/core/updater.py",
    "src/code_exec/io/__init__.py",
    "src/code_exec/io/clipboard.py",
    "src/code_exec/io/fetch.py",
    "src/code_exec/io/fs.py",
    "src/code_exec/io/git.py",
    "src/code_exec/plan/__init__.py",
    "src/code_exec/plan/export.py",
    "src/code_exec/plan/extract.py",
    "src/code_exec/plan/fuzzy_review.py",
    "src/code_exec/plan/guards.py",
    "src/code_exec/plan/ignore.py",
    "src/code_exec/plan/matcher.py",
    "src/code_exec/plan/ops.py",
    "src/code_exec/plan/parser.py",
    "src/code_exec/plan/patch.py",
    "src/code_exec/plan/preflight.py",
    "src/code_exec/plan/sanitize.py",
    "src/code_exec/plan/similarity.py",
    "src/code_exec/plan/skeleton.py",
    "src/code_exec/plan/symbols.py",
    "src/code_exec/plan/syntax.py",
    "src/code_exec/runtime/__init__.py",
    "src/code_exec/runtime/autostart.py",
    "src/code_exec/runtime/execution.py",
    "src/code_exec/runtime/picker.py",
    "src/code_exec/runtime/policy.py",
    "src/code_exec/runtime/sandbox.py",
    "src/code_exec/runtime/serve.py",
    "src/code_exec/runtime/setup_page.py",
    "src/code_exec/runtime/watch.py",
    "src/code_exec/ui/__init__.py",
    "src/code_exec/ui/banner.py",
    "src/code_exec/ui/base.py",
    "src/code_exec/ui/keys.py",
    "src/code_exec/ui/mascot.py",
    "src/code_exec/ui/messages.py",
    "src/code_exec/ui/notify.py",
    "src/code_exec/ui/prompts.py",
    "src/code_exec/ui/terminal.py",
    "skills/code-exec/SKILL.md",
    "pyproject.toml",
]


def fetch_latest_commit_metadata() -> dict[str, str]:
    req = urllib.request.Request(
        GITHUB_API_URL,
        headers={
            "User-Agent": "code-exec-updater",
            "Accept": "application/vnd.github.v3+json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Failed to connect to GitHub API: {exc}") from None

    commit_data = payload.get("commit", {})
    author_data = commit_data.get("author", {})
    return {
        "sha": payload.get("sha", "")[:7],
        "full_sha": payload.get("sha", ""),
        "message": commit_data.get("message", "").split("\n")[0],
        "author": author_data.get("name", "Unknown"),
        "date": author_data.get("date", ""),
    }


def get_local_commit_sha(directory: Path) -> str | None:
    git_dir = directory / ".git"
    if git_dir.exists():
        try:
            res = subprocess.run(
                ["git", "rev-parse", "--short", "HEAD"],
                cwd=directory,
                capture_output=True,
                text=True,
                check=True,
            )
            return res.stdout.strip()
        except Exception:
            return None
    return None


def _upgrade_with(command: list[str], label: str, error_code: str) -> bool:
    """Upgrades a packaged install through the tool that owns it."""
    c = ui.palette
    print(c.paint(f"  Detected {label} environment. Upgrading via {label}...", c.SLATE))
    try:
        res = subprocess.run([*command, "code-exec"], capture_output=True, text=True, check=True)
    except Exception as exc:
        ui.error(f"ERR|{error_code}|{exc}")
        return False
    print(c.paint(f"  ✔ {res.stdout.strip()}", c.GREEN))
    print(c.paint("\n  ✨ code-exec successfully updated!\n", c.GREEN, bold=True))
    return True


def _update_git_checkout(install_dir: Path) -> str:
    """Move a git checkout to origin/main, even after main was force-pushed."""

    def git(*args: str) -> str:
        res = subprocess.run(
            ["git", *args], cwd=install_dir, capture_output=True, text=True, check=True,
            stdin=subprocess.DEVNULL, timeout=60,
        )
        return res.stdout.strip()

    git("fetch", "origin", "main")
    try:
        return git("merge", "--ff-only", "FETCH_HEAD")
    except subprocess.CalledProcessError:
        # Only the installer's own copy may drop its history; any other checkout
        # can hold the user's commits.
        managed = [Path(os.environ.get("CODE_EXEC_DIR") or Path.home() / ".code_exec_app")]
        if os.environ.get("LOCALAPPDATA"):
            managed.append(Path(os.environ["LOCALAPPDATA"]) / "code-exec")  # install.ps1
        if install_dir.resolve() not in [path.resolve() for path in managed] or git("status", "--porcelain", "--untracked-files=no"):
            raise
    return git("reset", "--keep", "FETCH_HEAD")


def update_checkout(install_dir: Path | None = None) -> str:
    """Update without asking, for the extension button. Returns what happened."""
    install_dir = install_dir or Path(__file__).resolve().parents[3]
    if not (install_dir / ".git").exists():
        raise RuntimeError("Not a git install: run `code-exec update` in a terminal.")

    def head(*args: str) -> str:
        return subprocess.run(
            ["git", "rev-parse", *args, "HEAD"], cwd=install_dir, capture_output=True,
            text=True, check=True, timeout=10,
        ).stdout.strip()

    try:
        branch = head("--abbrev-ref")
        if branch != "main":
            return f"On branch {branch}: not updated."
        before = head("--short")
        _update_git_checkout(install_dir)
        after = head("--short")
    except subprocess.CalledProcessError as exc:
        raise RuntimeError((exc.stderr or str(exc)).strip()) from exc
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError(str(exc)) from exc
    return f"Already up to date ({after})." if before == after else f"Updated {before} → {after}."


def update_code_exec(target_dir: Path | None = None) -> bool:
    c = ui.palette
    install_dir = target_dir or Path(__file__).resolve().parents[3]

    print(c.paint(f"\n  📡 Checking for updates from https://github.com/{GITHUB_REPO} (main)...", c.SLATE))

    try:
        remote = fetch_latest_commit_metadata()
    except Exception as exc:
        ui.error(f"ERR|UPDATE_FAILED|{exc}")
        return False

    local_sha = get_local_commit_sha(install_dir)

    print(f"  Latest remote commit : {c.paint(remote['sha'], c.CYAN, bold=True)} ({remote['date'][:10]})")
    print(f"  Author               : {c.paint(remote['author'], c.WHITE)}")
    print(f"  Message              : {c.paint(remote['message'], c.WHITE, bold=True)}")
    if local_sha:
        print(f"  Current local commit : {c.paint(local_sha, c.AMBER)}")

    if local_sha and local_sha == remote["sha"]:
        print(c.paint(f"\n  ✔ code-exec is already up to date at commit {local_sha}!\n", c.GREEN, bold=True))
        return True

    prompt = c.paint("\n❯ Update code-exec to this commit? [y/N]: ", c.CORAL, bold=True)
    try:
        ans = input(prompt).strip().lower()
    except (EOFError, KeyboardInterrupt):
        print()
        return False

    if ans not in {"y", "yes"}:
        print(c.paint("  Update cancelled.\n", c.SLATE))
        return False

    # Check if installed via pipx or uv tool
    if "pipx" in sys.prefix:
        return _upgrade_with(["pipx", "upgrade"], "pipx", "PIPX_UPGRADE_FAILED")
    # A path component, so a directory that merely contains "uv" does not match.
    if "uv" in Path(sys.prefix).parts:
        return _upgrade_with(["uv", "tool", "upgrade"], "uv tool", "UV_UPGRADE_FAILED")

    if (install_dir / ".git").exists():
        print(c.paint(f"  Updating git repository at {install_dir}...", c.SLATE))
        try:
            summary = _update_git_checkout(install_dir)
            print(c.paint(f"  ✔ {summary}", c.GREEN))
            print(c.paint(f"\n  ✨ code-exec successfully updated to {remote['sha']}!\n", c.GREEN, bold=True))
            return True
        except subprocess.CalledProcessError as exc:
            ui.error(f"ERR|GIT_PULL_FAILED|{exc.stderr or exc}")
            return False

    if not (install_dir / "code_exec.py").is_file():
        ui.error(f"ERR|UPDATE_FAILED|Installed with pip. Update with: pip install --upgrade git+https://github.com/{GITHUB_REPO}")
        return False

    print(c.paint("  Downloading updated modules to staging directory...", c.SLATE))
    with tempfile.TemporaryDirectory() as tmp_dir:
        staging_dir = Path(tmp_dir)
        downloaded = {}
        for mod in CORE_MODULES:
            file_url = f"{GITHUB_RAW_BASE}/{mod}"
            try:
                req = urllib.request.Request(file_url, headers={"User-Agent": "code-exec-updater"})
                with urllib.request.urlopen(req, timeout=10) as resp:
                    content = resp.read().decode("utf-8")
                staging_file = staging_dir / mod
                staging_file.parent.mkdir(parents=True, exist_ok=True)
                staging_file.write_text(content, encoding="utf-8")
                downloaded[mod] = staging_file
                print(f"      Downloaded {mod}")
            except Exception as exc:
                ui.error(f"ERR|DOWNLOAD_FAILED|Could not update {mod}: {exc}")
                return False

        # Atomically copy all validated files into the install directory
        for mod, staging_file in downloaded.items():
            target_path = install_dir / mod
            target_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(staging_file, target_path)
            print(f"      Updated {mod}")

    print(c.paint(f"\n    code-exec successfully updated to {remote['sha']}!\n", c.GREEN, bold=True))
    return True
