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

    def test_parser_rejects_non_positive_and_inverted_ranges(self):
        with self.assertRaisesRegex(ValueError, "positive"):
            self.apply("a\nb\n", edit_range(0, 1, "a", "A"))
        with self.assertRaisesRegex(ValueError, "start <= end"):
            self.apply("a\nb\n", edit_range(2, 1, "b", "B"))
        with self.assertRaisesRegex(OpError, "STALE_RANGE"):
            self.apply("a\nb\n", edit_range(1, 5, "a\nb", "A"))

    def test_crlf_file_preserves_line_endings_and_trailing_newline(self):
        doc = "head\r\na\r\nb\r\n"
        plan = "EDIT f.py\nSEARCH <<<\nhead\n>>>\nREPLACE <<<\nhead\none\ntwo\n>>>\n" + edit_range(3, 3, "b", "B")
        result = self.apply(doc, plan)
        self.assertEqual(result, "head\r\none\r\ntwo\r\na\r\nB\r\n")

    def test_empty_replacement_deletes_shifted_range_lines(self):
        doc = "head\nkeep\ndrop\ntail\n"
        plan = "EDIT f.py\nSEARCH <<<\nhead\n>>>\nREPLACE <<<\nhead\n+1\n>>>\n" + edit_range(3, 3, "drop", "")
        result = self.apply(doc, plan)
        self.assertEqual(result, "head\n+1\nkeep\ntail\n")

    def test_shifted_unique_range_applies_after_earlier_insert(self):
        plan = "EDIT f.py\nSEARCH <<<\nhead\n>>>\nREPLACE <<<\nhead\nins\n>>>\n" + edit_range(2, 2, "target", "TARGET")
        result = self.apply("head\ntarget\ntail\n", plan)
        self.assertEqual(result, "head\nins\nTARGET\ntail\n")

    def test_repeated_block_shifts_with_earlier_edit(self):
        doc = "top\ndup\nmid\ndup\nend\n"
        plan = "EDIT f.py\nSEARCH <<<\ntop\n>>>\nREPLACE <<<\ntop\nextra\n>>>\n" + edit_range(2, 2, "dup", "DUP")
        result = self.apply(doc, plan)
        self.assertEqual(result, "top\nextra\nDUP\nmid\ndup\nend\n")

    def test_stale_range_hint_suggests_new_location_when_unshifted(self):
        fs = MemoryFS("head\nother\ntarget\ntail\n")
        fs.plan_originals = {}
        plan = edit_range(2, 2, "target", "TARGET")
        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(execution, "safe_path", return_value=Path(tmp) / "f.py"):
            with self.assertRaisesRegex(OpError, "now at 3-3"):
                for op in parse_operations(plan):
                    execution.execute(op, fs)

    def test_duplicate_tail_guard_rejects_long_repeated_following_line(self):
        doc = "a\nb\nreturn result_value\n"
        with self.assertRaisesRegex(OpError, "DUPLICATE_LINES"):
            self.apply(doc, edit_range(2, 2, "b", "b\nreturn result_value"))


if __name__ == "__main__":
    unittest.main()
