"""
src/code_exec/runtime/autostart.py - Start `code-exec serve` when the user logs in.

macOS uses a LaunchAgent, Linux a systemd user service, Windows the user's Run key.
All of them run the same command.
"""
from __future__ import annotations

import os
import plistlib
import shutil
import subprocess
import sys
import time
from pathlib import Path
from urllib.request import Request, urlopen

from code_exec.core.settings import bridge_token, config_dir

_LABEL = "com.code-exec.serve"
_UNIT = "code-exec.service"
_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_VALUE = "code-exec"


class AutostartError(Exception):
    pass


def _command(port: int) -> list[str]:
    checkout = Path(__file__).resolve().parents[3] / "code_exec.py"
    start = [str(checkout)] if checkout.is_file() else ["-m", "code_exec.cli"]
    return [sys.executable, *start, "serve", "--background", "--port", str(port)]


def _environment() -> dict[str, str]:
    # Login services get a minimal PATH: without the user's one, RUN could not find npm and friends.
    names = ("PATH", "LANG", "CODE_EXEC_CONFIG_DIR")
    return {name: os.environ[name] for name in names if os.environ.get(name)}


def service_file() -> Path:
    if sys.platform == "darwin":
        return Path.home() / "Library" / "LaunchAgents" / f"{_LABEL}.plist"
    if sys.platform.startswith("linux"):
        base = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
        return Path(base) / "systemd" / "user" / _UNIT
    raise AutostartError("Automatic start works on macOS, Linux and Windows.")


def _run(*command: str) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(command, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError) as exc:
        raise AutostartError(f"Could not run {command[0]}: {exc}") from exc


def _checked(*command: str) -> None:
    result = _run(*command)
    if result.returncode:
        raise AutostartError(f"{' '.join(command)} failed: {result.stderr.strip() or result.returncode}")


def _quote(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%")
    return f'"{escaped}"'


def _windows_entry() -> str:
    """The command line saved in the Run key, or "" when there is none."""
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY) as key:
            return str(winreg.QueryValueEx(key, _VALUE)[0])
    except FileNotFoundError:
        return ""


def _saved_port(entry: str) -> int:
    last = entry.rsplit(" ", 1)[-1]
    return int(last) if last.isdigit() else 8765


def _ask_server(port: int, path: str, data: bytes | None = None) -> bool:
    headers = {"Authorization": f"Bearer {bridge_token()}", "X-Code-Exec-Client": "extension"}
    try:
        with urlopen(Request(f"http://127.0.0.1:{port}{path}", data=data, headers=headers), timeout=2):
            return True
    except OSError:
        return False


def _stop_windows(port: int) -> None:
    # Only a background server accepts this; one started in a terminal stays.
    if _ask_server(port, "/shutdown", b"{}"):
        time.sleep(1)


def _install_windows(port: int) -> str:
    import winreg

    command = _command(port)
    windowless = Path(command[0]).with_name("pythonw.exe")
    if windowless.is_file():
        command[0] = str(windowless)
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, _RUN_KEY) as key:
        winreg.SetValueEx(key, _VALUE, 0, winreg.REG_SZ, subprocess.list2cmdline(command))
    folder = config_dir().resolve()
    folder.mkdir(parents=True, exist_ok=True)
    _stop_windows(port)
    # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP: it outlives this terminal.
    subprocess.Popen(command, cwd=folder, creationflags=0x00000008 | 0x00000200, close_fds=True)
    return f"HKCU\\{_RUN_KEY}\\{_VALUE}"


def install(port: int) -> Path | str:
    if sys.platform == "win32":
        return _install_windows(port)
    path = service_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    folder = config_dir().resolve()
    folder.mkdir(parents=True, exist_ok=True)
    if sys.platform == "darwin":
        log = str(folder / "serve.log")
        path.write_bytes(plistlib.dumps({
            "Label": _LABEL,
            "ProgramArguments": _command(port),
            "EnvironmentVariables": _environment(),
            "WorkingDirectory": str(folder),
            "RunAtLoad": True,
            "KeepAlive": {"SuccessfulExit": False},
            "StandardOutPath": log,
            "StandardErrorPath": log,
        }))
        domain = f"gui/{os.getuid()}"
        _run("launchctl", "bootout", f"{domain}/{_LABEL}")  # Fails when it was not loaded.
        for attempt in range(5):
            try:
                _checked("launchctl", "bootstrap", domain, str(path))
                break
            except AutostartError:
                # The service just removed can take a moment to go away.
                if attempt == 4:
                    raise
                time.sleep(1)
        return path

    if not shutil.which("systemctl"):
        raise AutostartError("systemd was not found. Add `code-exec serve --background` to your desktop's startup apps.")
    # ExecStart expands $VARIABLES, Environment does not.
    exec_start = " ".join(_quote(part).replace("$", "$$") for part in _command(port))
    environment = "".join(f"Environment={_quote(f'{k}={v}')}\n" for k, v in _environment().items())
    path.write_text(
        "[Unit]\nDescription=code-exec local bridge\n\n"
        f"[Service]\n{environment}ExecStart={exec_start}\nRestart=on-failure\nRestartSec=10\n\n"
        "[Install]\nWantedBy=default.target\n",
        encoding="utf-8",
    )
    _checked("systemctl", "--user", "daemon-reload")
    _checked("systemctl", "--user", "enable", _UNIT)
    _checked("systemctl", "--user", "restart", _UNIT)
    return path


def uninstall() -> bool:
    """Stop the service and remove it. False when it was not installed."""
    if sys.platform == "win32":
        import winreg

        entry = _windows_entry()
        if not entry:
            return False
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            winreg.DeleteValue(key, _VALUE)
        _stop_windows(_saved_port(entry))
        return True
    path = service_file()
    if not path.exists():
        return False
    if sys.platform == "darwin":
        _run("launchctl", "bootout", f"gui/{os.getuid()}/{_LABEL}")
        path.unlink()
    else:
        _run("systemctl", "--user", "disable", "--now", _UNIT)
        path.unlink()
        _run("systemctl", "--user", "daemon-reload")
    return True


def status() -> str:
    if sys.platform == "win32":
        entry = _windows_entry()
        if not entry:
            return "not installed"
        return "running" if _ask_server(_saved_port(entry), "/health") else "installed, not running"
    path = service_file()
    if not path.exists():
        return "not installed"
    if sys.platform == "darwin":
        result = _run("launchctl", "print", f"gui/{os.getuid()}/{_LABEL}")
        running = result.returncode == 0 and "state = running" in result.stdout
    else:
        running = _run("systemctl", "--user", "is-active", _UNIT).returncode == 0
    return "running" if running else "installed, not running"
