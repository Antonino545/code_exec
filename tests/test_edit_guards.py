import unittest

from code_exec.plan.guards import (
    check_python_syntax,
    reject_already_applied,
    reject_duplicated_tail,
    reject_placeholders,
    strip_line_numbers,
)
from code_exec.plan.matcher import find_unique
import code_exec.plan.matcher as matcher
from code_exec.plan.parser import parse_operations
from code_exec.core.types import OpError

DOC = "\n".join([
    "def pay(user, amount):",
    "    log.info('start')",
    "    check(user)",
    "    if amount <= 0:",
    "        raise ValueError(amount)",
    "    balance = user.balance",
    "    if balance < amount:",
    "        raise NoFunds()",
    "    user.balance = balance - amount",
    "    audit(user, amount)",
    "    user.save()",
    "    return user.balance",
    "",
])


class SimilarTextNeverWritesTests(unittest.TestCase):
    def setUp(self):
        self.policy = matcher.FUZZY_POLICY
        matcher.FUZZY_POLICY = "strict"

    def tearDown(self):
        matcher.FUZZY_POLICY = self.policy

    def assertRefused(self, needle):
        with self.assertRaisesRegex(OpError, "content differs"):
            find_unique(DOC, needle, "SEARCH", "p.py")

    def test_changed_argument(self):
        self.assertRefused(DOC.replace("audit(user, amount)", "audit(user.id, amount)").rstrip())

    def test_missing_line(self):
        self.assertRefused(DOC.replace("    audit(user, amount)\n", "").rstrip())

    def test_changed_operator(self):
        self.assertRefused(DOC.replace("amount <= 0", "amount < 0").rstrip())


class BlockCloserTests(unittest.TestCase):
    def test_closer_line_inside_content_is_kept(self):
        plan = 'EDIT a.py\nSEARCH <<<\nx = 1\n>>>\nREPLACE <<<\n"""\n>>>\n"""\nx = 2\n>>>\nRUN pytest'
        ops = parse_operations(plan)
        self.assertEqual([op.command for op in ops], ["EDIT", "RUN"])
        self.assertEqual(ops[0].extra, '"""\n>>>\n"""\nx = 2')

    def test_next_operation_is_not_swallowed(self):
        plan = ("CREATE a.txt <<<\none\n>>>\nand now the second file\n"
                "CREATE b.txt <<<\ntwo\n>>>")
        # The stray sentence is reported; it must not become part of a.txt.
        with self.assertRaisesRegex(OpError, "UNKNOWN_COMMAND"):
            parse_operations(plan)


class PlaceholderTests(unittest.TestCase):
    def test_refused(self):
        for line in ("# ... existing code ...", "    // ... rest of the function", "<!-- ... unchanged ... -->"):
            with self.subTest(line=line), self.assertRaisesRegex(OpError, "PLACEHOLDER"):
                reject_placeholders("a.py", "x = 1\n", line)

    def test_real_code_and_existing_comments_pass(self):
        reject_placeholders("a.py", "# ... existing code ...\n", "# ... existing code ...")
        reject_placeholders("a.py", "", "# the previous value is cached\nitems = [...]\nfoo(...)")


class DuplicatedTailTests(unittest.TestCase):
    def test_refused(self):
        with self.assertRaisesRegex(OpError, "DUPLICATE_LINES"):
            reject_duplicated_tail("a.py", "a = 1", "a = 2\ntotal += item.price", "\ntotal += item.price\n")

    def test_closing_brackets_and_preexisting_repeats_pass(self):
        reject_duplicated_tail("a.js", "a()", "b()\n}", "\n}\n")
        reject_duplicated_tail("a.py", "x\nsave_the_record()", "y\nz\nsave_the_record()", "\nsave_the_record()\n")


class LineNumberTests(unittest.TestCase):
    def test_numbers_are_removed_and_indentation_kept(self):
        for sep in (" | ", "|", ": ", "\t"):
            with self.subTest(sep=sep):
                search = f"8{sep}    if balance < amount:\n9{sep}        raise NoFunds()"
                replacement = f"8{sep}    if balance < amount:\n9{sep}        raise NoFunds(amount)"
                self.assertEqual(
                    strip_line_numbers("p.py", DOC, search, replacement),
                    ("    if balance < amount:\n        raise NoFunds()",
                     "    if balance < amount:\n        raise NoFunds(amount)"),
                )

    def test_real_numbered_content_is_left_alone(self):
        for doc, search in (("1: one\n2: two\n", "1: one\n2: two"), ("", "80: web\n443: tls")):
            self.assertEqual(strip_line_numbers("a.yml", doc, search, "x"), (search, "x"))

    def test_partly_numbered_replacement_is_refused(self):
        with self.assertRaisesRegex(OpError, "LINE_NUMBERS"):
            strip_line_numbers("p.py", DOC, "3 |     check(user)\n4 |     if amount <= 0:", "3 |     check(user)\n    x()")


class AlreadyAppliedTests(unittest.TestCase):
    def test_reported_with_line_numbers(self):
        with self.assertRaisesRegex(OpError, "ALREADY_APPLIED.*lines 9-10"):
            reject_already_applied("p.py", DOC, "user.balance -= amount\naudit(user)",
                                   "user.balance = balance - amount\naudit(user, amount)")

    def test_deletions_and_new_code_are_not_reported(self):
        reject_already_applied("p.py", DOC, "check(user)\nlog_everything()", "check(user)")
        reject_already_applied("p.py", DOC, "check(user)", "check(user.account)")


class PythonSyntaxTests(unittest.TestCase):
    class Files:
        def __init__(self, path, before, after):
            self.plan_originals = {path: before}
            self.after = after

        def is_file(self, path):
            return True

        def read(self, path):
            return self.after

    def test_newly_broken_file_is_refused(self):
        from pathlib import Path
        with self.assertRaisesRegex(OpError, "SYNTAX_ERROR"):
            check_python_syntax(self.Files(Path("a.py"), "x = 1\n", "x = (\n"))
        check_python_syntax(self.Files(Path("a.py"), "x = (\n", "x = ((\n"))
        check_python_syntax(self.Files(Path("a.txt"), "x = 1\n", "x = (\n"))


if __name__ == "__main__":
    unittest.main()
