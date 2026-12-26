import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import code_exec.core.errors as errors
import code_exec.runtime.execution as execution


class LongFileRecoveryTests(unittest.TestCase):
    def test_stale_hint_reports_where_the_lines_moved(self):
        lines = ["new", "a", "b", "c"]
        hint = execution._stale_range_hint("f.py", lines, 1, 2, "a\nb")
        self.assertIn("EDIT_RANGE f.py 2-3", hint)

    def test_stale_hint_shows_current_lines_when_they_changed(self):
        hint = execution._stale_range_hint("f.py", ["x = 2", "y"], 1, 1, "x = 1")
        self.assertIn("----- current lines 1-1", hint)
        self.assertIn("x = 2", hint)

    def test_long_file_is_never_attached_whole(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root / "big.py").write_text("".join(f"v{i} = {i}\n" for i in range(2000)))
            error = "ERR|STALE_RANGE|big.py|current lines 500-502 differ from EXPECT"
            execution._error_history.clear()
            with patch.object(errors, "_project_root", return_value=root), \
                 patch.object(errors, "set_clipboard") as copy:
                execution.copy_error_to_clipboard(error)
                execution.copy_error_to_clipboard(error)
            execution._error_history.clear()
        prompt = copy.call_args[0][0]
        self.assertIn("v499 = 499", prompt)
        self.assertNotIn("v1500 = 1500", prompt)
        self.assertLess(len(prompt), 6000)


if __name__ == "__main__":
    unittest.main()
