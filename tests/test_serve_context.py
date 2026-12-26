import tempfile
import unittest
from pathlib import Path

from code_exec.runtime.serve import _MAX_PROJECT_CONTEXT_BYTES, _is_extension_request, _read_project_context


class ProjectContextBundleTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.bundle = self.root / ".code_exec" / "PROJECT_CONTEXT.md"
        self.bundle.parent.mkdir()

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_reads_the_existing_project_bundle(self):
        self.bundle.write_text("# Project context", encoding="utf-8")

        self.assertEqual(_read_project_context(self.root), "# Project context")

    def test_missing_bundle_explains_how_to_create_it(self):
        with self.assertRaisesRegex(FileNotFoundError, "code-exec bundle"):
            _read_project_context(self.root)

    def test_rejects_a_bundle_symlink_outside_project_root(self):
        outside = self.root.parent / (self.root.name + "-outside.md")
        outside.write_text("private data", encoding="utf-8")
        self.bundle.symlink_to(outside)
        try:
            with self.assertRaisesRegex(PermissionError, "inside the project root"):
                _read_project_context(self.root)
        finally:
            outside.unlink(missing_ok=True)

    def test_rejects_oversized_bundles(self):
        self.bundle.write_bytes(b"x" * (_MAX_PROJECT_CONTEXT_BYTES + 1))

        with self.assertRaisesRegex(ValueError, "5 MiB transfer limit"):
            _read_project_context(self.root)

    def test_context_access_is_limited_to_the_extension(self):
        self.assertTrue(_is_extension_request("chrome-extension://abc", ""))
        self.assertTrue(_is_extension_request("", "extension"))
        self.assertFalse(_is_extension_request("", ""))
        self.assertFalse(_is_extension_request("https://gemini.google.com", "extension"))


if __name__ == "__main__":
    unittest.main()
