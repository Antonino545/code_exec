#!/usr/bin/env python3
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from code_exec.core.types import Operation, OpError, ROOT
import code_exec.plan.parser as p
from code_exec.plan.export import generate_skeleton, create_plan_folder, ensure_git_exclude_entry
from code_exec.cli import handle_fetch_operations, apply_plan, main

p.PRINT_WARNINGS = False


class TestLazyContextAndFetch(unittest.TestCase):
    def setUp(self):
        self.scratch = ROOT / "_test_scratch_fetch"
        self.scratch.mkdir(parents=True, exist_ok=True)
        # Own repository, so exports never write into this project's .git/info/exclude
        subprocess.run(["git", "init", "-q"], cwd=self.scratch, check=True)
        self.sample_py = self.scratch / "sample.py"
        self.sample_py.write_text(
            '"""Sample module docstring."""\n'
            "def foo(x, y):\n"
            '    """Foo helper function."""\n'
            "    return x + y\n\n"
            "class Bar:\n"
            "    def baz(self, val):\n"
            "        return val * 2\n",
            encoding="utf-8",
        )

    def tearDown(self):
        import shutil
        if self.scratch.exists():
            shutil.rmtree(self.scratch, ignore_errors=True)

    def test_parse_fetch_instruction_formats(self):
        ops = p.parse_operations("FETCH src/app.py\nFETCH src/logic.py:10-50\nFETCH utils.py 20-30\nFETCH src/core.py:my_function\nFETCH_FUNCTION api.py:process_data")
        self.assertEqual(len(ops), 5)
        self.assertEqual(ops[0].command, "FETCH")
        self.assertEqual(ops[0].args, ("src/app.py",))
        self.assertEqual(ops[1].args, ("src/logic.py", "10-50"))
        self.assertEqual(ops[2].args, ("utils.py", "20-30"))
        self.assertEqual(ops[3].args, ("src/core.py", "my_function"))
        self.assertEqual(ops[4].args, ("api.py", "process_data"))

    def test_parse_fetch_aliases(self):
        ops = p.parse_operations("READ src/app.py\nGET src/utils.py:5-15\nFETCH_FUNC logic.py:compute")
        self.assertEqual(len(ops), 3)
        self.assertEqual(ops[0].command, "FETCH")
        self.assertEqual(ops[0].args, ("src/app.py",))
        self.assertEqual(ops[1].command, "FETCH")
        self.assertEqual(ops[1].args, ("src/utils.py", "5-15"))
        self.assertEqual(ops[2].command, "FETCH")
        self.assertEqual(ops[2].args, ("logic.py", "compute"))

    def test_handle_fetch_operations_symbol(self):
        rel_path = f"_test_scratch_fetch/sample.py"
        op = Operation("FETCH", (rel_path, "foo"))
        with patch("code_exec.io.fetch._project_root", return_value=self.scratch), \
                patch("code_exec.cli.set_clipboard"):
            body, count, lines, toks = handle_fetch_operations([op])
            self.assertEqual(count, 1)
            self.assertIn("def foo(x, y):", body)
            self.assertNotIn("class Bar", body)

    def test_handle_fetch_operations_class_method(self):
        rel_path = f"_test_scratch_fetch/sample.py"
        op = Operation("FETCH", (rel_path, "Bar.baz"))
        with patch("code_exec.io.fetch._project_root", return_value=self.scratch), \
                patch("code_exec.cli.set_clipboard"):
            body, count, lines, toks = handle_fetch_operations([op])
            self.assertEqual(count, 1)
            self.assertIn("def baz(self", body)
            self.assertIn("Bar.baz", body)
            self.assertNotIn("def foo(", body)

    def test_handle_fetch_operations_react_functional_component(self):
        op = Operation("FETCH", ("tests/fixtures/Component.jsx", "DashboardCard"))
        with patch("code_exec.io.fetch._project_root", return_value=self.scratch), \
                patch("code_exec.cli.set_clipboard"):
            body, count, lines, toks = handle_fetch_operations([op])
            self.assertEqual(count, 1)
            self.assertIn("export function DashboardCard(", body)
            self.assertIn("DashboardCard", body)
            self.assertIn("lines 7-46", body)
            self.assertNotIn("export default DashboardCard;", body)

    def test_handle_fetch_operations_js_arrow_and_class_components(self):
        sample_js = self.scratch / "components.jsx"
        sample_js.write_text(
            "import React from 'react';\n\n"
            "export const Button = ({ onClick, children }) => {\n"
            "  return (\n"
            "    <button onClick={onClick}>\n"
            "      {children}\n"
            "    </button>\n"
            "  );\n"
            "};\n\n"
            "export class Header extends React.Component {\n"
            "  render() {\n"
            "    return <h1>Title</h1>;\n"
            "  }\n"
            "}\n",
            encoding="utf-8",
        )
        rel_path = "_test_scratch_fetch/components.jsx"

        # Arrow function component
        op1 = Operation("FETCH", (rel_path, "Button"))
        with patch("code_exec.io.fetch._project_root", return_value=self.scratch), \
                patch("code_exec.cli.set_clipboard"):
            body1, count, lines, toks = handle_fetch_operations([op1])
            self.assertEqual(count, 1)
            self.assertIn("export const Button = ({ onClick, children }) => {", body1)
            self.assertNotIn("class Header", body1)

        # Class component
        op2 = Operation("FETCH", (rel_path, "Header"))
        with patch("code_exec.io.fetch._project_root", return_value=self.scratch), \
                patch("code_exec.cli.set_clipboard"):
            body2, count, lines, toks = handle_fetch_operations([op2])
            self.assertEqual(count, 1)
            self.assertIn("export class Header extends React.Component {", body2)
            self.assertNotIn("const Button", body2)

    def test_handle_fetch_operations_python_ast_includes_decorators(self):
        decorated_py = self.scratch / "decorated.py"
        decorated_py.write_text(
            "def deco(fn):\n"
            "    return fn\n\n"
            "@deco\n"
            "@deco\n"
            "def handler(x):\n"
            "    return x + 1\n\n"
            "class Service:\n"
            "    @deco\n"
            "    def run(self):\n"
            "        return True\n",
            encoding="utf-8",
        )
        rel_path = "_test_scratch_fetch/decorated.py"
        op_fn = Operation("FETCH", (rel_path, "handler"))
        op_method = Operation("FETCH", (rel_path, "Service.run"))
        with patch("code_exec.io.fetch._project_root", return_value=self.scratch), \
                patch("code_exec.cli.set_clipboard"):
            body_fn, count_fn, _, _ = handle_fetch_operations([op_fn])
            self.assertEqual(count_fn, 1)
            self.assertIn("@deco\n@deco\ndef handler(x):", body_fn)
            self.assertNotIn("class Service:", body_fn)

            body_method, count_method, _, _ = handle_fetch_operations([op_method])
            self.assertEqual(count_method, 1)
            self.assertIn("@deco\n    def run(self):", body_method)
            self.assertNotIn("def handler(x):", body_method)

    def test_handle_fetch_operations_merges_overlapping_and_adjacent_ranges(self):
        ranges_py = self.scratch / "ranges.py"
        ranges_py.write_text(
            "\n".join(f"line_{i} = {i}" for i in range(1, 13)) + "\n",
            encoding="utf-8",
        )
        rel_path = "_test_scratch_fetch/ranges.py"
        ops = [
            Operation("FETCH", (rel_path, "1-4")),
            Operation("FETCH", (rel_path, "3-6")),
            Operation("FETCH", (rel_path, "7-8")),
            Operation("FETCH", (rel_path, "9-10")),
        ]
        with patch("code_exec.io.fetch._project_root", return_value=self.scratch), \
                patch("code_exec.cli.set_clipboard"):
            body, count, total_lines, _ = handle_fetch_operations(ops)
            self.assertEqual(count, 4)
            self.assertIn("lines 1-10 of 12, sha256:", body)
            self.assertEqual(body.count("line_4 = 4"), 1)
            self.assertIn("line_10 = 10", body)
            self.assertNotIn("line_11 = 11", body)

        ops_with_full = [
            Operation("FETCH", (rel_path, "1-3")),
            Operation("FETCH", (rel_path, "")),
        ]
        with patch("code_exec.io.fetch._project_root", return_value=self.scratch), \
                patch("code_exec.cli.set_clipboard"):
            body_full, _, _, _ = handle_fetch_operations(ops_with_full)
            self.assertIn("full file, 12 lines, sha256:", body_full)
            self.assertEqual(body_full.count("line_1 = 1"), 1)

    def test_handle_fetch_operations_symbol_not_found_fallback(self):
        rel_path = f"_test_scratch_fetch/sample.py"
        op = Operation("FETCH", (rel_path, "nonexistent_fn"))
        with patch("code_exec.io.fetch._project_root", return_value=self.scratch), \
                patch("code_exec.cli.set_clipboard"):
            body, count, lines, toks = handle_fetch_operations([op])
            self.assertEqual(count, 1)
            self.assertIn("symbol 'nonexistent_fn' not found", body)
            self.assertIn("candidates:", body)
            self.assertIn("def foo(x, y):", body)

    def test_detect_verification_command_custom_file(self):
        from code_exec.cli import detect_verification_command
        verify_file = ROOT / ".code-exec-verify"
        try:
            verify_file.write_text("pytest -m unit", encoding="utf-8")
            cmd = detect_verification_command()
            self.assertEqual(cmd, "pytest -m unit")
        finally:
            if verify_file.exists():
                verify_file.unlink()

    def test_copy_verification_error_to_clipboard(self):
        from code_exec.cli import copy_verification_error_to_clipboard
        with patch("code_exec.cli.set_clipboard") as mock_set:
            copy_verification_error_to_clipboard(
                cmd="pytest",
                returncode=1,
                output="FAILED test_app.py::test_fail - AssertionError",
                modified_files=["src/app.py"],
            )
            mock_set.assert_called_once()
            clipboard_text = mock_set.call_args[0][0]
            self.assertIn("verification hook failed", clipboard_text)
            self.assertIn("`pytest` (exit code 1)", clipboard_text)
            self.assertIn("`src/app.py`", clipboard_text)
            self.assertIn("FAILED test_app.py::test_fail", clipboard_text)

    def test_handle_fetch_operations_full_file(self):
        rel_path = f"_test_scratch_fetch/sample.py"
        op = Operation("FETCH", (rel_path,))
        with patch("code_exec.io.fetch._project_root", return_value=self.scratch), \
                patch("code_exec.cli.set_clipboard") as mock_set:
            body, count, lines, toks = handle_fetch_operations([op])
            mock_set.assert_called_once()
            self.assertEqual(count, 1)
            self.assertIn("Sample module docstring", body)
            self.assertIn("class Bar", body)

    def test_handle_fetch_operations_line_range(self):
        rel_path = f"_test_scratch_fetch/sample.py"
        op = Operation("FETCH", (rel_path, "2-4"))
        with patch("code_exec.io.fetch._project_root", return_value=self.scratch), \
                patch("code_exec.cli.set_clipboard"):
            body, count, lines, toks = handle_fetch_operations([op])
            self.assertEqual(count, 1)
            self.assertEqual(lines, 3)
            self.assertIn("def foo(x, y):", body)
            self.assertNotIn("class Bar", body)

    def test_apply_plan_pure_fetch_exits_cleanly(self):
        rel_path = f"_test_scratch_fetch/sample.py"
        ops = [Operation("FETCH", (rel_path, "1-3"))]
        with patch("code_exec.io.fetch._project_root", return_value=self.scratch), \
                patch("code_exec.cli.set_clipboard"):
            exit_code = apply_plan(ops, timeout=10)
            self.assertEqual(exit_code, 0)

    def test_python_skeleton_generation(self):
        skel = generate_skeleton(self.sample_py, max_lines=4)
        self.assertIn("def foo(x, y): ...", skel)
        self.assertIn("class Bar: ...", skel)
        self.assertIn("def baz(self, val): ...", skel)

    def test_create_plan_folder_compact_mode(self):
        out_dir = "_test_scratch_fetch/context_out"
        res = create_plan_folder(
            root=self.scratch,
            output_dirname=out_dir,
            export_all=True,
            compact=True,
        )
        self.assertTrue(res["compact"])
        index_file = self.scratch / out_dir / "PROJECT_INDEX.md"
        self.assertTrue(index_file.is_file())
        self.assertIn("Project Skeleton Index", index_file.read_text(encoding="utf-8"))

    def test_context_folder_automatically_added_to_git_exclude(self):
        gitignore = self.scratch / ".gitignore"
        gitignore.write_text("node_modules/\n", encoding="utf-8")
        create_plan_folder(root=self.scratch, output_dirname="exported", export_all=True)
        create_plan_folder(root=self.scratch, output_dirname="exported", export_all=True)

        exclude = (self.scratch / ".git" / "info" / "exclude").read_text(encoding="utf-8").splitlines()
        self.assertEqual(exclude.count("exported/"), 1)
        self.assertEqual(exclude.count(".code_exec/"), 1)
        self.assertEqual(gitignore.read_text(encoding="utf-8"), "node_modules/\n")

    def test_git_exclude_from_subfolder_anchors_nested_paths(self):
        sub = self.scratch / "pkg"
        sub.mkdir()
        self.assertTrue(ensure_git_exclude_entry(sub, "out/context"))
        self.assertFalse(ensure_git_exclude_entry(sub, "out/context"))

        exclude = (self.scratch / ".git" / "info" / "exclude").read_text(encoding="utf-8").splitlines()
        self.assertIn("pkg/out/context/", exclude)
        self.assertFalse((sub / ".gitignore").exists())

    def test_fetched_context_is_git_excluded(self):
        op = p.parse_operations("FETCH _test_scratch_fetch/sample.py")[0]
        with patch("code_exec.io.fetch._project_root", return_value=self.scratch), \
                patch("code_exec.io.fetch.set_clipboard"):
            handle_fetch_operations([op])

        self.assertTrue((self.scratch / ".code_exec" / "context" / "FETCHED_CONTEXT.md").is_file())
        exclude = (self.scratch / ".git" / "info" / "exclude").read_text(encoding="utf-8").splitlines()
        self.assertIn(".code_exec/", exclude)

    def test_code_exec_ignore_file_is_git_excluded_on_startup(self):
        (self.scratch / ".code-exec-ignore").write_text("artifacts/\n", encoding="utf-8")
        with patch("code_exec.cli.ROOT", self.scratch), patch("code_exec.cli.set_clipboard"):
            main(["fetch", "_test_scratch_fetch/sample.py"])

        exclude = (self.scratch / ".git" / "info" / "exclude").read_text(encoding="utf-8").splitlines()
        self.assertIn(".code-exec-ignore", exclude)
        self.assertNotIn("code-exec-ignore", exclude)

    def test_cli_fetch_action(self):
        rel_path = f"_test_scratch_fetch/sample.py:2-4"
        with patch("code_exec.io.fetch._project_root", return_value=self.scratch), \
                patch("code_exec.cli.set_clipboard"):
            ret = main(["fetch", rel_path])
            self.assertEqual(ret, 0)

    def test_handle_fetch_operations_missing_file_raises(self):
        op = Operation("FETCH", ("_test_scratch_fetch/does_not_exist.py",))
        with self.assertRaises(OpError) as ctx:
            handle_fetch_operations([op])
        self.assertIn("FILE_NOT_FOUND", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
