import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import code_exec.cli as code_exec
import code_exec.io.fs as filesystem


class UndoConfirmationTests(unittest.TestCase):
    """undo only reverts after an explicit yes, unless --yes was given."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        backups = Path(tmp.name).resolve()
        (backups / "1").mkdir()
        (backups / "1" / "manifest.json").write_text(
            json.dumps({"journal": [{"kind": "remove", "path": "a.txt"}]}), encoding="utf-8")
        patcher = patch.object(filesystem, "BACKUP_ROOT", backups)
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_undo(self, assume_yes: bool, answer: str = "n"):
        with patch.object(code_exec.ui, "prompt_choice", return_value=answer) as prompt, \
                patch.object(code_exec, "undo_last_run", return_value=(True, "ok")) as undo:
            self.assertEqual(code_exec._undo(assume_yes), 0)
        return prompt, undo

    def test_peek_lists_the_files(self):
        self.assertEqual(filesystem.peek_undo(), ("1", ["a.txt"]))

    def test_no_leaves_everything(self):
        _, undo = self.run_undo(False)
        undo.assert_not_called()

    def test_yes_reverts(self):
        _, undo = self.run_undo(False, "y")
        undo.assert_called_once()

    def test_yes_flag_skips_the_question(self):
        prompt, undo = self.run_undo(True)
        prompt.assert_not_called()
        undo.assert_called_once()
