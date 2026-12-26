"""A plan with only COMMIT offers the changes that are already in the project."""
import queue
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import code_exec.io.git as code_exec_git
from code_exec.runtime.serve import _Approval, _run_job


class CommitOnlyPlanTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.repo = Path(folder.name).resolve()
        self.root = self.repo / "app"  # the project can be a folder inside the repository
        self.root.mkdir()
        for name in ("edited.txt", "removed.txt", "same.txt"):
            (self.root / name).write_text("1\n")
        (self.repo / "outside.txt").write_text("1\n")
        (self.repo / ".gitignore").write_text("*.log\n")
        self.git("init", "-q")
        self.git("config", "user.name", "t")
        self.git("config", "user.email", "t@example.com")
        self.git("add", "-A")
        self.git("commit", "-qm", "base")
        patcher = patch.object(code_exec_git, "_project_root", return_value=self.root)
        patcher.start()
        self.addCleanup(patcher.stop)

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.repo, check=True, capture_output=True, text=True).stdout

    def run_plan(self):
        events, remembered = queue.Queue(), []
        with patch("code_exec.runtime.execution.set_clipboard"):
            _run_job(events, "COMMIT feat: all of it\n", "apply", self.root, 5, _Approval(), remembered.extend)
        received = {}
        while not events.empty():
            kind, payload = events.get()
            received[kind] = payload
        return received["done"]["commit"], remembered

    def test_offers_and_commits_every_uncommitted_file(self):
        (self.root / "edited.txt").write_text("2\n")
        (self.root / "new file.txt").write_text("1\n")
        (self.root / "debug.log").write_text("1\n")
        (self.repo / "outside.txt").write_text("2\n")
        self.git("rm", "-q", "app/removed.txt")
        commit, remembered = self.run_plan()
        self.assertEqual(sorted(commit["paths"]), ["edited.txt", "new file.txt", "removed.txt"])
        self.assertTrue(commit["whole_project"])
        self.assertEqual(commit["message"], "feat: all of it")
        self.assertEqual(remembered, commit["paths"])
        self.assertEqual(self.git("log", "--format=%s"), "base\n", "nothing is committed before the click")
        ok, output = code_exec_git.perform_git_commit(commit["message"], commit["paths"])
        self.assertTrue(ok, output)
        self.assertEqual(self.git("status", "--porcelain").strip(), "M outside.txt")

    def test_says_when_there_is_nothing_to_commit(self):
        commit, remembered = self.run_plan()
        self.assertEqual((commit["paths"], remembered), ([], []))


if __name__ == "__main__":
    unittest.main()
