import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import code_exec.plan.ops as execution
from code_exec.plan.parser import parse_operations
from code_exec.core.types import OpError


def edit_range(start, end, old, new):
    return f"EDIT_RANGE f.py {start}-{end}\nEXPECT <<<\n{old}\n>>>\nREPLACE <<<\n{new}\n>>>\n"


class MemoryFS:
    def __init__(self, doc):
        self.doc = doc

    def is_file(self, path):
        return True

    def read(self, path):
        return self.doc

    def write(self, path, text):
        self.doc = text


class ShiftedRangeTests(unittest.TestCase):
    def apply(self, doc, plan):
        fs = MemoryFS(doc)
        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(execution, "safe_path", return_value=Path(tmp) / "f.py"):
            for op in parse_operations(plan):
                execution.execute(op, fs)
        return fs.doc

    GROW = "EDIT f.py\nSEARCH <<<\nhead\n>>>\nREPLACE <<<\nhead\none\ntwo\n>>>\n"

    def test_numbers_from_the_original_file_follow_earlier_edits(self):
        result = self.apply("head\na\nb\n", self.GROW + edit_range(3, 3, "b", "B"))
        self.assertEqual(result, "head\none\ntwo\na\nB\n")

    def test_repeated_lines_edit_the_one_the_ai_saw(self):
        doc = "head\nx\nk\nx\nk\nx\n"
        result = self.apply(doc, self.GROW + edit_range(6, 6, "x", "LAST"))
        self.assertEqual(result, "head\none\ntwo\nx\nk\nx\nk\nLAST\n")

    def test_range_changed_by_the_plan_itself_is_still_stale(self):
        plan = "EDIT f.py\nSEARCH <<<\nb\n>>>\nREPLACE <<<\nc\n>>>\n" + edit_range(2, 2, "b", "B")
        with self.assertRaisesRegex(OpError, "STALE_RANGE"):
            self.apply("a\nb\n", plan)


if __name__ == "__main__":
    unittest.main()
