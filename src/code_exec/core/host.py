"""
src/code_exec/core/host.py - Clipboard and project root, resolved through the public CLI module.
"""
from __future__ import annotations

from pathlib import Path


def get_clipboard() -> str:
    """Resolve through the public CLI module to preserve its patch points."""
    import code_exec.cli as code_exec

    return code_exec.get_clipboard()


def set_clipboard(text: str) -> None:
    """Resolve through the public CLI module to preserve its patch points."""
    import code_exec.cli as code_exec

    code_exec.set_clipboard(text)


def set_clipboard_file(path: Path) -> bool:
    """Resolve through the public CLI module to preserve its patch points."""
    import code_exec.cli as code_exec

    return code_exec.set_clipboard_file(path)


def _project_root() -> Path:
    """Read the active root from the public CLI module for compatibility."""
    import code_exec.cli as code_exec

    return code_exec.ROOT
