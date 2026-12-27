import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import code_exec.cli as code_exec
import code_exec.io.fs as code_exec_fs
import code_exec.core.types as code_exec_types

from code_exec.runtime.execution import _trim_output
from code_exec.plan.export import (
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
            bundle = (root / ".code_exec/PROJECT_CONTEXT.md").read_text()
            self.assertIn("- `tests/test_app.py`", bundle)
            self.assertNotIn("### File: `tests/test_app.py`", bundle)
            self.assertIn("# Skeleton: src/app.py", bundle)
            self.assertEqual(bundle.count("FETCH <path>"), 1)
            self.assertNotIn("to inspect full implementation", bundle)

            create_plan_bundle(root=root, with_tests=True)
            self.assertIn("### File: `tests/test_app.py`", (root / ".code_exec/PROJECT_CONTEXT.md").read_text())

    def test_standalone_outline_hint_uses_relative_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root / "pkg").mkdir()
            (root / "pkg/m.py").write_text("def f():\n    pass\n" * 30)
            self.assertIn("FETCH pkg/m.py:", generate_skeleton(root / "pkg/m.py", root=root))

    def test_bundle_keeps_readme_and_instruction_files_whole_and_first(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            readme = "# Demo\n" + "```bash\nrun\n```\n" * 30 + "x" * 900 + "\n"
            (root / "README.md").write_text(readme)
            (root / ".github").mkdir()
            (root / ".github/copilot-instructions.md").write_text("rule\n" * 60)
            (root / "CLAUDE.md").write_text("rule\n" * 6000)
            (root / "a.py").write_text("x = 1\n")

            create_plan_bundle(root=root)
            bundle = (root / ".code_exec/PROJECT_CONTEXT.md").read_text()
            self.assertIn(f"````md\n{readme}\n````", bundle)
            self.assertLess(bundle.index("### File: `README.md`"), bundle.index("### File: `a.py`"))
            self.assertIn("rule\n" * 60, bundle)
            self.assertIn("FETCH CLAUDE.md:4001-6000", bundle)

    def test_outline_lists_functions_inside_a_wrapped_script(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "content.js"
            script.write_text(
                "(() => {\n"
                '  const PLAN_RE = /^x/m;\n'
                "  let count = 0;\n"
                "  function find(doc, { deep }) {\n"
                "    const inner = () => 1;\n"
                "  }\n"
                "  async function send() {\n"
                "  }\n"
                "  const isOpen = (el) => !el.hidden;\n"
                + "  count += 1;\n" * 40
                + "})();\n"
            )
            outline = generate_skeleton(script)
            for expected in (
                "  const PLAN_RE ... (line 2)",
                "  function find(doc, { deep }) ... (line 4)",
                "  async function send() ... (line 7)",
                "  const isOpen = (el) => ... (line 9)",
            ):
                self.assertIn(expected, outline)
            self.assertNotIn("inner", outline)
            self.assertNotIn("let count", outline)

    def test_bundle_index_says_what_each_file_does_and_imports(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root / "src/pkg").mkdir(parents=True)
            (root / "src/pkg/__init__.py").write_text("")
            (root / "src/pkg/store.py").write_text('"""src/pkg/store.py - Saves notes. Second sentence."""\n')
            (root / "src/pkg/util.py").write_text("x = 1\n")
            (root / "src/pkg/app.py").write_text(
                "import os\nfrom pkg import store\ndef f():\n    from .util import x\n"
            )
            (root / "web.js").write_text("// Draws the\n// toolbar. More.\nrun();\n")

            create_plan_bundle(root=root)
            bundle = (root / ".code_exec/PROJECT_CONTEXT.md").read_text()
            self.assertIn("- `src/pkg/store.py`: Saves notes.\n", bundle)
            self.assertIn("- `src/pkg/app.py` (imports store, util)\n", bundle)
            self.assertIn("- `web.js`: Draws the toolbar.\n", bundle)

    def test_python_outline_shows_types_fields_and_constants(self):
        with tempfile.TemporaryDirectory() as tmp:
            module = Path(tmp) / "m.py"
            module.write_text(
                "LIMIT = 40\n"
                f"NAMES = {list(range(50))}\n"
                "API_TOKEN = 'abc123'\n"
                "logger = object()\n"
                "class Op:\n"
                "    command: str\n"
                "    data: str | None = None\n"
                "    def __init__(self, a):\n"
                "        self.a = self.b = a\n"
                "async def run(op: Op, *rest: int, deep: bool = False) -> list[str]:\n"
                "    pass\n" + "\n" * 40
            )
            outline = generate_skeleton(module)
            for expected in (
                "LIMIT = 40 (line 1)", "NAMES = ... (line 2)", "API_TOKEN = ... (line 3)",
                "    command: str\n", "    data: str | None = None\n", "    # attributes: a, b\n",
                "async def run(op: Op, *rest: int, deep: bool=False) -> list[str]: ... (lines 10-11)",
            ):
                self.assertIn(expected, outline)
            self.assertNotIn("abc123", outline)
            self.assertNotIn("logger", outline)

    def test_bundle_keeps_pyproject_whole(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            config = "[project]\n" + "".join(f"k{i} = {i}\n" for i in range(80))
            (root / "pyproject.toml").write_text(config)
            create_plan_bundle(root=root)
            self.assertIn(config, (root / ".code_exec/PROJECT_CONTEXT.md").read_text())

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
