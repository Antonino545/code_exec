import inspect
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import code_exec.io.fs as filesystem


class FilesystemContractTests(unittest.TestCase):
    def test_both_filesystems_take_the_same_arguments(self):
        for name in filesystem.PlanFS.__abstractmethods__:
            virtual = list(inspect.signature(getattr(filesystem.VirtualFS, name)).parameters)
            real = list(inspect.signature(getattr(filesystem.RealFS, name)).parameters)
            self.assertEqual(virtual, real, name)

    def test_dry_run_and_real_run_end_in_the_same_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()

            def steps(fs, base):
                base.mkdir()
                (base / "keep.txt").write_text("old\n")
                fs.write(base / "new/deep/a.txt", "a\n")
                fs.write(base / "keep.txt", "changed\n")
                fs.copy(base / "new/deep/a.txt", base / "b.txt")
                fs.move(base / "b.txt", base / "c.txt")
                fs.touch(base / "empty.txt")
                fs.mkdir(base / "folder")
                fs.delete(base / "new")
                names = ["keep.txt", "new", "new/deep/a.txt", "b.txt", "c.txt", "empty.txt", "folder"]
                return [
                    (n, fs.lexists(base / n), fs.is_file(base / n), fs.is_dir(base / n),
                     fs.read(base / n) if fs.is_file(base / n) else None)
                    for n in names
                ]

            with patch.object(filesystem, "ROOT", root), \
                 patch.object(filesystem, "BACKUP_ROOT", root / ".code_exec/backups"):
                virtual = steps(filesystem.VirtualFS(), root / "v")
                real = steps(filesystem.RealFS(timeout=5), root / "r")
        self.assertEqual(virtual, real)


if __name__ == "__main__":
    unittest.main()
