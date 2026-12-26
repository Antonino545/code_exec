import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from code_exec.plan.export import (
    ExportCancelled, add_ignore_entries, create_plan_bundle, create_plan_folder, generate_skeleton, is_path_ignored, heavy_items,
)
from code_exec.ui.terminal import ui
from code_exec.ui.messages import format_size


class LargeExportTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        (self.root / "app.py").write_text("x = 1\n", encoding="utf-8")

    def bundle(self, **kwargs):
        res = create_plan_bundle(root=self.root, **kwargs)
        return res, (self.root / ".code_exec/PROJECT_CONTEXT.md").read_text(encoding="utf-8")

    def add_heavy(self):
        (self.root / "data").mkdir()
        (self.root / "data" / "big.csv").write_text("1,2,3\n" * 300_000, encoding="utf-8")

    def test_binary_files_are_skipped(self):
        (self.root / "weights.npz").write_bytes(b"PK\x03\x04\0\0" * 1000)
        res, text = self.bundle()
        self.assertEqual((res["included"], res["binary"]), (1, 1))
        self.assertNotIn("weights.npz", text)

    def test_long_lines_are_clipped_only_in_outlines(self):
        nb = self.root / "nb.ipynb"
        nb.write_text('{"image": "' + "A" * 100_000 + '"}', encoding="utf-8")
        self.assertLess(len(generate_skeleton(nb, root=self.root)), 600)
        self.assertIn("A" * 100_000, self.bundle(compact=False)[1])

    def test_review_excludes_patterns(self):
        self.add_heavy()
        res, text = self.bundle(compact=False, review=lambda sizes, target: ["data/"])
        self.assertEqual((res["included"], res["ignored"]), (1, 1))
        self.assertNotIn("big.csv", text)
        self.assertEqual(res["ignore_added"], ["data/"])
        self.assertEqual((self.root / ".code_exec/ignore").read_text(encoding="utf-8"), "data/\n")
        self.bundle(compact=False, review=lambda sizes, target: self.fail("asked again"))

    def test_gitignore_still_applies_after_creating_ignore_file(self):
        self.add_heavy()
        (self.root / ".gitignore").write_text("private.txt\n", encoding="utf-8")
        (self.root / "private.txt").write_text("hidden", encoding="utf-8")
        for _ in range(2):
            res, text = self.bundle(compact=False, review=lambda sizes, target: ["data/"])
            self.assertNotIn("private.txt`", text)
            self.assertEqual(res["ignore_file"], ".code_exec/ignore + .gitignore")
        self.assertEqual((self.root / ".gitignore").read_text(encoding="utf-8"), "private.txt\n")

    def test_entries_are_appended_without_duplicates(self):
        path = self.root / ".code_exec" / "ignore"
        path.parent.mkdir()
        path.write_text("# mine\ndata/", encoding="utf-8")
        self.assertEqual(add_ignore_entries(self.root, ["data/", "*.csv", "*.csv"]), ["*.csv"])
        self.assertEqual(path.read_text(encoding="utf-8"), "# mine\ndata/\n*.csv\n")

    def test_anchored_pattern_spares_namesakes(self):
        self.assertTrue(is_path_ignored(Path("data/a.csv"), False, ["/data/"]))
        self.assertFalse(is_path_ignored(Path("src/data/a.py"), False, ["/data/"]))

    def test_cancel_keeps_previous_exports(self):
        self.add_heavy()
        old = self.root / ".code_exec" / "PROJECT_CONTEXT.md"
        old.parent.mkdir()
        old.write_text("old", encoding="utf-8")
        (self.root / ".code_exec/context").mkdir()
        with self.assertRaises(ExportCancelled):
            create_plan_bundle(root=self.root, compact=False, review=lambda sizes, target: None)
        self.assertEqual(old.read_text(encoding="utf-8"), "old")
        self.assertTrue((self.root / ".code_exec/context").is_dir())
        self.assertFalse((self.root / ".code_exec/ignore").exists())

    def test_small_export_is_not_reviewed(self):
        self.bundle(review=lambda sizes, target: self.fail("reviewed a small export"))

    def test_heavy_items_name_the_culprit_without_noise(self):
        sizes = {"a/b/x/1": 500, "a/b/x/2": 400, "a/c/tiny": 10, "docs/m": 90, "docs/n": 80, "z.py": 1}
        self.assertEqual(heavy_items(sizes), [("a/b/x/", 900), ("docs/", 170)])
        self.assertEqual(heavy_items({"src/dump.json": 99, "src/a.py": 1}), [("src/dump.json", 99)])
        self.assertEqual(len(heavy_items({f"f{i}": 1 for i in range(100)})), 3)

    def test_prompt_answers(self):
        two = {"data/a.csv": 900_000, "data/b.csv": 900_000, "logs/a": 700_000, "logs/b": 700_000}
        cases = (
            (two, [""], []), (two, ["n"], []), (two, ["q"], None), (two, ["y", "1,2"], ["/data/", "/logs/"]),
            (two, ["2"], ["/logs/"]), (two, ["*.csv"], ["*.csv"]), (two, ["99", "*.nope", "1"], ["/data/"]),
            ({"data/big.csv": 2_000_000}, ["y"], ["/data/big.csv"]),
        )
        for sizes, answers, expected in cases:
            with self.subTest(answers=answers), \
                    patch("code_exec.ui.keys.supported", return_value=False), \
                    patch.object(ui, "prompt_choice", side_effect=answers) as prompt:
                self.assertEqual(ui.review_large_export(sizes, ".code-exec-ignore"), expected)
                self.assertEqual(prompt.call_count, len(answers))

    def test_checklist_keys(self):
        two = {"data/a": 900_000, "data/b": 900_000, "logs/a": 700_000, "logs/b": 700_000}
        cases = (
            (["enter"], []), (["esc"], None), (["q"], None), ([" ", "enter"], ["/data/"]),
            (["down", " ", "enter"], ["/logs/"]), ([" ", "down", " ", "enter"], ["/data/", "/logs/"]),
            ([" ", " ", "enter"], []), ([" ", "esc"], None),
        )
        for pressed, expected in cases:
            with self.subTest(pressed=pressed), patch("code_exec.ui.keys.supported", return_value=True), \
                    patch("code_exec.ui.keys.key_reader") as reader, patch("sys.stdout", io.StringIO()):
                reader.return_value.__enter__.return_value = iter(pressed).__next__
                self.assertEqual(ui.review_large_export(two, ".code-exec-ignore"), expected)

    def test_ignored_files_are_listed_by_rule(self):
        self.add_heavy()
        (self.root / ".git").mkdir()
        (self.root / ".git" / "HEAD").write_text("x", encoding="utf-8")
        (self.root / "run.log").write_text("x", encoding="utf-8")
        (self.root / "w.npz").write_bytes(b"\0" * 10)
        res, _ = self.bundle(compact=False, review=lambda sizes, target: ["data/"])
        self.assertEqual((res["ignored"], res["binary"]), (2, 1))
        text = (self.root / res["ignored_list"]).read_text(encoding="utf-8")
        for expected in ("  *.log\n    run.log", "    1  data/\n", "  binary files\n    w.npz"):
            self.assertIn(expected, text)
        self.assertNotIn("HEAD", text)

    def test_fully_ignored_folders_are_listed_once(self):
        for name in ("out/a/1.log", "out/a/2.log", "out/b/3.log", "mixed/4.log", "mixed/5.log", "mixed/keep.py", "out/c.png"):
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            (self.root / name).write_text("x", encoding="utf-8")
        res, _ = self.bundle()
        text = (self.root / res["ignored_list"]).read_text(encoding="utf-8")
        self.assertEqual(
            text,
            "Files left out of the last export: 6\n\n== Whole folders\n    4  out/\n\n"
            "== Single files, by rule\n  *.log\n    mixed/4.log\n    mixed/5.log\n",
        )

    def test_everything_generated_stays_in_the_tool_folder(self):
        self.add_heavy()
        (self.root / ".code-exec-ignore").write_text("notes.txt\n", encoding="utf-8")
        (self.root / "notes.txt").write_text("x", encoding="utf-8")
        before = {p.name for p in self.root.iterdir()}
        _, text = self.bundle(compact=False, review=lambda sizes, target: ["data/"])
        self.assertNotIn("File: `notes.txt`", text)  # the user's own ignore file still counts
        create_plan_folder(root=self.root)
        self.assertEqual({p.name for p in self.root.iterdir()} - before, {".code_exec"})

    def test_old_root_exports_are_removed_but_user_files_are_not(self):
        (self.root / "context").mkdir()
        (self.root / "context" / "theme.js").write_text("mine", encoding="utf-8")
        (self.root / "context" / "FETCHED_CONTEXT.md").write_text("old", encoding="utf-8")
        bundle = self.root / "PROJECT_CONTEXT.md"
        bundle.write_text("my own notes", encoding="utf-8")
        self.bundle()
        self.assertEqual([p.name for p in (self.root / "context").iterdir()], ["theme.js"])
        self.assertTrue(bundle.exists())
        bundle.write_text("> Auto-generated by `code-exec export-context --bundle`.", encoding="utf-8")
        self.bundle()
        self.assertFalse(bundle.exists())

    def test_asks_only_once_even_if_still_large(self):
        self.add_heavy()
        (self.root / "more.txt").write_text("y\n" * 900_000, encoding="utf-8")
        calls = []
        self.bundle(compact=False, review=lambda sizes, target: calls.append(1) or ["data/"])
        self.assertEqual(len(calls), 1)

    def test_scan_animation_stops_before_the_card(self):
        with ui.scanning(), \
                patch("code_exec.ui.keys.supported", return_value=False), \
                patch.object(ui, "prompt_choice", return_value=""), \
                patch.object(ui, "_card", side_effect=lambda *a, **k: self.assertIsNone(ui._active_search)) as card:
            self.assertIsNotNone(ui._active_search)
            ui.review_large_export({"data/big.csv": 2_000_000}, ".code-exec-ignore")
            card.assert_called_once()

    def test_format_size(self):
        self.assertEqual(format_size(135891.5), "132.7 MB")
        self.assertEqual(format_size(12.3), "12.3 KB")
