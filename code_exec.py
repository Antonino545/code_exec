#!/usr/bin/env python3
"""Starts code-exec from a source checkout. The program itself is in src/code_exec/."""
import sys
from pathlib import Path

_SRC = Path(__file__).resolve().parent / "src"
# From this folder `import code_exec` finds this file first: point it at the real package.
__path__ = [str(_SRC / "code_exec")]

if __name__ == "__main__":
    sys.path.insert(0, str(_SRC))
    from code_exec.cli import main

    sys.exit(main())
