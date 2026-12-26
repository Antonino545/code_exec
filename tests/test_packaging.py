import re
import subprocess
import sys
import unittest
from pathlib import Path

from code_exec.core.updater import CORE_MODULES

REPO = Path(__file__).resolve().parent.parent
SOURCES = sorted(path.relative_to(REPO).as_posix() for path in REPO.glob("src/code_exec/**/*.py"))


class PackagingTests(unittest.TestCase):
    def test_updater_lists_exactly_the_program_files(self):
        listed = [name for name in CORE_MODULES if name.startswith("src/")]
        self.assertEqual(sorted(listed), SOURCES)
        for name in CORE_MODULES:
            self.assertTrue((REPO / name).is_file(), name)

    def test_package_lists_every_folder(self):
        text = (REPO / "pyproject.toml").read_text(encoding="utf-8")
        listed = re.findall(r'"(code_exec[\w.]*)"', text.split("packages = [", 1)[1].split("]", 1)[0])
        folders = {name[len("src/"):].rsplit("/", 1)[0].replace("/", ".") for name in SOURCES}
        self.assertEqual(set(listed), folders)

    def test_checkout_launcher_starts_from_any_folder(self):
        result = subprocess.run([sys.executable, str(REPO / "code_exec.py"), "--version"], cwd=REPO.parent,
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("code-exec", result.stdout)


if __name__ == "__main__":
    unittest.main()
