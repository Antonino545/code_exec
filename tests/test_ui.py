"""Terminal UI: layout, fallbacks, keyboard handling and screens."""
import io
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import code_exec.cli as code_exec
import code_exec.ui.keys as keys
from code_exec.runtime.policy import Assessment
from code_exec.core.types import Operation
from code_exec.ui.terminal import TerminalUI
from code_exec.ui.base import _ANSI_STRIP_RE, _fit, _vlen, _wrap, sanitize


def make_ui(width=None, colour=False, unicode=True):
    ui = TerminalUI()
    ui.unicode = unicode
    ui.palette.enabled = colour
    ui.palette.RESET = "\033[0m" if colour else ""
    ui.palette.BOLD = "\033[1m" if colour else ""
    ui.palette._apply_theme("claude")
    if width is not None:
        ui._width = lambda max_cols=None: width
    return ui


def capture(func, *args, **kwargs):
    out = io.StringIO()
    with redirect_stdout(out), redirect_stderr(out):
        result = func(*args, **kwargs)
    return result, out.getvalue()


PLAN = [
    Operation("CREATE", ("src/日本語/файл-🎉.py",), "x = 1\ny = 2"),
    Operation("APPEND", ("src/日本語/файл-🎉.py",), "z = 3"),
    Operation("RUN", ("python3 -m pytest " + "tests/very_long_directory_name/" * 6,)),
    Operation("COMMIT", ("A commit message that is rather long " * 3,)),
]


class TextTests(unittest.TestCase):
    def test_wide_and_combining_characters(self):
        self.assertEqual(_vlen("ab"), 2)
        self.assertEqual(_vlen("日本"), 4)
        self.assertEqual(_vlen("🎉"), 2)
        self.assertEqual(_vlen("e\u0301"), 1)
        self.assertEqual(_vlen("\033[31mab\033[0m"), 2)

    def test_fit_never_exceeds_the_width(self):
        for text in ("日本語テキスト", "\033[31mhello world\033[0m", "a🎉b🎉c"):
            for width in range(1, 12):
                self.assertLessEqual(_vlen(_fit(text, width)), width)

    def test_wrap_keeps_text_and_colour(self):
        text = "  \033[31m" + "word " * 20 + "\033[0m"
        lines = _wrap(text, 24)
        self.assertTrue(all(_vlen(line) <= 24 for line in lines))
        self.assertEqual(" ".join(_ANSI_STRIP_RE.sub("", l).strip() for l in lines).split(), ["word"] * 20)
        self.assertTrue(all("\033[31m" in line for line in lines))

    def test_control_codes_from_content_are_removed(self):
        self.assertEqual(sanitize("a\033[2Jb\033]0;title\ac\rd"), "abcd")


class LayoutTests(unittest.TestCase):
    def test_plan_stays_inside_every_width(self):
        for width in (24, 36, 47, 48, 60, 100):
            for colour in (False, True):
                with self.subTest(width=width, colour=colour):
                    ui = make_ui(width, colour)
                    _, out = capture(ui.show_plan, PLAN, "a RUN command", 1)
                    self.assertLessEqual(max(_vlen(line) for line in out.split("\n")), width)

    def test_narrow_panels_drop_side_borders(self):
        _, out = capture(make_ui(30).render_panel, " Title ", ["  body"])
        self.assertNotIn("│", out)
        self.assertIn("body", out)

    def test_ascii_and_no_colour(self):
        ui = make_ui(80, unicode=False)
        _, out = capture(ui.show_plan, PLAN[:2])
        self.assertNotIn("\033", out)
        for glyph in "╭╮╰╯│─▲✓◆":
            self.assertNotIn(glyph, out)

    def test_plan_groups_files_and_shows_only_supplied_verdicts(self):
        ui = make_ui(100)
        _, plain = capture(ui.show_plan, PLAN)
        self.assertIn("2 changes", plain)
        self.assertIn("4 operations · 1 file", plain)
        self.assertNotIn("approval", plain)
        verdicts = Assessment(asks=[(f"RUN {PLAN[2].args[0]}", "uses the network")])
        _, judged = capture(ui.show_plan, PLAN, assessment=verdicts)
        self.assertIn("needs approval · uses the network", judged)
        _, allowed = capture(ui.show_plan, PLAN, assessment=Assessment())
        self.assertIn("no approval needed", allowed)

    def test_diff_has_line_numbers_and_file_headers(self):
        diff = "--- a/f.py\n+++ b/f.py\n@@ -3,2 +3,2 @@\n keep\n-old\n+new\n"
        _, out = capture(make_ui(80).show_diff, diff)
        self.assertIn("f.py", out)
        self.assertIn("   3    3 │  keep", out)
        self.assertIn("   4      │ -old", out)
        self.assertIn("        4 │ +new", out)


class ScreenTests(unittest.TestCase):
    def test_success_and_dry_run(self):
        ui = make_ui(80)
        _, out = capture(lambda: (ui.start_apply(1), ui.step_done(1, 1, "Created a"), ui.done()))
        self.assertIn("1/1 steps", out)
        self.assertIn("code-exec undo", out)
        _, out = capture(ui.dry_run)
        self.assertIn("unchanged", out)

    def test_stopped_run_lists_what_did_not_complete(self):
        ui = make_ui(80)
        operations = [Operation("CREATE", ("a.txt",), "a"), Operation("RUN", ("make test",))]

        def run():
            ui.show_plan(operations)
            ui.start_apply(2)
            ui.step_done(1, 2, "Created a.txt")
            ui.command_failed("Command failed (exit 1): make test\n\nOutput:\nSECRET-TAIL", None)

        _, out = capture(run)
        failure = out[out.index("Command failed"):]
        self.assertIn("Not completed", failure)
        self.assertIn("make test", failure)
        self.assertNotIn("SECRET-TAIL", failure)

    def test_long_coded_errors_are_shortened(self):
        _, out = capture(make_ui(80).error, "ERR|SEARCH_NOT_FOUND|x\n" + "\n".join(f"line {n}" for n in range(200)))
        self.assertIn("more lines in the clipboard diagnostic", out)
        self.assertNotIn("line 199", out)

    def test_cancel_and_warning(self):
        ui = make_ui(80)
        self.assertIn("No files were modified", capture(ui.cancelled)[1])
        self.assertIn("careful", capture(ui.warn, "careful")[1])


class KeyTests(unittest.TestCase):
    def pick(self, presses, **kwargs):
        feed = iter(presses)
        return keys.select_value(["a", "b", "c"], kwargs.pop("default", "a"), lambda v: [v],
                                 lambda: next(feed), lambda text: None, **kwargs)

    def test_arrows_wrap_and_enter_selects(self):
        self.assertEqual(self.pick([keys.DOWN, keys.DOWN, keys.ENTER]), "c")
        self.assertEqual(self.pick([keys.UP, keys.ENTER]), "c")
        self.assertEqual(self.pick([keys.ENTER], default="b"), "b")

    def test_shortcuts_and_escape(self):
        self.assertEqual(self.pick(["x", "c"], shortcuts={"c": "c"}), "c")
        self.assertEqual(self.pick([keys.ESC], cancel="a", default="c"), "a")

    def test_decoding(self):
        self.assertEqual(keys.decode("\x1b[A"), keys.UP)
        self.assertEqual(keys.decode("\xe0P"), keys.DOWN)
        self.assertEqual(keys.decode("\r"), keys.ENTER)
        self.assertEqual(keys.decode("Y"), "y")
        with self.assertRaises(KeyboardInterrupt):
            keys.decode("\x03")
        with self.assertRaises(EOFError):
            keys.decode("\x04")

    def test_disabled_without_a_terminal(self):
        with patch.dict(os.environ, {"CODE_EXEC_PLAIN": ""}), patch("sys.stdin.isatty", return_value=False):
            self.assertFalse(keys.supported())


class PromptTests(unittest.TestCase):
    def setUp(self):
        self.ui = make_ui(80)
        patcher = patch.object(self.ui, "clipboard_status", return_value=("empty", 0))
        patcher.start()
        self.addCleanup(patcher.stop)

    def menu(self, **input_behaviour):
        with patch("builtins.input", **input_behaviour):
            return capture(self.ui.interactive_menu, Path(tempfile.gettempdir()))[0]

    def test_menu_shortcuts_are_unchanged(self):
        expected = {"1": "b", "2": "3", "3": "1", "4": "6", "5": "w",
                    "h": "4", "m": "m", "undo": "undo", "": "q"}
        for typed, code in expected.items():
            with self.subTest(typed=typed):
                self.assertEqual(self.menu(return_value=typed), code)

    def test_menu_eof_and_interrupt_exit(self):
        for error in (EOFError, KeyboardInterrupt):
            with self.subTest(error=error):
                self.assertEqual(self.menu(side_effect=error), "q")

    def test_approval_never_defaults_to_yes(self):
        for behaviour in ({"return_value": ""}, {"side_effect": EOFError}):
            with self.subTest(**behaviour), patch("builtins.input", **behaviour):
                self.assertEqual(capture(self.ui.approve, [], [])[0], "no")

    def test_approval_interrupt_propagates(self):
        with patch("builtins.input", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            capture(self.ui.approve, [], [])

    def test_clipboard_status(self):
        ui = make_ui(80)
        with patch("code_exec.plan.parser.get_clipboard", return_value="```code_exec\nMKDIR a\n```"):
            self.assertEqual(ui.clipboard_status(), ("ready", 1))
        with patch("code_exec.plan.parser.get_clipboard", return_value="just some prose"):
            self.assertEqual(ui.clipboard_status(), ("empty", 0))
        with patch("code_exec.plan.parser.get_clipboard", side_effect=RuntimeError):
            self.assertEqual(ui.clipboard_status(), ("unknown", 0))


class CliCompatibilityTests(unittest.TestCase):
    def test_secondary_commands_still_work_without_a_terminal(self):
        for argv, expected in (
            (["--version"], "code-exec 1.3.0"),
            (["themes"], "tokyo-night"),
            (["theme"], "code-exec theme <name>"),
            (["--help"], "code-exec apply"),
        ):
            with self.subTest(argv=argv):
                code, out = capture(code_exec.main, argv)
                self.assertEqual(code, 0)
                self.assertIn(expected, out)
        self.assertEqual(capture(code_exec.main, ["theme", "nope"])[0], 1)

    def test_apply_and_its_number_are_known_commands(self):
        with tempfile.TemporaryDirectory() as tmp:
            for action in ("apply", "3"):
                with self.subTest(action=action), \
                        patch("code_exec.cli.read_input", return_value="```code_exec\nMKDIR made\n```"), \
                        patch("code_exec.runtime.execution.set_clipboard"):
                    code, out = capture(code_exec.main, ["-C", tmp, action, "--dry-run"])
                    self.assertEqual(code, 0, out)
                    self.assertNotIn("Unknown command", out)


if __name__ == "__main__":
    unittest.main()
