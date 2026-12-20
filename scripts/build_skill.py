#!/usr/bin/env python3
"""Rebuild skills/code-exec/SKILL.md from code_exec_instructions.md, the only file to edit."""
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SKILL = REPO / "skills/code-exec/SKILL.md"


def main() -> None:
    header = SKILL.read_text(encoding="utf-8").split("---\n", 2)[1]
    body = (REPO / "code_exec_instructions.md").read_text(encoding="utf-8")
    SKILL.write_text(f"---\n{header}---\n\n{body}", encoding="utf-8")


if __name__ == "__main__":
    main()
