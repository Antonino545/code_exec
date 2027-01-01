"""
src/code_exec/core/settings.py - Saved command approvals and the bridge token.

Kept in the user's config folder, never in the project, so a plan or a cloned
repository cannot give itself permissions.
"""
from __future__ import annotations

import json
import os
import secrets
from pathlib import Path


def config_dir() -> Path:
    override = os.environ.get("CODE_EXEC_CONFIG_DIR")
    return Path(override) if override else Path.home() / ".config" / "code_exec"


def bridge_token() -> str:
    """The secret the browser extension sends to `code-exec serve`. Created on first use."""
    path = config_dir() / "bridge_token"
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        saved = path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        saved = ""
    if saved:
        return saved
    token = secrets.token_urlsafe(32)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(token + "\n")
    return token


def _settings_file() -> Path:
    return config_dir() / "settings.json"


def _load() -> dict | None:
    """Return the settings, {} when there are none, or None when unreadable."""
    try:
        data = json.loads(_settings_file().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _save(data: dict) -> None:
    path = _settings_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _update(change) -> bool:
    """Apply `change` to the settings. A corrupt file is left for the user to fix."""
    data = _load()
    if data is None:
        return False
    change(data)
    try:
        _save(data)
    except OSError:
        return False
    return True


def allowed_commands(root: Path) -> frozenset[str]:
    data = _load() or {}
    try:
        saved = data["projects"][str(root)]["allow"]
    except (KeyError, TypeError):
        return frozenset()
    if not isinstance(saved, list):
        return frozenset()
    return frozenset(item for item in saved if isinstance(item, str))


def allowed_ssh_hosts(root: Path) -> frozenset[str]:
    """Per-project SSH host allowlist stored in settings.json (never saves SSH commands)."""
    data = _load() or {}
    try:
        saved = data["projects"][str(root)]["ssh_hosts"]
    except (KeyError, TypeError):
        return frozenset()
    if not isinstance(saved, list):
        return frozenset()
    return frozenset(item.strip() for item in saved if isinstance(item, str) and item.strip())


def remember_commands(root: Path, commands: list[str]) -> bool:
    """Save exact command lines the user does not want to be asked about again."""
    def change(data: dict) -> None:
        project = data.setdefault("projects", {}).setdefault(str(root), {})
        project["allow"] = sorted(set(project.get("allow", [])) | set(commands))

    return _update(change)


_MAX_PROJECTS = 10


def saved_projects() -> list[Path]:
    """Folders chosen from the extension, the active one first."""
    saved = (_load() or {}).get("served")
    if not isinstance(saved, list):
        return []
    return [Path(item) for item in saved if isinstance(item, str) and item]


def remember_project(root: Path) -> bool:
    """Make `root` the folder a background server starts with."""
    def change(data: dict) -> None:
        older = [item for item in data.get("served", []) if item != str(root)]
        data["served"] = [str(root), *older][:_MAX_PROJECTS]

    return _update(change)
