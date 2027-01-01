"""
src/code_exec/runtime/policy.py - Decide what runs without asking.

Fixed rules, no guessing. A command is one of:

    allow   a recognised tool that does not change the project; runs sandboxed
    remember  not recognised; asks, and the answer can be saved
    risky   network, destructive or shell syntax; asks every time
    (block) forbidden commands raise in validate_run_command

The token rules only choose whether to ask. The sandbox is what limits a
command that runs without asking.
"""
from __future__ import annotations

import shlex
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from code_exec.runtime.sandbox import validate_run_command
from code_exec.core.types import (
    PROTECTED_FILE_EXACT,
    PROTECTED_SUFFIXES,
    SHELL_CHAINING_OPERATORS,
    Operation,
)

ALLOW, REMEMBER, RISKY = "allow", "remember", "risky"
# `RUN --net <command>`: ask first, then run outside the sandbox, so with network.
NETWORK_FLAG = "--net "
# `RUN --terminal <command>`: ask first, then run in a Terminal window, for passwords.
TERMINAL_FLAG = "--terminal "

_NETWORK = {"curl", "wget", "ssh", "scp", "sftp", "rsync", "ftp", "nc", "gh", "docker", "kubectl", "npx", "brew"}
_DESTRUCTIVE = {
    "rm", "rmdir", "mv", "cp", "ln", "shred", "truncate", "dd", "tee", "chmod", "chown",
    "kill", "pkill", "killall", "xargs", "find", "sed",
}
_WRAPPERS = {"env", "sh", "bash", "zsh", "fish", "nohup", "nice", "timeout", "time", "open", "osascript", "launchctl", "eval", "exec"}
_INSTALLERS = {"pip", "pip3", "npm", "pnpm", "yarn", "cargo", "go", "gem", "apt", "poetry", "uv"}
_INSTALL_VERBS = {"install", "add", "ci", "i", "remove", "uninstall", "update", "upgrade", "publish", "get", "clean", "sync"}
_GIT_READ_ONLY = {"status", "diff", "log", "show", "blame", "ls-files"}
_READERS = {"ls", "cat", "head", "tail", "wc", "grep", "rg", "pwd", "echo"}
_PY_MODULES = {"pytest", "unittest", "mypy", "ruff", "flake8", "black", "compileall", "py_compile"}
_SCRIPT_NAMES = {"test", "lint", "build", "check", "typecheck"}
# Options that write files or start other programs.
_UNSAFE_OPTIONS = ("--fix", "--write", "--output", "--ext-diff", "--exec", "--pre", "--in-place", "--delete", "-delete", "-exec")

# Files that other tools execute on their own, so editing them is never silent.
_AUTORUN_FILES = {".code-exec-verify", ".envrc", ".pre-commit-config.yaml", "jenkinsfile", ".vscode/tasks.json"}
_AUTORUN_DIRS = (".husky", ".githooks", ".circleci", ".github")


def _is_outside(word: str) -> bool:
    """An argument that may point outside the project."""
    value = word.split("=", 1)[-1] if word.startswith("-") else word
    return value.startswith(("/", "~")) or ".." in Path(value).parts


def _is_secret(word: str) -> bool:
    name = Path(word).name.lower()
    return name in PROTECTED_FILE_EXACT or name.startswith(".env") or name.endswith(tuple(PROTECTED_SUFFIXES))


def _reads_broadly(command: str, words: list[str]) -> bool:
    """Wildcards and recursive searches can reach .env or leave the project."""
    if any(mark in command for mark in "*?[{"):
        return True
    flags = [w for w in words[1:] if w.startswith("-")]
    if words[0] == "grep":
        return any(f in {"--recursive", "--dereference-recursive"} or (not f.startswith("--") and set("rR") & set(f)) for f in flags)
    if words[0] == "rg":
        return any(f in {"--hidden", "--no-ignore", "--unrestricted"} or f.startswith(("-u", "-.")) for f in flags)
    return False


def _mutates_project(words: list[str]) -> bool:
    """Formatters rewrite files that `code-exec undo` does not track."""
    check = "--check" in words
    if words[0] == "black" or words[:3] in (["python", "-m", "black"], ["python3", "-m", "black"]):
        return not check
    if "format" in words[:4] and "ruff" in words[:3]:
        return not check
    if words[:2] in (["cargo", "fmt"], ["go", "fmt"]):
        return not check
    return False


def _is_recognised(words: list[str]) -> bool:
    head, rest = words[0], words[1:]
    verb = rest[0] if rest else ""

    if head in {"pytest", "unittest", "mypy", "flake8", "ruff", "black", "tsc", "eslint", "prettier"}:
        return head != "prettier" or "--check" in rest
    if head in _READERS:
        return True
    if head == "git":
        return verb in _GIT_READ_ONLY
    if head in {"python", "python3"}:
        return len(rest) >= 2 and rest[0] == "-m" and rest[1] in _PY_MODULES
    if head == "node":
        return verb == "--test"
    if head in {"npm", "pnpm", "yarn"}:
        if verb in {"test", "t"}:
            return True
        if verb in {"run", "run-script"}:
            return len(rest) > 1 and rest[1] in _SCRIPT_NAMES
        return head == "yarn" and verb in _SCRIPT_NAMES
    if head == "make":
        return bool(rest) and all(arg in _SCRIPT_NAMES for arg in rest if not arg.startswith("-"))
    if head == "cargo":
        return verb in {"build", "test", "check", "clippy", "fmt"}
    if head == "go":
        return verb in {"build", "test", "vet", "fmt"}
    return False


def classify_command(command: str) -> tuple[str, str]:
    """Return (verdict, reason). Raises OpError for forbidden commands."""
    validate_run_command(command)
    if command.startswith(TERMINAL_FLAG):
        return RISKY, "opens a Terminal window, where sudo can get administrator rights"
    if command.startswith(NETWORK_FLAG):
        return RISKY, "wants network access"
    if any(op in command for op in (*SHELL_CHAINING_OPERATORS, "\x00", "%", "^")):
        return RISKY, "uses shell syntax"
    try:
        words = shlex.split(command)
    except ValueError:
        return RISKY, "cannot be parsed"
    if not words:
        return RISKY, "cannot be parsed"

    head, verb = words[0], words[1] if len(words) > 1 else ""
    if "=" in head or head in _WRAPPERS:
        return RISKY, "starts another shell or program"
    if head in _NETWORK or (head == "git" and verb in {"clone", "fetch", "pull", "push", "submodule"}):
        return RISKY, "uses the network"
    is_pip_module = head in {"python", "python3"} and words[1:3] == ["-m", "pip"]
    if is_pip_module or (head in _INSTALLERS and verb in _INSTALL_VERBS):
        return RISKY, "installs or changes packages"
    if Path(head).name in _DESTRUCTIVE:
        return RISKY, "can delete or overwrite files"
    if head == "git" and verb not in _GIT_READ_ONLY:
        return RISKY, "changes git state"
    if any(_is_outside(word) for word in words[1:]):
        return RISKY, "reaches outside the project"
    if any(_is_secret(word) for word in words[1:]):
        return RISKY, "reads a secrets file"
    if any(word.startswith(_UNSAFE_OPTIONS) for word in words[1:]) or _mutates_project(words):
        return RISKY, "rewrites files or starts programs"
    if head in _READERS and _reads_broadly(command, words):
        return RISKY, "may read files you did not name, including secrets"
    if _is_recognised(words):
        return ALLOW, ""
    return REMEMBER, "not a recognised tool"


def validate_ssh_operation(
    op: Operation,
    allowed_hosts: frozenset[str] | set[str] | tuple[str, ...] = (),
) -> tuple[str, str, bool]:
    """Validate an explicit SSH operation and return (host, command, elevated)."""
    if len(op.args) < 3:
        raise ValueError("SSH operation requires (host, elevated, command)")
    host = str(op.args[0]).strip()
    elevated = bool(op.args[1])
    command = str(op.args[2]).strip()
    if not host or not command:
        raise ValueError("SSH operation requires non-empty host and command")
    if host.startswith("-"):
        raise ValueError("SSH host cannot start with '-'")
    if allowed_hosts and host not in allowed_hosts:
        raise ValueError(f"SSH host '{host}' is not in the allowed hosts list")
    return host, command, elevated


def file_risk(op: Operation, root: Path) -> str:
    """Why this file operation needs approval, or '' when it is safe to undo."""
    if op.command in {"RUN", "COMMIT", "FETCH"} or not op.args:
        return ""
    paths = [str(op.args[0])]
    if op.command in {"MOVE", "COPY", "RENAME"} and len(op.args) > 1:
        paths.append(str(op.args[1]))

    for raw in paths:
        try:
            relative = (root / raw).resolve().relative_to(root.resolve()).as_posix().lower()
        except (ValueError, OSError, RuntimeError):
            continue  # safe_path rejects it during validation
        if relative in _AUTORUN_FILES or any(
            relative == folder or relative.startswith(folder + "/") for folder in _AUTORUN_DIRS
        ):
            return "edits a file that tools run automatically"
    if op.command == "DELETE" and (root / paths[0]).is_dir():
        return "deletes a whole folder"
    return ""


@dataclass
class Assessment:
    """What a plan needs the user to approve."""

    asks: list[tuple[str, str]] = field(default_factory=list)  # (what, why)
    commands: list[str] = field(default_factory=list)          # approved by answering yes
    rememberable: list[str] = field(default_factory=list)


def assess(
    operations: list[Operation],
    root: Path,
    remembered: frozenset[str] = frozenset(),
    sandbox_ok: bool = True,
    allowed_ssh_hosts: frozenset[str] | set[str] | tuple[str, ...] = (),
) -> Assessment:
    result = Assessment()
    for op in operations:
        if op.command == "SSH":
            host, command, elevated = validate_ssh_operation(op, allowed_ssh_hosts)
            label = f"SSH {host} --sudo -- {command}" if elevated else f"SSH {host} -- {command}"
            reason = "elevated remote command (sudo; never remembered)" if elevated else "remote SSH command (never remembered)"
            result.asks.append((label, reason))
            result.commands.append(command)
            continue
        if op.command != "RUN":
            reason = file_risk(op, root)
            if reason:
                result.asks.append((f"{op.command} {op.args[0]}", reason))
            continue

        command = str(op.args[0])
        verdict, reason = classify_command(command)
        if command in remembered:
            continue
        if verdict == ALLOW:
            if sandbox_ok:
                continue
            verdict, reason = RISKY, "no sandbox is available on this system"
        result.asks.append((f"RUN {command}", reason or "needs approval"))
        result.commands.append(command)
        if verdict == REMEMBER:
            result.rememberable.append(command)
    return result
