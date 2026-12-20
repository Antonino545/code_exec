import unittest
from pathlib import Path

from code_exec_updater import CORE_MODULES

REPO = Path(__file__).resolve().parent.parent


class ModuleListTests(unittest.TestCase):
    def test_updater_and_package_list_every_module(self):
        modules = sorted(path.name for path in REPO.glob("code_exec*.py"))
        pyproject = (REPO / "pyproject.toml").read_text(encoding="utf-8")
        for name in modules:
            self.assertIn(name, CORE_MODULES)
            self.assertIn(f'"{name[:-3]}"', pyproject)


if __name__ == "__main__":
    unittest.main()
