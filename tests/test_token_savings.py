import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import code_exec
import code_exec_fs
import code_exec_types

from code_exec_execution import _trim_output
from code_exec_plan_export import (
    DEFAULT_IGNORE_PATTERNS,
    create_plan_bundle,
    generate_skeleton,
    is_path_ignored,
)


class TokenSavingsTests(unittest.TestCase):
    def test_caches_and_virtualenvs_are_ignored_by_default(self):
        for path in (
            ".venv/lib/x.py", "venv/x.py", ".pytest_cache/v/cache/nodeids",
            ".ruff_cache/x", ".mypy_cache/x.json", ".tox/x.py", "crates/a/target/debug/a.rs",
        ):
            self.assertTrue(is_path_ignored(Path(path), False, DEFAULT_IGNORE_PATTERNS), path)
        self.assertFalse(is_path_ignored(Path("src/targets.py"), False, DEFAULT_IGNORE_PATTERNS))

    def test_short_output_is_unchanged(self):
        self.assertEqual(_trim_output("  one\ntwo\n"), "one\ntwo")

    def test_long_output_keeps_start_and_end(self):
        trimmed = _trim_output("\n".join(f"line{i}" for i in range(1000))).splitlines()
        self.assertEqual(len(trimmed), 191)
        self.assertEqual((trimmed[0], trimmed[-1]), ("line0", "line999"))
        self.assertEqual(trimmed[40], "... [810 lines omitted] ...")

    def test_huge_single_line_is_capped(self):
        trimmed = _trim_output("a" * 100_000 + "END")
        self.assertLess(len(trimmed), 24_100)
        self.assertTrue(trimmed.endswith("END"))

    def test_bundle_lists_tests_by_path_and_states_fetch_hint_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            body = "".join(f"def f{i}():\n    pass\n" for i in range(30))
            for rel in ("src/app.py", "tests/test_app.py"):
                (root / rel).parent.mkdir(exist_ok=True)
                (root / rel).write_text(body)

            create_plan_bundle(root=root)
            bundle = (root / "PROJECT_CONTEXT.md").read_text()
            self.assertIn("- `tests/test_app.py`", bundle)
            self.assertNotIn("### File: `tests/test_app.py`", bundle)
            self.assertIn("# Skeleton: src/app.py", bundle)
            self.assertEqual(bundle.count("FETCH <path>"), 1)
            self.assertNotIn("to inspect full implementation", bundle)

            create_plan_bundle(root=root, with_tests=True)
            self.assertIn("### File: `tests/test_app.py`", (root / "PROJECT_CONTEXT.md").read_text())

    def test_standalone_outline_hint_uses_relative_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root / "pkg").mkdir()
            (root / "pkg/m.py").write_text("def f():\n    pass\n" * 30)
            self.assertIn("FETCH pkg/m.py:", generate_skeleton(root / "pkg/m.py", root=root))

    def test_skill_matches_instructions(self):
        repo = Path(__file__).resolve().parent.parent
        skill = (repo / "skills/code-exec/SKILL.md").read_text(encoding="utf-8")
        _, header, body = skill.split("---\n", 2)
        self.assertIn("name: code-exec", header)
        self.assertEqual(body.lstrip("\n"), (repo / "code_exec_instructions.md").read_text(encoding="utf-8"),
                         "Edit code_exec_instructions.md, then run: python3 scripts/build_skill.py")

    def test_command_line_numbers_match_the_menu(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(code_exec, "ui", MagicMock()), \
             patch.object(code_exec, "set_clipboard") as copy, patch.object(code_exec, "undo_last_run", return_value=(True, "ok")) as undo, \
             patch.object(code_exec, "ROOT", code_exec.ROOT), patch.object(code_exec_fs, "ROOT", code_exec_fs.ROOT), \
             patch.object(code_exec_fs, "BACKUP_ROOT", code_exec_fs.BACKUP_ROOT), patch.object(code_exec_types, "ROOT", code_exec_types.ROOT), \
             patch.object(code_exec._execution, "ROOT", code_exec._execution.ROOT):
            cwd = os.getcwd()
            try:
                self.assertEqual(code_exec.main(["-C", tmp, "2"]), 0)
                self.assertIn("code_exec", copy.call_args[0][0])
                self.assertEqual(code_exec.main(["-C", tmp, "5"]), 0)
                undo.assert_called_once()
            finally:
                os.chdir(cwd)

    def test_unexpected_crash_is_copied_with_its_traceback(self):
        with patch.object(code_exec, "_main_impl", side_effect=NameError("name 'io' is not defined")), \
             patch.object(code_exec, "fail", return_value=1) as fail:
            try:
                self.assertEqual(code_exec.main([]), 1)
            finally:
                message = fail.call_args[0][0]
        self.assertIn("NameError: name 'io' is not defined", message)
        self.assertIn("Traceback", message)
        self.assertNotIn(str(Path.home()), message.split("Traceback")[1].split(":")[0])


if __name__ == "__main__":
    unittest.main()
