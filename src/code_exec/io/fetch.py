"""
src/code_exec/io/fetch.py - Gathers the files, ranges and symbols the AI asked for with FETCH.
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

from code_exec.plan.symbols import find_symbols
from code_exec.io.fs import read_text, safe_path
from code_exec.core.host import _project_root, set_clipboard, set_clipboard_file
from code_exec.core.types import OpError, Operation


def _find_symbol_range(target_path: Path, content: str, symbol: str) -> tuple[int, int, str] | None:
    """Finds start/end lines (1-indexed) and kind for a function or class symbol."""
    suffix = target_path.suffix.lower()
    clean_sym = symbol.strip()

    # 0. The same finder REPLACE_SYMBOL uses, so both agree on where a symbol starts and ends
    found = find_symbols(target_path.name, content, clean_sym)
    if found:
        return found[0].start + 1, found[0].end + 1, found[0].name

    # 1. Python AST resolution
    if suffix == ".py":
        import ast
        try:
            tree = ast.parse(content)
            # Support Class.method or top-level symbol
            parts = clean_sym.split(".")
            if len(parts) == 1:
                target_name = parts[0]
                for node in ast.walk(tree):
                    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                        if node.name == target_name:
                            kind = "class" if isinstance(node, ast.ClassDef) else "def"
                            deco_lines = [getattr(d, "lineno", node.lineno) for d in getattr(node, "decorator_list", [])]
                            start = min([node.lineno, *deco_lines])
                            end = getattr(node, "end_lineno", node.lineno)
                            return start, end, f"{kind} {node.name}"
            elif len(parts) == 2:
                cls_name, method_name = parts
                for node in ast.walk(tree):
                    if isinstance(node, ast.ClassDef) and node.name == cls_name:
                        for sub in node.body:
                            if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)) and sub.name == method_name:
                                deco_lines = [getattr(d, "lineno", sub.lineno) for d in getattr(sub, "decorator_list", [])]
                                start = min([sub.lineno, *deco_lines])
                                end = getattr(sub, "end_lineno", sub.lineno)
                                return start, end, f"{cls_name}.{sub.name}"
        except Exception:
            pass

    # 2. General regex fallback for JS/TS/Python/etc.
    lines = content.splitlines()
    escaped = re.escape(clean_sym)
    pattern = re.compile(
        rf"(?:export\s+)?(?:async\s+)?(?:def|function|class|interface|type|const|let|var)\s+{escaped}\b"
        rf"|[bB]?{escaped}\s*=\s*(?:async\s+)?(?:function|\()"
    )
    for idx, line in enumerate(lines):
        if pattern.search(line):
            start_lineno = idx + 1
            # Determine end by looking at indentation or matching braces
            base_indent = len(line) - len(line.lstrip())
            end_lineno = start_lineno
            brace_count = line.count("{") - line.count("}")
            seen_open = "{" in line
            for j in range(idx + 1, len(lines)):
                next_line = lines[j]
                if seen_open:
                    brace_count += next_line.count("{") - next_line.count("}")
                    end_lineno = j + 1
                    if brace_count <= 0:
                        break
                else:
                    if not next_line.strip():
                        continue
                    indent = len(next_line) - len(next_line.lstrip())
                    if indent <= base_indent:
                        break
                    end_lineno = j + 1
            return start_lineno, end_lineno, clean_sym

    return None


def handle_fetch_operations(fetch_ops: list[Operation]) -> tuple[str, int, int, int]:
    """Reads requested files/ranges/symbols, formats them for AI context, and copies to clipboard."""
    from code_exec.plan.export import estimate_tokens
    sections = [
        "## Requested File Context\n",
        "> The following file contents were requested via `FETCH` for accurate edits.\n",
    ]
    total_lines = 0
    grouped_files: dict[str, dict] = {}
    file_order: list[str] = []
    fallback_sections: list[str] = []

    for op in fetch_ops:
        path_str = op.args[0]
        spec_str = op.args[1] if len(op.args) > 1 and op.args[1] else None
        target_path = safe_path(path_str)
        if not target_path.is_file():
            raise OpError(f"ERR|FILE_NOT_FOUND|{path_str}")
        content = read_text(target_path)
        lines = content.splitlines()
        total_file_lines = len(lines)
        ext = target_path.suffix.lstrip(".")

        if path_str not in grouped_files:
            grouped_files[path_str] = {
                "content": content,
                "lines": lines,
                "total_file_lines": total_file_lines,
                "ext": ext,
                "full": False,
                "spans": [],  # list[tuple[int, int, str | None]]
            }
            file_order.append(path_str)

        entry = grouped_files[path_str]

        if not spec_str:
            entry["full"] = True
            continue

        m = re.match(r"^(\d+)(?:-(\d+))?$", spec_str)
        if m:
            start = max(1, int(m.group(1)))
            end = min(total_file_lines, int(m.group(2))) if m.group(2) else total_file_lines
            if start > end:
                start, end = end, start
            entry["spans"].append((start, end, None))
            continue

        sym_match = _find_symbol_range(target_path, content, spec_str)
        if sym_match:
            start, end, label = sym_match
            entry["spans"].append((start, end, label))
        else:
            candidate_names = re.findall(
                r"(?:class|def|async def|function|export function|const)\s+([A-Za-z_][A-Za-z0-9_]*)",
                content,
            )
            unique_syms = list(dict.fromkeys(candidate_names))[:8]
            hint = ", ".join(unique_syms) if unique_syms else "none"
            preview_lines = lines[: min(40, total_file_lines)]
            body = "\n".join(preview_lines)
            digest = hashlib.sha256(body.encode("utf-8")).hexdigest()[:8]
            header = (
                f"### `{path_str}` (symbol '{spec_str}' not found; candidates: {hint}; "
                f"showing lines 1-{len(preview_lines)} of {total_file_lines}, sha256:{digest})\n"
            )
            total_lines += len(preview_lines)
            fallback_sections.append(f"{header}```{ext}\n{body}\n```\n")

    for path_str in file_order:
        entry = grouped_files[path_str]
        content = entry["content"]
        lines = entry["lines"]
        total_file_lines = entry["total_file_lines"]
        ext = entry["ext"]

        if entry["full"]:
            digest = hashlib.sha256(content.encode("utf-8")).hexdigest()[:8]
            header = f"### `{path_str}` (full file, {total_file_lines} lines, sha256:{digest})\n"
            total_lines += total_file_lines
            sections.append(f"{header}```{ext}\n{content}\n```\n")
            continue

        spans = sorted(entry["spans"], key=lambda s: (s[0], s[1]))
        merged: list[tuple[int, int, list[str]]] = []
        for start, end, label in spans:
            if not merged:
                merged.append((start, end, [label] if label else []))
                continue
            prev_start, prev_end, prev_labels = merged[-1]
            if start <= prev_end + 1:
                new_end = max(prev_end, end)
                new_labels = list(prev_labels)
                if label and label not in new_labels:
                    new_labels.append(label)
                merged[-1] = (prev_start, new_end, new_labels)
            else:
                merged.append((start, end, [label] if label else []))

        for start, end, labels in merged:
            selected_lines = lines[start - 1 : end]
            body = "\n".join(selected_lines)
            digest = hashlib.sha256(body.encode("utf-8")).hexdigest()[:8]
            label_part = f"{', '.join(labels)}, " if labels else ""
            header = f"### `{path_str}` ({label_part}lines {start}-{end} of {total_file_lines}, sha256:{digest})\n"
            total_lines += len(selected_lines)
            sections.append(f"{header}```{ext}\n{body}\n```\n")

    sections.extend(fallback_sections)

    sections.append("> You can now emit the executable ````code_exec```` plan block based on the exact lines above.")
    result_text = "\n".join(sections)
    tokens = estimate_tokens(result_text)

    # If payload is very large (> 18,000 tokens or > 75 KB), save to a file and notify clipboard
    MAX_CLIPBOARD_TOKENS = 18000
    MAX_CLIPBOARD_BYTES = 75 * 1024

    from code_exec.plan.export import CONTEXT_DIR, STATE_DIR, ensure_git_exclude_entry
    ensure_git_exclude_entry(_project_root(), STATE_DIR)
    out_folder = _project_root() / CONTEXT_DIR
    out_folder.mkdir(parents=True, exist_ok=True)
    dump_path = out_folder / "FETCHED_CONTEXT.md"
    dump_path.write_text(result_text, encoding="utf-8")

    # If payload is large, copy the actual file to clipboard so Cmd+V / Ctrl+V attaches the file
    if tokens > MAX_CLIPBOARD_TOKENS or len(result_text.encode("utf-8")) > MAX_CLIPBOARD_BYTES:
        copied_file = set_clipboard_file(dump_path)
        if not copied_file:
            set_clipboard(result_text)
    else:
        set_clipboard(result_text)

    return result_text, len(fetch_ops), total_lines, tokens
