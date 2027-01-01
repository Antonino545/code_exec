"""
src/code_exec/runtime/terminal_handoff.py - Run one approved command in a real Terminal window.

For commands that ask for a password (`sudo`, a first `ssh` or `gh` login). The
user types it in that window, so code-exec never sees it. This script waits for
the command to end and prints its output, so a RUN can use it like any command.
"""
from __future__ import annotations

import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

# (program, arguments that go before the script), tried in order.
_LINUX_TERMINALS = (("x-terminal-emulator", "-e"), ("gnome-terminal", "--"), ("konsole", "-e"), ("xterm", "-e"))


def open_window(script: Path) -> None:
    if sys.platform == "darwin":
        subprocess.run(["open", "-a", "Terminal", str(script)], check=True)
        return
    for program, option in _LINUX_TERMINALS if sys.platform.startswith("linux") else ():
        if shutil.which(program):
            subprocess.Popen([program, option, str(script)], start_new_session=True)
            return
    raise OSError("no terminal program found on this system")


def write_script(folder: Path, command: str, cwd: Path) -> Path:
    log, status = (shlex.quote(str(folder / name)) for name in ("output.log", "status"))
    script = folder / "run.command"
    # Output is copied to the log; password prompts go straight to the window.
    script.write_text(
        "#!/bin/sh\n"
        f"cd {shlex.quote(str(cwd))} || exit 1\n"
        f"printf '%s\\n' {shlex.quote('code-exec: ' + command)}\n"
        f"{{ /bin/sh -c {shlex.quote(command)}; echo $? > {status}.tmp; }} 2>&1 | tee {log}\n"
        f"mv {status}.tmp {status}\n"
        "printf '\\nDone. You can close this window.\\n'\n",
        encoding="utf-8",
    )
    script.chmod(0o700)
    return script


def run(command: str, cwd: Path) -> int:
    folder = Path(tempfile.mkdtemp(prefix="code_exec-terminal-"))
    script = write_script(folder, command, cwd)
    try:
        open_window(script)
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"Could not open a terminal window: {exc}")
        return 1
    print("Waiting for the command in the Terminal window...", flush=True)
    status = folder / "status"
    while not status.exists():
        time.sleep(0.5)
    log = folder / "output.log"
    print(log.read_text(encoding="utf-8", errors="replace"), end="")
    code = status.read_text(encoding="utf-8").strip()
    shutil.rmtree(folder, ignore_errors=True)
    return int(code) if code.isdigit() else 1


if __name__ == "__main__":
    sys.exit(run(sys.argv[1], Path.cwd()))
