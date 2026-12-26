"""
src/code_exec/core/host.py - Clipboard and project root, resolved through the public CLI module.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Iterator

_ACTIVE_ROOT: ContextVar[Path | None] = ContextVar("code_exec_active_root", default=None)


def active_root_override() -> Path | None:
    """Return the thread/context-scoped project root, if one is active."""
    return _ACTIVE_ROOT.get()


@contextmanager
def use_project_root(root: Path) -> Iterator[Path]:
    """Temporarily bind the active project root for the current execution context."""
    resolved = root.resolve()
    token = _ACTIVE_ROOT.set(resolved)
    try:
        yield resolved
    finally:
        _ACTIVE_ROOT.reset(token)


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
    """Read the context-scoped root if set, otherwise the public CLI module root."""
    override = _ACTIVE_ROOT.get()
    if override is not None:
        return override
    import code_exec.cli as code_exec

    return code_exec.ROOT
