"""
code_exec_settings.py - The permission mode and saved command approvals.

Kept in the user's config folder, never in the project, so a plan or a cloned
repository cannot give itself permissions.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

MODES = ("auto", "ask", "plan")
DEFAULT_MODE = "auto"
SAFE_MODE = "ask"  # used whenever a setting is unreadable or invalid


def config_dir() -> Path:
    override = os.environ.get("CODE_EXEC_CONFIG_DIR")
    return Path(override) if override else Path.home() / ".config" / "code_exec"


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


def resolve_mode(flag: str | None, interactive: bool) -> tuple[str, str]:
    """
    Return (mode, source). The first one set wins: --mode, CODE_EXEC_MODE, the
    saved setting, then the default. Without a terminal the default is not
    enough to apply anything on its own: it falls back to ask.
    """
    if flag:
        return flag, "flag"
    env = os.environ.get("CODE_EXEC_MODE", "").strip().lower()
    if env:
        return (env if env in MODES else SAFE_MODE), "env"
    data = _load()
    if data is None:
        return SAFE_MODE, "unreadable"
    if "mode" in data:
        return (data["mode"] if data["mode"] in MODES else SAFE_MODE), "saved"
    return (DEFAULT_MODE if interactive else SAFE_MODE), "default"


def save_mode(mode: str) -> bool:
    if mode not in MODES:
        return False
    return _update(lambda data: data.update(mode=mode))


def allowed_commands(root: Path) -> frozenset[str]:
    data = _load() or {}
    try:
        saved = data["projects"][str(root)]["allow"]
    except (KeyError, TypeError):
        return frozenset()
    if not isinstance(saved, list):
        return frozenset()
    return frozenset(item for item in saved if isinstance(item, str))


def remember_commands(root: Path, commands: list[str]) -> bool:
    """Save exact command lines the user does not want to be asked about again."""
    def change(data: dict) -> None:
        project = data.setdefault("projects", {}).setdefault(str(root), {})
        project["allow"] = sorted(set(project.get("allow", [])) | set(commands))

    return _update(change)


def take_default_notice() -> bool:
    """True once: the first time the default mode is used."""
    data = _load()
    if data is None or data.get("auto_notice_shown"):
        return False
    return _update(lambda d: d.update(auto_notice_shown=True))
