"""A RUN command always ends, whatever it waits for or starts."""
import os
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

import code_exec.io.fs as code_exec_fs
from code_exec.core.types import CommandFailed


@unittest.skipUnless(hasattr(os, "killpg"), "needs process groups")
class CommandNeverHangsTests(unittest.TestCase):
    def run_command(self, command, timeout):
        fs = code_exec_fs.RealFS(timeout, approved=frozenset({command}))
        with tempfile.TemporaryDirectory() as folder, patch.object(code_exec_fs, "ROOT", Path(folder)), \
                patch("code_exec.io.fs.build_sandboxed_command", side_effect=lambda cmd, _: (cmd, None)), \
                patch("code_exec.plan.parser.set_clipboard"), redirect_stdout(StringIO()) as out:
            started = time.monotonic()
            try:
                fs.run(command)
            finally:
                self.elapsed = time.monotonic() - started
                self.output = out.getvalue()

    def test_reading_the_keyboard_gets_end_of_input(self):
        self.run_command("cat; echo finished", timeout=10)
        self.assertIn("finished", self.output)
        self.assertLess(self.elapsed, 5)

    def test_timeout_also_ends_what_the_command_started(self):
        # The child keeps the output open, so killing only the shell would wait for all 30 seconds.
        with self.assertRaisesRegex(CommandFailed, "timed out after 1s"):
            self.run_command("sleep 30 & sleep 30; echo no", timeout=1)
        self.assertLess(self.elapsed, 5)

    def test_commands_end_with_code_exec(self):
        with tempfile.TemporaryDirectory() as folder:
            marker = Path(folder) / "still-alive"
            script = (
                "import subprocess, code_exec.io.fs as f\n"
                f"f._running.add(subprocess.Popen('sleep 1; touch {marker}', shell=True, start_new_session=True))\n"
            )
            subprocess.run([sys.executable, "-c", script], cwd=Path(code_exec_fs.__file__).parents[2], check=True, timeout=10)
            time.sleep(1.5)
            self.assertFalse(marker.exists())


if __name__ == "__main__":
    unittest.main()
