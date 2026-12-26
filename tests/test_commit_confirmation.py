import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import code_exec.runtime.execution as execution
import code_exec.cli as code_exec
import code_exec.io.fs as filesystem
from code_exec.core.types import Operation


class CommitConfirmationTests(unittest.TestCase):
    """A plan's COMMIT only runs after an explicit yes."""

    def run_plan(self, answer: bool, **kwargs):
        operations = [Operation("CREATE", ("a.txt",), "a"), Operation("COMMIT", ("feat: a",))]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            subprocess.run(["git", "init", "-q", str(root)], check=True)
            self.addCleanup(os.chdir, os.getcwd())
            os.chdir(root)
            with patch.object(code_exec, "ROOT", root), \
                    patch.object(filesystem, "ROOT", root), \
                    patch.object(filesystem, "BACKUP_ROOT", root / ".code_exec" / "backups"), \
                    patch.object(execution, "set_clipboard"), \
                    patch.object(execution.ui, "prompt_commit", return_value=answer) as prompt, \
                    patch.object(execution, "perform_git_commit", return_value=(True, "ok")) as commit:
                self.assertEqual(execution.apply_plan(operations, 5, **kwargs), 0)
        return prompt, commit

    def test_no_answer_means_no_commit(self):
        prompt, commit = self.run_plan(False)
        prompt.assert_called_once()
        commit.assert_not_called()

    def test_yes_answer_commits(self):
        _, commit = self.run_plan(True)
        commit.assert_called_once()

    def test_unattended_run_neither_asks_nor_commits(self):
        prompt, commit = self.run_plan(True, ask_commit=False)
        prompt.assert_not_called()
        commit.assert_not_called()


if __name__ == "__main__":
    unittest.main()
