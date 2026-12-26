import time
import unittest
from unittest.mock import patch

from code_exec.plan.matcher import find_unique
from code_exec.core.types import OpError


class LongSearchSafetyTests(unittest.TestCase):
    def setUp(self):
        self.lines = [f"value_{i} = compute_something({i})" for i in range(200)]
        self.doc = "\n".join(self.lines) + "\n"

    def test_a_long_block_that_differs_in_the_middle_is_rejected(self):
        for size in (31, 40, 59, 106):
            needle = self.lines[5:5 + size]
            needle[size // 2] = "value_x = remembered_wrong()"
            with self.assertRaisesRegex(OpError, "differs", msg=str(size)):
                find_unique(self.doc, "\n".join(needle), "SEARCH", "f.py")

    def test_a_comment_missing_from_a_long_block_is_not_dropped(self):
        for size in (40, 106):
            doc = self.doc.replace(self.lines[20], self.lines[20] + "  # keep this note")
            with self.assertRaises(OpError, msg=str(size)):
                find_unique(doc, "\n".join(self.lines[5:5 + size]), "SEARCH", "f.py")

    def test_rejecting_a_long_block_in_a_big_file_is_fast(self):
        lines = [f"value_{i} = compute_something({i})" for i in range(1400)]
        needle = lines[5:45]
        needle[20] = "x = wrong()"
        started = time.time()
        with self.assertRaisesRegex(OpError, "differs"):
            find_unique("\n".join(lines), "\n".join(needle), "SEARCH", "f.py")
        self.assertLess(time.time() - started, 2)

    def test_a_short_approximate_match_is_never_reported_as_exact(self):
        needle = self.lines[5:25]
        needle[10] = "value_x = remembered_wrong()"
        with patch("code_exec.plan.matcher.FUZZY_RESOLVER", None), \
                patch("code_exec.plan.matcher.FUZZY_POLICY", "strict"), \
                self.assertRaisesRegex(OpError, "content differs"):
            find_unique(self.doc, "\n".join(needle), "SEARCH", "f.py")


if __name__ == "__main__":
    unittest.main()
