from __future__ import annotations

from abc import ABC, abstractmethod
import json
import atexit
import os
import signal
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
from datetime import datetime
from pathlib import Path

from code_exec.runtime.policy import ALLOW, NETWORK_FLAG, TERMINAL_FLAG, classify_command
from code_exec.runtime.sandbox import (
    build_sandboxed_command,
    build_strict_command,
    sandbox_available,
    validate_run_command,
)
from code_exec.core.host import active_root_override
from code_exec.core.settings import config_dir
from code_exec.core.types import (
    CommandFailed,
    OpError,
    PROTECTED_FILE_EXACT,
    PROTECTED_NAMES,
    PROTECTED_SUFFIXES,
    ROOT,
    Unverifiable,
)
from code_exec.ui.terminal import emit_event, ui


BACKUP_ROOT = ROOT / ".code_exec" / "backups"
MAX_BACKUP_HISTORY = 5


def _current_root() -> Path:
    return active_root_override() or ROOT


def _current_backup_root() -> Path:
    override = active_root_override()
    return (override / ".code_exec" / "backups") if override is not None else BACKUP_ROOT

def _default_file_mode() -> int:
    umask = os.umask(0)
    os.umask(umask)
    return 0o666 & ~umask


NEW_FILE_MODE = _default_file_mode()

_ANSI_ESCAPE_RE = re.compile(
    r"\x1b(?:\][^\x07\x1b]*(?:\x07|\x1b\\)|\[[0-?]*[ -/]*[@-~]|[@-Z\\-_])"
)
_SPINNER_LINE_RE = re.compile(r"^\s*[⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏]\s+Running\b.*$")


def _sanitize_clipboard_output(text: str) -> str:
    """Strips ANSI escape sequences, carriage-return spinner frames, and extra blank lines."""
    cleaned = _ANSI_ESCAPE_RE.sub("", text)
    out_lines: list[str] = []
    for raw_line in cleaned.splitlines():
        final_segment = raw_line.split("\r")[-1]
        if _SPINNER_LINE_RE.match(final_segment):
            continue
        out_lines.append(final_segment.rstrip())
    collapsed = re.sub(r"\n{3,}", "\n\n", "\n".join(out_lines))
    return collapsed.strip()


def rel(path: Path) -> str:
    try:
        return path.relative_to(_current_root()).as_posix()
    except ValueError:
        return str(path)


def safe_path(value: str, *, follow_leaf: bool = True) -> Path:
    """
    Resolve a project-relative path, refusing anything outside the active root,
    the root itself, and protected names such as .git.
    """
    if not value or "\0" in value:
        raise OpError(f"ERR|INVALID_PATH|{value} - Empty or invalid path")

    current_root = _current_root()
    candidate = Path(os.path.normpath(os.path.join(current_root, value)))

    try:
        if follow_leaf:
            resolved = candidate.resolve()
        else:
            resolved = candidate.parent.resolve() / candidate.name
        relative = resolved.relative_to(current_root)
    except (ValueError, OSError, RuntimeError):
        raise OpError(f"ERR|INVALID_PATH|{value} - Path outside project: {value}") from None

    if not relative.parts:
        raise OpError(f"ERR|INVALID_PATH|{value} - Refusing to operate on the project root: {value!r}")

    if any(part.lower() in PROTECTED_NAMES for part in relative.parts):
        raise OpError(f"ERR|PROTECTED_PATH|{value} - Refusing to touch protected path: {value}")

    settings = config_dir().resolve()
    if resolved == settings or settings in resolved.parents:
        raise OpError(f"ERR|PROTECTED_PATH|{value} - Refusing to touch code-exec's own settings")

    # Guard sensitive and secret files
    file_name = resolved.name.lower()
    if file_name in PROTECTED_FILE_EXACT or any(file_name.endswith(ext) for ext in PROTECTED_SUFFIXES):
        raise OpError(f"ERR|FILE_PROTECTED|{value} - Refusing to touch sensitive credential/key file")

    # Guard CI/CD workflows
    rel_posix = relative.as_posix().lower()
    if rel_posix.startswith(".github/workflows/") or rel_posix == ".gitlab-ci.yml":
        raise OpError(f"ERR|FILE_PROTECTED|{value} - Refusing to touch CI/CD workflow definition")

    return resolved


def read_text(path: Path) -> str:
    """Read UTF-8 text without newline translation (CRLF stays CRLF)."""
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise OpError(f"Cannot read {rel(path)}: {exc.strerror or exc}") from None

    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        raise OpError(f"{rel(path)} is not valid UTF-8 text (binary file?)") from None


def atomic_write(path: Path, text: str, mode: int | None = None) -> None:
    """Write via a temp file in the same directory, then rename over target."""
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(text.encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, NEW_FILE_MODE if mode is None else mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def newline_style(text: str) -> str:
    """Dominant line ending of an existing file."""
    crlf = text.count("\r\n")
    return "\r\n" if crlf and crlf * 2 >= text.count("\n") else "\n"


def with_newlines(text: str, newline: str) -> str:
    clean = text.replace("\r\n", "\n")
    return clean if newline == "\n" else clean.replace("\n", newline)


def _remove(path: Path) -> None:
    if not os.path.lexists(path):
        return
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink()


class PlanFS(ABC):
    """
    What applying a plan needs from a filesystem. The dry run (VirtualFS) and the real
    run (RealFS) both implement it, so a missing method fails as soon as one is created.
    Callers validate paths with safe_path() before passing them in.
    """

    plan_originals: dict[Path, str]  # set by execute(): files as they were before the plan

    @abstractmethod
    def lexists(self, path: Path) -> bool: ...

    @abstractmethod
    def is_file(self, path: Path) -> bool: ...

    @abstractmethod
    def is_dir(self, path: Path) -> bool: ...

    @abstractmethod
    def read(self, path: Path) -> str: ...

    @abstractmethod
    def write(self, path: Path, text: str) -> None: ...

    @abstractmethod
    def mkdir(self, path: Path) -> None: ...

    @abstractmethod
    def touch(self, path: Path) -> None: ...

    @abstractmethod
    def chmod(self, path: Path, mode_str: str) -> None: ...

    @abstractmethod
    def delete(self, path: Path) -> None: ...

    @abstractmethod
    def copy(self, src: Path, dst: Path) -> None: ...

    @abstractmethod
    def move(self, src: Path, dst: Path) -> None: ...

    @abstractmethod
    def run(self, command: str) -> object: ...


class VirtualFS(PlanFS):
    """In-memory overlay on top of the real tree (never writes to disk)."""

    def __init__(self):
        self.state: dict[Path, tuple] = {}

    def _lookup(self, path: Path):
        if path in self.state:
            return self.state[path]
        for parent in path.parents:
            if self.state.get(parent) == ("gone",):
                return ("gone",)
        return None

    def lexists(self, path):
        entry = self._lookup(path)
        return os.path.lexists(path) if entry is None else entry[0] != "gone"

    def is_file(self, path):
        entry = self._lookup(path)
        return path.is_file() if entry is None else entry[0] in {"file", "bin"}

    def is_dir(self, path):
        entry = self._lookup(path)
        return path.is_dir() if entry is None else entry[0] == "dir"

    def read(self, path):
        entry = self._lookup(path)
        if entry is None:
            return read_text(path)
        if entry[0] == "file":
            return entry[1]
        raise OpError(f"{rel(path)} is not valid UTF-8 text (binary file?)")

    def _drop_children(self, path):
        for key in [k for k in self.state if path in k.parents]:
            del self.state[key]

    def _mkparents(self, directory):
        root = _current_root()
        current = root
        for part in directory.relative_to(root).parts:
            current = current / part
            if self.lexists(current):
                if not self.is_dir(current):
                    raise OpError(f"{rel(current)} exists but is not a directory")
            else:
                self.state[current] = ("dir",)

    def write(self, path, text):
        self._mkparents(path.parent)
        self.state[path] = ("file", text)

    def mkdir(self, path):
        self._mkparents(path)

    def touch(self, path):
        if not self.lexists(path):
            self.write(path, "")

    def chmod(self, path, mode_str):
        if not self.lexists(path):
            raise OpError(f"ERR|FILE_NOT_FOUND|{rel(path)}")

    def delete(self, path):
        self._drop_children(path)
        self.state[path] = ("gone",)

    def copy(self, src, dst):
        if self.is_dir(src):
            raise Unverifiable("a directory move/copy")
        try:
            entry = ("file", self.read(src))
        except OpError:
            entry = ("bin",)
        self._mkparents(dst.parent)
        self._drop_children(dst)
        self.state[dst] = entry

    def move(self, src, dst):
        self.copy(src, dst)
        self.delete(src)

    def run(self, command: str):
        pass


_running: set[subprocess.Popen] = set()
_active_procs_by_thread: dict[int, set[subprocess.Popen]] = {}
_stopped_threads: set[int] = set()
_interactive_stdin_threads: set[int] = set()
_active_stdin_by_thread: dict[int, subprocess.Popen] = {}
_procs_lock = threading.Lock()


def enable_thread_stdin(tid: int) -> None:
    with _procs_lock:
        _interactive_stdin_threads.add(tid)


def clear_thread_stdin(tid: int) -> None:
    with _procs_lock:
        _interactive_stdin_threads.discard(tid)
        _active_stdin_by_thread.pop(tid, None)


def is_thread_stdin_enabled(tid: int) -> bool:
    with _procs_lock:
        return tid in _interactive_stdin_threads


def send_thread_input(tid: int, text: str) -> bool:
    """Write interactive input (e.g. confirmations or passwords) to the active process of `tid`."""
    with _procs_lock:
        proc = _active_stdin_by_thread.get(tid)
    if proc is None or proc.stdin is None or proc.poll() is not None:
        return False
    try:
        proc.stdin.write(text)
        proc.stdin.flush()
        return True
    except (BrokenPipeError, OSError, ValueError):
        return False


def _register_running_proc(proc: subprocess.Popen) -> int:
    tid = threading.get_ident()
    with _procs_lock:
        _running.add(proc)
        _active_procs_by_thread.setdefault(tid, set()).add(proc)
        if proc.stdin is not None:
            _active_stdin_by_thread[tid] = proc
    return tid


def _unregister_running_proc(proc: subprocess.Popen, tid: int) -> None:
    with _procs_lock:
        _running.discard(proc)
        procs = _active_procs_by_thread.get(tid)
        if procs is not None:
            procs.discard(proc)
            if not procs:
                _active_procs_by_thread.pop(tid, None)
        if _active_stdin_by_thread.get(tid) is proc:
            _active_stdin_by_thread.pop(tid, None)


def stop_thread_commands(tid: int) -> bool:
    """Stop all active subprocesses started by `tid` and mark it as stopped."""
    with _procs_lock:
        _stopped_threads.add(tid)
        procs = list(_active_procs_by_thread.get(tid, ()))
    for proc in procs:
        _stop(proc)
    return bool(procs)


def clear_thread_stop(tid: int) -> None:
    with _procs_lock:
        _stopped_threads.discard(tid)


def is_thread_stopped(tid: int) -> bool:
    with _procs_lock:
        return tid in _stopped_threads


def _stop(proc: subprocess.Popen) -> None:
    """End a command and everything it started; the shell alone would leave its children running."""
    try:
        if hasattr(os, "killpg"):
            os.killpg(proc.pid, signal.SIGKILL)
        else:
            proc.kill()
    except OSError:
        pass  # already over


@atexit.register
def _stop_all() -> None:
    """Commands do not outlive code-exec, for example when the server is closed."""
    for proc in list(_running):
        _stop(proc)


class RealFS(PlanFS):
    """Applies operations for real and records how to undo each one."""

    def __init__(self, timeout: int, approved: frozenset = frozenset(),
                 remembered: frozenset = frozenset()):
        self.timeout = timeout
        self.approved = approved      # answered yes on the approval screen
        self.remembered = remembered  # "don't ask again" from earlier runs
        self.auto_ran: list[str] = []
        self.journal: list[tuple] = []
        self.backup_dir: Path | None = None
        self.ran_commands: list[str] = []
        self.ran_outputs: list[str] = []
        self._counter = 0

    def lexists(self, path):
        return os.path.lexists(path)

    def is_file(self, path):
        return path.is_file()

    def is_dir(self, path):
        return path.is_dir()

    def read(self, path):
        return read_text(path)

    def _slot(self) -> Path:
        if self.backup_dir is None:
            ts = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
            self.backup_dir = _current_backup_root() / ts
            self.backup_dir.mkdir(parents=True, exist_ok=True)
        self._counter += 1
        return self.backup_dir / str(self._counter)

    def _mkparents(self, directory: Path):
        missing = []
        current = directory
        while not os.path.lexists(current):
            missing.append(current)
            current = current.parent
        if not current.is_dir():
            raise OpError(f"{rel(current)} exists but is not a directory")
        for folder in reversed(missing):
            try:
                folder.mkdir()
            except OSError as exc:
                raise OpError(
                    f"Cannot create directory {rel(folder)}: {exc.strerror or exc}"
                ) from None
            self.journal.append(("rmdir", folder))

    def write(self, path, text):
        self._mkparents(path.parent)
        mode = None

        if os.path.lexists(path):
            slot = self._slot()
            try:
                shutil.copy2(path, slot)
            except OSError as exc:
                raise OpError(f"Cannot back up {rel(path)}: {exc.strerror or exc}") from None
            mode = stat.S_IMODE(path.stat().st_mode)
            self.journal.append(("restore", path, slot))
        else:
            self.journal.append(("remove", path))

        try:
            atomic_write(path, text, mode)
        except OSError as exc:
            raise OpError(f"Cannot write {rel(path)}: {exc.strerror or exc}") from None

    def mkdir(self, path):
        self._mkparents(path)

    def touch(self, path: Path):
        self._mkparents(path.parent)
        if not os.path.lexists(path):
            self.journal.append(("remove", path))
        path.touch()

    def chmod(self, path: Path, mode_str: str):
        if not os.path.lexists(path):
            raise OpError(f"ERR|FILE_NOT_FOUND|{rel(path)}")
        old_mode = stat.S_IMODE(path.stat().st_mode)
        self.journal.append(("chmod", path, old_mode))
        if mode_str in {"+x", "a+x", "u+x"}:
            new_mode = old_mode | 0o111
        elif mode_str in {"-x", "a-x"}:
            new_mode = old_mode & ~0o111
        else:
            try:
                new_mode = int(mode_str, 8)
            except ValueError:
                raise OpError(f"ERR|INVALID_MODE|Invalid chmod mode: {mode_str}")
        try:
            os.chmod(path, new_mode)
        except OSError as exc:
            raise OpError(f"Cannot chmod {rel(path)}: {exc}") from None

    def delete(self, path):
        slot = self._slot()
        try:
            shutil.move(str(path), str(slot))
        except (OSError, shutil.Error) as exc:
            raise OpError(f"Cannot delete {rel(path)}: {exc}") from None
        self.journal.append(("restore", path, slot))

    def move(self, src, dst):
        self._mkparents(dst.parent)
        try:
            shutil.move(str(src), str(dst))
        except (OSError, shutil.Error) as exc:
            raise OpError(f"Cannot move {rel(src)}: {exc}") from None
        self.journal.append(("move_back", dst, src))

    def copy(self, src, dst):
        self._mkparents(dst.parent)
        self.journal.append(("remove", dst))
        try:
            if src.is_dir():
                shutil.copytree(src, dst, symlinks=True)
            else:
                shutil.copy2(src, dst)
        except (OSError, shutil.Error) as exc:
            raise OpError(f"Cannot copy {rel(src)}: {exc}") from None

    def run(self, command: str):
        needs_prompt = validate_run_command(command)
        ui.command(command)
        # Asking about an allow-listed command must not change how it runs.
        custom = needs_prompt

        current_root = _current_root()
        remembered = command in self.remembered
        strict = False
        if command not in self.approved:
            if remembered:
                # Saved approvals skip the question, but stay confined when possible.
                strict = sandbox_available(current_root) and classify_command(command)[0] != "risky"
                needs_prompt = needs_prompt and not strict
            elif sandbox_available(current_root):
                strict = classify_command(command)[0] == ALLOW
                needs_prompt = not strict
            else:
                needs_prompt = True

        if needs_prompt and command not in self.approved and not remembered:
            if not sys.stdin.isatty():
                raise CommandFailed(f"Execution denied: interactive terminal approval required for: {command}")
            c = ui.palette
            print(c.paint("\n  ⚠️  SECURITY WARNING: Custom Execution Requested", c.AMBER, bold=True))
            try:
                ans = input(c.paint(f"  ❯ Allow '{command}' to execute? [y] Accept / [N] Deny: ", c.CORAL, bold=True)).strip().lower()
            except (EOFError, KeyboardInterrupt):
                ans = "n"
            if ans not in {"y", "yes", "accept", "a", "ok"}:
                raise CommandFailed(f"Execution denied by user for: {command}")

        shell_command = command.removeprefix(NETWORK_FLAG).strip()
        if strict:
            actual_cmd, run_env = build_strict_command(command, current_root)
            shown_cmd = f"{command} (sandboxed: no network, no writes outside the project)"
            self.auto_ran.append(command)
        elif custom:
            # Explicitly approved custom/risky commands (scripts, ./update, .sh, installs) may use the network.
            actual_cmd, run_env = shell_command, os.environ.copy()
            shown_cmd = actual_cmd
        else:
            actual_cmd, extra_env = build_sandboxed_command(command, custom)
            shown_cmd = actual_cmd
            run_env = os.environ.copy()
            if extra_env:
                run_env.update(extra_env)

        if command.startswith(TERMINAL_FLAG):
            from code_exec.runtime import terminal_handoff

            shown_cmd = command.removeprefix(TERMINAL_FLAG).strip()
            actual_cmd = shlex.join([sys.executable, terminal_handoff.__file__, shown_cmd])
        self.ran_commands.append(command if strict else actual_cmd)
        limit = self.timeout or None
        stream_env = dict(run_env) if run_env is not None else os.environ.copy()
        stream_env.setdefault("PYTHONUNBUFFERED", "1")
        # No editor can open here: `git commit` without -m or `git merge` must not hang.
        stream_env.setdefault("GIT_EDITOR", "true")

        chunks: list[str] = []
        timed_out = threading.Event()
        timer: threading.Timer | None = None
        interactive_stdin = is_thread_stdin_enabled(threading.get_ident())
        try:
            proc = subprocess.Popen(
                actual_cmd,
                shell=True,
                cwd=current_root,
                env=stream_env,
                stdin=subprocess.PIPE if interactive_stdin else subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                start_new_session=True,  # its own group, so that _stop ends all of it
            )
            tid = _register_running_proc(proc)
            emit_event("command", command=command)
            if limit:
                def _kill_on_timeout():
                    timed_out.set()
                    _stop(proc)

                timer = threading.Timer(limit, _kill_on_timeout)
                timer.daemon = True
                timer.start()

            try:
                if proc.stdout is not None:
                    if interactive_stdin:
                        try:
                            fd = proc.stdout.fileno()
                        except (AttributeError, OSError, ValueError):
                            fd = None
                        if fd is not None:
                            while True:
                                raw_chunk = os.read(fd, 1024)
                                if not raw_chunk:
                                    break
                                piece = raw_chunk.decode("utf-8", errors="replace")
                                chunks.append(piece)
                                sys.stdout.write(piece)
                                sys.stdout.flush()
                        else:
                            for line in proc.stdout:
                                chunks.append(line)
                                sys.stdout.write(line)
                                sys.stdout.flush()
                    else:
                        for line in proc.stdout:
                            chunks.append(line)
                            sys.stdout.write(line)
                            sys.stdout.flush()
                returncode = proc.wait()
            except KeyboardInterrupt:
                _stop(proc)
                proc.wait()
                raise
            finally:
                if proc.stdin is not None:
                    try:
                        proc.stdin.close()
                    except OSError:
                        pass
                if proc.stdout is not None:
                    proc.stdout.close()
                if timer is not None:
                    timer.cancel()
                _unregister_running_proc(proc, tid)
        except OSError as exc:
            raise CommandFailed(f"Cannot execute command: {shown_cmd}: {exc}") from None

        if timed_out.is_set():
            emit_event("command_end", exit_code=None)
            raise CommandFailed(
                f"Command timed out after {self.timeout}s: {shown_cmd}"
            ) from None

        if is_thread_stopped(threading.get_ident()):
            emit_event("command_end", exit_code=returncode)
            raise CommandFailed(f"Command stopped by user: {shown_cmd}") from None

        stdout_text = "".join(chunks)
        if stdout_text and not stdout_text.endswith("\n"):
            sys.stdout.write("\n")
            sys.stdout.flush()
        emit_event("command_end", exit_code=returncode)
        if stdout_text.strip():
            self.ran_outputs.append(stdout_text.strip())

        class _Result:
            pass

        result = _Result()
        result.returncode = returncode
        result.stdout = stdout_text

        combined_output = "\n\n".join(out for out in self.ran_outputs if out.strip())
        if combined_output.strip():
            try:
                from code_exec.plan.parser import set_clipboard
                clipboard_text = _sanitize_clipboard_output(combined_output.strip())
                set_clipboard(clipboard_text or combined_output.strip())
                c = ui.palette
                print(c.paint("  📋 Run output copied to clipboard!\n", c.AMBER, bold=True))
            except Exception:
                pass

        if getattr(result, "returncode", 0) != 0:
            err_msg = f"Command failed (exit {result.returncode}): {shown_cmd}"
            if isinstance(stdout_text, str) and stdout_text.strip():
                err_msg += f"\n\nOutput:\n{stdout_text.strip()}"
            raise CommandFailed(err_msg)

    def run_ssh(self, host: str, command: str, elevated: bool = False) -> dict:
        """Execute an explicit SSH command after approval (bypasses local sandbox, never logs stdin)."""
        from code_exec.runtime.sandbox import build_ssh_command

        argv = build_ssh_command(host, command, elevated=elevated)
        display_cmd = f"ssh {'-t ' if elevated else ''}{host} -- {'sudo ' if elevated else ''}{command}"
        ui.command(display_cmd)

        current_root = _current_root()
        limit = self.timeout or None
        env = os.environ.copy()
        env.setdefault("PYTHONUNBUFFERED", "1")
        # Never expose local secret env vars to remote wrappers.
        for key in list(env):
            if "PASSWORD" in key.upper() or "SECRET" in key.upper():
                env.pop(key, None)

        chunks: list[str] = []
        timed_out = threading.Event()
        timer: threading.Timer | None = None
        interactive_stdin = is_thread_stdin_enabled(threading.get_ident())
        self.ran_commands.append(display_cmd)

        try:
            proc = subprocess.Popen(
                argv,
                cwd=current_root,
                env=env,
                stdin=subprocess.PIPE if interactive_stdin else subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                start_new_session=True,
            )
            tid = _register_running_proc(proc)
            emit_event("command", command=display_cmd)
            if limit:
                def _kill_on_timeout():
                    timed_out.set()
                    _stop(proc)

                timer = threading.Timer(limit, _kill_on_timeout)
                timer.daemon = True
                timer.start()

            try:
                if proc.stdout is not None:
                    if interactive_stdin:
                        try:
                            fd = proc.stdout.fileno()
                        except (AttributeError, OSError, ValueError):
                            fd = None
                        if fd is not None:
                            while True:
                                raw_chunk = os.read(fd, 1024)
                                if not raw_chunk:
                                    break
                                piece = raw_chunk.decode("utf-8", errors="replace")
                                chunks.append(piece)
                                sys.stdout.write(piece)
                                sys.stdout.flush()
                        else:
                            for line in proc.stdout:
                                chunks.append(line)
                                sys.stdout.write(line)
                                sys.stdout.flush()
                    else:
                        for line in proc.stdout:
                            chunks.append(line)
                            sys.stdout.write(line)
                            sys.stdout.flush()
                returncode = proc.wait()
            except KeyboardInterrupt:
                _stop(proc)
                proc.wait()
                raise
            finally:
                if proc.stdin is not None:
                    try:
                        proc.stdin.close()
                    except OSError:
                        pass
                if proc.stdout is not None:
                    proc.stdout.close()
                if timer is not None:
                    timer.cancel()
                _unregister_running_proc(proc, tid)
        except OSError as exc:
            raise CommandFailed(f"Cannot execute SSH command: {display_cmd}: {exc}") from None

        if timed_out.is_set():
            emit_event("command_end", exit_code=None)
            raise CommandFailed(f"SSH command timed out after {self.timeout}s: {display_cmd}") from None

        if is_thread_stopped(threading.get_ident()):
            emit_event("command_end", exit_code=returncode)
            raise CommandFailed(f"SSH command stopped by user: {display_cmd}") from None

        stdout_text = "".join(chunks)
        if stdout_text and not stdout_text.endswith("\n"):
            sys.stdout.write("\n")
            sys.stdout.flush()
        emit_event("command_end", exit_code=returncode)

        if returncode != 0:
            err_msg = f"SSH command failed (exit {returncode}): {display_cmd}"
            if stdout_text.strip():
                err_msg += f"\n\nOutput:\n{stdout_text.strip()}"
            raise CommandFailed(err_msg)

        return {
            "host": host,
            "command": command,
            "elevated": elevated,
            "exit_code": returncode,
            "undoable": False,
        }

    def rollback(self) -> list[str]:
        errors = []
        while self.journal:
            entry = self.journal[-1]
            kind, path = entry[0], entry[1]
            try:
                _restore_entry(kind, path, entry[2] if len(entry) > 2 else None)
                self.journal.pop()
            except Exception as exc:
                errors.append(f"{kind} {rel(path)}: {exc}")
                # Earlier entries can depend on this restoration. Preserve
                # them and their backup slots for recovery in the same order.
                break
        return errors

    def save_backup_manifest(self, *, recovery_required: bool = False) -> None:
        """Persists rollback manifest to disk to allow subsequent `undo` commands."""
        if not self.journal:
            return
        if self.backup_dir is None:
            self._slot()  # CREATE-only plans still need an undo manifest.
        manifest_entries = []
        for entry in self.journal:
            item = {"kind": entry[0], "path": rel(entry[1])}
            if len(entry) > 2:
                if isinstance(entry[2], Path):
                    try:
                        item["slot"] = str(entry[2].relative_to(self.backup_dir))
                    except ValueError:
                        item["slot"] = rel(entry[2])
                else:
                    item["slot"] = str(entry[2])
            manifest_entries.append(item)

        manifest_data = {
            "timestamp": datetime.now().isoformat(),
            "journal": manifest_entries,
            "ran_commands": self.ran_commands,
            "recovery_required": recovery_required,
        }
        manifest_file = self.backup_dir / "manifest.json"
        atomic_write(manifest_file, json.dumps(manifest_data, indent=2))

        # Prune older backups beyond MAX_BACKUP_HISTORY
        try:
            backups = []
            for directory in _current_backup_root().iterdir():
                if not directory.is_dir():
                    continue
                try:
                    previous = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue  # Unreadable recovery data must not be pruned.
                if isinstance(previous, dict) and not previous.get("undo_started") and not previous.get("recovery_required"):
                    backups.append(directory)
            backups.sort(key=lambda d: d.name)
            while len(backups) > MAX_BACKUP_HISTORY:
                oldest = backups.pop(0)
                shutil.rmtree(oldest, ignore_errors=True)
        except OSError:
            pass

    def cleanup(self):
        if self.backup_dir is not None:
            shutil.rmtree(self.backup_dir, ignore_errors=True)
            self.backup_dir = None


def _restore_entry(kind: str, path: Path, slot=None) -> None:
    """Restore one journal entry, retaining snapshots until recovery succeeds."""
    if kind == "rmdir":
        if os.path.lexists(path):
            path.rmdir()
    elif kind == "remove":
        _remove(path)
    elif kind == "restore":
        if slot is None or not os.path.lexists(slot):
            raise OpError(f"Required backup content missing for {rel(path)}")
        _remove(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        if slot.is_dir() and not slot.is_symlink():
            shutil.copytree(slot, path, symlinks=True)
        else:
            shutil.copy2(slot, path, follow_symlinks=False)
    elif kind == "move_back":
        if slot is None or not os.path.lexists(path):
            raise OpError(f"Required moved path missing: {rel(path)}")
        if os.path.lexists(slot):
            raise OpError(f"Cannot restore move over existing path: {rel(slot)}")
        slot.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(path), str(slot))
    elif kind == "chmod":
        os.chmod(path, int(slot))
    else:
        raise OpError(f"Unknown backup operation: {kind}")


def _saved_backups() -> list[Path]:
    """Backups that can be undone, oldest first."""
    backup_root = _current_backup_root()
    if not backup_root.exists():
        return []
    return sorted(
        (d for d in backup_root.iterdir() if d.is_dir() and (d / "manifest.json").exists()),
        key=lambda d: d.name,
    )


def peek_undo() -> tuple[str, list[str]] | None:
    """(backup name, paths) that the next undo would touch, or None if it cannot tell."""
    backups = _saved_backups()
    if not backups:
        return None
    try:
        data = json.loads((backups[-1] / "manifest.json").read_text(encoding="utf-8"))
        paths = [str(item["path"]) for item in data["journal"] if not item.get("done")]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None  # undo_last_run reports what is wrong with it
    return backups[-1].name, list(dict.fromkeys(paths))


def undo_last_run() -> tuple[bool, str]:
    """Revert the newest saved plan, safely resuming a partial undo."""
    if not _current_backup_root().exists():
        return False, "No backups found (.code_exec/backups does not exist)."
    backups = _saved_backups()
    if not backups:
        return False, "No previous backup found to undo."

    target_backup = backups[-1]
    manifest_file = target_backup / "manifest.json"
    try:
        data = json.loads(manifest_file.read_text(encoding="utf-8"))
    except Exception as exc:
        return False, f"Failed to read backup manifest: {exc}"

    if not isinstance(data, dict):
        return False, f"Invalid backup manifest; backup retained at {target_backup}"
    journal = data.get("journal", [])
    if not isinstance(journal, list) or any(not isinstance(item, dict) for item in journal):
        return False, f"Invalid backup journal; backup retained at {target_backup}"
    restored_count = 0
    for item in reversed(journal):
        if item.get("done"):
            continue
        if item.get("in_progress"):
            return False, f"Previous undo progress could not be saved safely; inspect recovery data at {target_backup} before retrying."
        kind = item.get("kind")
        rel_path = item.get("path")
        slot = item.get("slot")
        try:
            path = safe_path(rel_path, follow_leaf=False)
            resolved_slot = slot
            if kind == "restore":
                resolved_slot = target_backup / slot if slot else None
                if resolved_slot is not None:
                    # Do not follow the leaf: backed-up symlinks are restored
                    # as symlinks, but their slot must stay in this backup.
                    (resolved_slot.parent.resolve() / resolved_slot.name).relative_to(target_backup.resolve())
            elif kind == "move_back":
                resolved_slot = safe_path(slot, follow_leaf=False)
            data["undo_started"] = True
            item["in_progress"] = True
            atomic_write(manifest_file, json.dumps(data, indent=2))
            try:
                _restore_entry(kind, path, resolved_slot)
            except Exception:
                item.pop("in_progress", None)
                atomic_write(manifest_file, json.dumps(data, indent=2))
                raise
            item.pop("in_progress", None)
            item["done"] = True
            atomic_write(manifest_file, json.dumps(data, indent=2))
            restored_count += 1
        except Exception as exc:
            return False, f"Failed to undo {kind} on {rel_path}: {exc}\nBackup retained at {target_backup}."

    shutil.rmtree(target_backup, ignore_errors=True)
    return True, f"Successfully reverted {restored_count} change(s) from backup {target_backup.name}."
