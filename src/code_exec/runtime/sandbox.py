from __future__ import annotations

import os
import re
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

from code_exec.core.types import (
    ALLOWED_RUN_COMMAND_PREFIXES,
    FORBIDDEN_RUN_SUBSTRINGS,
    SHELL_CHAINING_OPERATORS,
    OpError,
)


def build_sandboxed_command(command: str, needs_prompt: bool) -> tuple[str, dict[str, str] | None]:
    """Wraps unvetted generic commands in OS-level sandboxing (dropping network where supported, unless command needs network)."""
    if not needs_prompt:
        return command, None

    try:
        words = shlex.split(command)
    except ValueError:
        words = []
    is_network_cmd = bool(words) and (
        words[0] in {"curl", "wget"}
        or tuple(words[:2]) in {
            ("git", "clone"), ("pip", "install"), ("pip3", "install"),
            ("npm", "install"), ("npm", "ci"),
            ("pnpm", "install"), ("pnpm", "add"),
            ("yarn", "install"), ("yarn", "add"),
        }
        or tuple(words[:4]) in {("python", "-m", "pip", "install"), ("python3", "-m", "pip", "install")}
    )
    if is_network_cmd:
        # User explicitly approved a network command in the interactive terminal prompt.
        # Allow network traffic to proceed.
        return command, None

    extra_env = None
    actual_cmd = command

    if sys.platform.startswith("linux"):
        actual_cmd = f"unshare -r -n -- /bin/sh -c {shlex.quote(command)}"
    elif sys.platform == "darwin":
        actual_cmd = f"sandbox-exec -p '(version 1) (allow default) (deny network-outbound)' /bin/sh -c {shlex.quote(command)}"
    elif sys.platform == "win32":
        extra_env = {
            "HTTP_PROXY": "http://127.0.0.1:0",
            "HTTPS_PROXY": "http://127.0.0.1:0",
            "ALL_PROXY": "http://127.0.0.1:0",
            "NO_PROXY": "",
        }
        escaped_cmd = command.replace('"', '""')
        actual_cmd = f'powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Restricted -Command "{escaped_cmd}"'

    return actual_cmd, extra_env


_SECRET_DIRS = (".ssh", ".aws", ".gnupg", ".azure", ".kube", ".docker", ".config/gh", ".config/gcloud", "Library/Keychains")
_SECRET_FILES = (".netrc", ".npmrc", ".pypirc", ".git-credentials", ".config/code_exec/bridge_token")
_SECRET_ENV = re.compile(r"KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|COOKIE|AUTH_SOCK", re.IGNORECASE)
_sandbox_probe: dict[str, bool] = {}


def sandbox_available(root: Path) -> bool:
    """True when auto-allowed commands can be confined to the project."""
    resolved = root.resolve()
    home = Path.home().resolve()
    if resolved == home or resolved in home.parents:
        return False  # "writes stay in the project" would protect nothing
    if sys.platform == "darwin":
        probe = ["sandbox-exec", "-p", "(version 1) (allow default)", "/usr/bin/true"]
    elif sys.platform.startswith("linux"):
        probe = ["bwrap", "--ro-bind", "/", "/", "--unshare-net", "true"]
    else:
        return False
    key = sys.platform
    if key not in _sandbox_probe:
        try:
            done = subprocess.run(probe, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
            _sandbox_probe[key] = done.returncode == 0
        except (OSError, subprocess.SubprocessError):
            _sandbox_probe[key] = False
    return _sandbox_probe[key]


def _quote_sbpl(path: Path | str) -> str:
    escaped = str(path).replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _macos_profile(root: Path, home: Path) -> str:
    writable = " ".join(f"(subpath {_quote_sbpl(p)})" for p in (root, "/private/tmp", "/private/var/folders", "/dev"))
    locked = " ".join(f"(subpath {_quote_sbpl(root / name)})" for name in (".git", ".code_exec"))
    secrets = " ".join(
        [f"(subpath {_quote_sbpl(home / d)})" for d in _SECRET_DIRS]
        + [f"(literal {_quote_sbpl(home / f)})" for f in _SECRET_FILES]
    )
    return (
        "(version 1) (allow default)"
        " (deny network-outbound)"
        " (deny appleevent-send) (deny lsopen)"  # no launching programs outside the sandbox
        " (deny file-write*)"
        f" (allow file-write* {writable})"
        f" (deny file-write* {locked})"
        ' (deny file-write* (regex #"/\\.env(\\.[^/]*)?$"))'
        f" (deny file-read* {secrets})"
    )


def build_strict_command(command: str, root: Path) -> tuple[str, dict[str, str]]:
    """
    Wrap a command that runs without asking: no network, writes only inside the
    project and temp folders, no credential folders, no secrets in the
    environment. Returns (shell command, environment).
    """
    root = root.resolve()
    home = Path.home().resolve()
    env = {name: value for name, value in os.environ.items() if not _SECRET_ENV.search(name)}
    cache = str(Path(tempfile.gettempdir()) / "code_exec-cache")
    env.update(
        XDG_CACHE_HOME=cache,
        GOCACHE=str(Path(cache) / "go-build"),
        npm_config_cache=str(Path(cache) / "npm"),
    )

    if sys.platform == "darwin":
        profile = _macos_profile(root, home)
        return f"sandbox-exec -p {shlex.quote(profile)} /bin/sh -c {shlex.quote(command)}", env

    args = ["bwrap", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc",
            "--tmpfs", "/tmp", "--bind", str(root), str(root), "--unshare-net", "--die-with-parent"]
    for name in (".git", ".code_exec"):
        if (root / name).exists():
            args += ["--ro-bind", str(root / name), str(root / name)]
    for name in _SECRET_DIRS:
        if (home / name).is_dir():
            args += ["--tmpfs", str(home / name)]
    for name in _SECRET_FILES:
        if (home / name).is_file():
            args += ["--ro-bind", "/dev/null", str(home / name)]
    args += ["/bin/sh", "-c", command]
    return shlex.join(args), env


# Recursive delete of the filesystem root or the home folder: refused even with approval.
_WIPES_EVERYTHING = re.compile(
    r"\brm\s+(?:-\S+\s+)*-(?:[a-z]*r[a-z]*|-recursive)\s+(?:-\S+\s+)*[\"']?(?:/|~|\$HOME|\$\{HOME\})/?\*?[\"']?(?=\s*(?:$|[;&|]))",
    re.IGNORECASE,
)


def validate_run_command(cmd: str) -> bool:
    """
    Returns True if the command requires mandatory interactive confirmation, False if auto-allowed.
    Raises OpError only for empty commands or patterns no approval can allow (sudo, mkfs, rm -rf /, etc.).
    """
    trimmed = cmd.strip()
    if not trimmed:
        raise OpError("ERR|FORBIDDEN_COMMAND|empty command")

    cmd_lower = trimmed.lower()
    if _WIPES_EVERYTHING.search(trimmed):
        raise OpError(f"ERR|FORBIDDEN_COMMAND|{trimmed} - would delete the filesystem root or home folder")

    # Block destructive/dangerous patterns
    for forbidden in FORBIDDEN_RUN_SUBSTRINGS:
        if forbidden == "sudo" and trimmed.startswith("--terminal "):
            continue  # the user types the password in a Terminal window
        if forbidden.lower() in cmd_lower:
            hint = ". Use: RUN --terminal <command>" if forbidden == "sudo" else ""
            raise OpError(f"ERR|FORBIDDEN_COMMAND|{trimmed} - contains forbidden pattern '{forbidden}'{hint}")

    # Conservative on purpose: even quoted shell characters require approval.
    # Check the original input so stripping cannot hide newline commands.
    if any(op in cmd for op in (*SHELL_CHAINING_OPERATORS, "\x00")):
        return True
    if sys.platform == "win32" and any(marker in cmd for marker in ("%", "!", "^")):
        return True
    try:
        words = shlex.split(trimmed)
    except ValueError:
        return True

    # Match complete executable/subcommand tokens, never executable prefixes.
    automatic = (tuple(prefix.split()) for prefix in ALLOWED_RUN_COMMAND_PREFIXES)
    if any(tuple(words[:len(prefix)]) == prefix for prefix in automatic):
        if words[:2] == ["git", "diff"] and any(
            word == "--ext-diff" or word.startswith("--output") for word in words[2:]
        ):
            return True
        return False
    options = words[1:words.index("--")] if "--" in words else words[1:]
    if words and words[0] == "black" and "--check" in options:
        return False
    if words[:2] == ["ruff", "format"] and "--check" in options:
        return False

    # Any other command (python script, build tools, npm, custom scripts)
    # is permitted with explicit interactive user confirmation in terminal
    return True


def build_ssh_command(
    host: str,
    command: str,
    *,
    elevated: bool = False,
    tty: bool | None = None,
) -> list[str]:
    """Build an explicit ssh argv list after approval, bypassing local sandbox."""
    clean_host = host.strip()
    clean_cmd = command.strip()
    if not clean_host or clean_host.startswith("-"):
        raise OpError("ERR|INVALID_SSH_HOST|invalid SSH host")
    if not clean_cmd:
        raise OpError("ERR|FORBIDDEN_COMMAND|empty SSH command")

    use_tty = elevated if tty is None else tty
    args = ["ssh", "-o", "BatchMode=no"]
    if use_tty:
        args.append("-t")
    args.append(clean_host)
    remote_cmd = f"sudo -p '[sudo] password for %u: ' -- {clean_cmd}" if elevated else clean_cmd
    args.append(remote_cmd)
    return args
