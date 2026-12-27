"""
src/code_exec/plan/skeleton.py - Describe a file briefly: outline, purpose, imports.
"""
from __future__ import annotations

import ast
import re
import warnings
from pathlib import Path, PurePosixPath

def estimate_tokens(text: str) -> int:
    """Estimates LLM token count using a blend of whitespace splits and character length."""
    if not text:
        return 0
    words = len(text.split())
    chars = len(text)
    # Heuristic: ~4 chars per token for code/prose, blended with word count
    return max(words, int(chars / 3.8))


def _skeleton_header(rel_name: str, lines: list[str], comment: str = "//") -> list[str]:
    return [
        f"{comment} Skeleton: {rel_name} ({len(lines)} lines)",
        f"{comment} Use 'FETCH {rel_name}:<start>-<end>' to inspect full implementation\n",
    ]


def _flush_doc(out_lines: list[str], curr_doc: list[str], keep: int) -> None:
    """Attaches the last `keep` pending doc lines to the declaration that follows them."""
    out_lines.extend(curr_doc[-keep:])
    curr_doc.clear()


def _finish_skeleton(out_lines: list[str], lines: list[str], comment: str = "//") -> str | None:
    """None when nothing beyond the header was found, so the caller can fall back."""
    if len(out_lines) <= 2:
        return None
    return "\n".join(out_lines) + f"\n\n{comment} ... [{len(lines)} total lines]\n"


def _extract_go_skeleton(rel_name: str, lines: list[str]) -> str | None:
    out_lines = _skeleton_header(rel_name, lines)
    curr_doc: list[str] = []
    in_import_block = False
    in_const_var_block = False
    import_count = 0

    fn_pattern = re.compile(r"^func\s+(?:\([^)]+\)\s+)?([A-Za-z0-9_]+)\s*\([^)]*\)")
    type_pattern = re.compile(r"^type\s+([A-Za-z0-9_]+)\s+(struct|interface|[A-Za-z0-9_*\[\]]+)")

    for idx, ln in enumerate(lines, 1):
        raw_stripped = ln.strip()

        if ln.startswith("//"):
            curr_doc.append(raw_stripped)
            continue

        if ln.startswith("package "):
            out_lines.append(ln.rstrip())
            curr_doc.clear()
            continue

        if ln.startswith("import ("):
            in_import_block = True
            out_lines.append("import ( ... )")
            curr_doc.clear()
            continue
        if in_import_block:
            if ln.startswith(")"):
                in_import_block = False
            continue
        if ln.startswith("import "):
            if import_count == 0:
                out_lines.append(ln.rstrip())
            import_count += 1
            curr_doc.clear()
            continue

        if ln.startswith("const (") or ln.startswith("var ("):
            in_const_var_block = True
            out_lines.append(f"{ln.split()[0]} ( ... )")
            curr_doc.clear()
            continue
        if in_const_var_block:
            if ln.startswith(")"):
                in_const_var_block = False
            continue

        if ln and not ln[0].isspace():
            if fn_pattern.match(ln) or type_pattern.match(ln):
                _flush_doc(out_lines, curr_doc, 4)
                sig = ln.split("{")[0].rstrip()
                out_lines.append(f"{sig} ... (line {idx})")
                continue

            if ln.startswith("const ") or ln.startswith("var "):
                out_lines.append(f"{ln.rstrip()} (line {idx})")
                curr_doc.clear()
                continue

        if raw_stripped:
            curr_doc.clear()

    return _finish_skeleton(out_lines, lines)


def _extract_rust_skeleton(rel_name: str, lines: list[str]) -> str | None:
    out_lines = _skeleton_header(rel_name, lines)
    curr_doc: list[str] = []

    decl_pattern = re.compile(
        r"^(?:pub(?:\([^)]+\))?\s+)?(?:async\s+)?(?:unsafe\s+)?(fn|struct|enum|trait|type|impl|mod|const|static)\s+([A-Za-z0-9_]+)?"
    )

    for idx, ln in enumerate(lines, 1):
        raw_stripped = ln.strip()

        if ln.startswith("///") or ln.startswith("//!"):
            curr_doc.append(raw_stripped)
            continue
        if ln.startswith("#["):
            curr_doc.append(raw_stripped)
            continue

        if ln.startswith("use ") or (ln.startswith("pub use ") and ";" in ln):
            out_lines.append(raw_stripped)
            curr_doc.clear()
            continue

        if ln and not ln[0].isspace():
            m = decl_pattern.match(ln)
            if m:
                _flush_doc(out_lines, curr_doc, 4)
                sig = ln.split("{")[0].split(";")[0].rstrip()
                out_lines.append(f"{sig} ... (line {idx})")
                continue

        if raw_stripped:
            curr_doc.clear()

    return _finish_skeleton(out_lines, lines)


def _extract_jvm_csharp_skeleton(rel_name: str, lines: list[str], suffix: str) -> str | None:
    out_lines = _skeleton_header(rel_name, lines)
    curr_doc: list[str] = []
    in_block_doc = False

    class_pattern = re.compile(
        r"^(?:(?:public|protected|private|internal|abstract|final|sealed|static|open|data|value)\s+)*(class|interface|enum|record|object|trait|struct)\s+([A-Za-z0-9_]+)"
    )
    method_pattern = re.compile(
        r"^(?:(?:public|protected|private|internal|abstract|final|static|override|virtual|suspend|async|inline)\s+)*(?:fun\s+([A-Za-z0-9_]+)|(?:[A-Za-z0-9_<>,\[\]?]+)\s+([A-Za-z0-9_]+)\s*\([^)]*\))"
    )

    for idx, ln in enumerate(lines, 1):
        raw_stripped = ln.strip()

        if ln.startswith("/**") or (in_block_doc and ln.startswith(" *")):
            in_block_doc = True
            curr_doc.append(raw_stripped)
            continue
        if in_block_doc and (ln.startswith(" */") or raw_stripped.endswith("*/")):
            curr_doc.append(raw_stripped)
            in_block_doc = False
            continue
        if ln.startswith("///"):
            curr_doc.append(raw_stripped)
            continue

        if ln.startswith("package ") or ln.startswith("namespace ") or ln.startswith("import ") or ln.startswith("using "):
            out_lines.append(raw_stripped)
            curr_doc.clear()
            continue

        if ln.startswith("@") or (suffix == ".cs" and ln.startswith("[") and ln.endswith("]")):
            curr_doc.append(raw_stripped)
            continue

        if ln and (not ln[0].isspace() or ln.startswith("    ") or ln.startswith("\t")):
            indent = "    " if (ln.startswith("    ") or ln.startswith("\t")) else ""
            m_class = class_pattern.match(raw_stripped)
            if m_class:
                _flush_doc(out_lines, curr_doc, 4)
                sig = raw_stripped.split("{")[0].rstrip()
                out_lines.append(f"{indent}{sig} ... (line {idx})")
                continue

            m_method = method_pattern.match(raw_stripped)
            if m_method and ("(" in raw_stripped and ")" in raw_stripped):
                _flush_doc(out_lines, curr_doc, 2)
                sig = raw_stripped.split("{")[0].split(";")[0].rstrip()
                out_lines.append(f"{indent}{sig} ... (line {idx})")
                continue

        if raw_stripped and not in_block_doc:
            curr_doc.clear()

    return _finish_skeleton(out_lines, lines)


def _extract_c_cpp_skeleton(rel_name: str, lines: list[str]) -> str | None:
    out_lines = _skeleton_header(rel_name, lines)
    curr_doc: list[str] = []

    type_pattern = re.compile(r"^(?:typedef\s+)?(struct|class|enum|union)\s+([A-Za-z0-9_]+)?")
    func_pattern = re.compile(r"^(?:[A-Za-z0-9_*&:]+\s+)+([A-Za-z0-9_:]+)\s*\([^)]*\)\s*(?:const)?\s*(?:noexcept)?\s*[{;]?")

    for idx, ln in enumerate(lines, 1):
        raw_stripped = ln.strip()

        if ln.startswith("//") or ln.startswith("/*") or ln.startswith(" *"):
            curr_doc.append(raw_stripped)
            continue

        if ln.startswith("#include") or ln.startswith("#define"):
            out_lines.append(raw_stripped)
            curr_doc.clear()
            continue

        if ln and not ln[0].isspace():
            m_type = type_pattern.match(ln)
            if m_type:
                _flush_doc(out_lines, curr_doc, 4)
                sig = ln.split("{")[0].rstrip()
                out_lines.append(f"{sig} ... (line {idx})")
                continue

            m_func = func_pattern.match(ln)
            if m_func and ("(" in ln and ")" in ln):
                _flush_doc(out_lines, curr_doc, 3)
                sig = ln.split("{")[0].split(";")[0].rstrip()
                out_lines.append(f"{sig} ... (line {idx})")
                continue

        if raw_stripped:
            curr_doc.clear()

    return _finish_skeleton(out_lines, lines)


def _extract_ruby_skeleton(rel_name: str, lines: list[str]) -> str | None:
    out_lines = _skeleton_header(rel_name, lines, "#")
    curr_doc: list[str] = []

    for idx, ln in enumerate(lines, 1):
        raw_stripped = ln.strip()

        if ln.startswith("#"):
            curr_doc.append(raw_stripped)
            continue

        if ln.startswith("require ") or ln.startswith("require_relative "):
            out_lines.append(raw_stripped)
            curr_doc.clear()
            continue

        if ln and (not ln[0].isspace() or ln.startswith("  ") or ln.startswith("\t")):
            indent = "  " if (ln.startswith("  ") or ln.startswith("\t")) else ""
            if raw_stripped.startswith("class ") or raw_stripped.startswith("module "):
                _flush_doc(out_lines, curr_doc, 3)
                out_lines.append(f"{indent}{raw_stripped} ... (line {idx})")
                continue
            if raw_stripped.startswith("def "):
                _flush_doc(out_lines, curr_doc, 2)
                out_lines.append(f"{indent}{raw_stripped} ... (line {idx})")
                continue

        if raw_stripped:
            curr_doc.clear()

    return _finish_skeleton(out_lines, lines, "#")


def _extract_php_skeleton(rel_name: str, lines: list[str]) -> str | None:
    out_lines = _skeleton_header(rel_name, lines)
    curr_doc: list[str] = []

    decl_pattern = re.compile(r"^(?:(?:final|abstract|readonly)\s+)?(class|interface|trait|enum)\s+([A-Za-z0-9_]+)")
    func_pattern = re.compile(r"^(?:(?:public|protected|private|static|abstract|final)\s+)*function\s+([A-Za-z0-9_]+)\s*\([^)]*\)")

    for idx, ln in enumerate(lines, 1):
        raw_stripped = ln.strip()

        if ln.startswith("//") or ln.startswith("/*") or ln.startswith(" *") or ln.startswith("#"):
            curr_doc.append(raw_stripped)
            continue

        if ln.startswith("<?php") or ln.startswith("namespace ") or ln.startswith("use "):
            out_lines.append(raw_stripped)
            curr_doc.clear()
            continue

        if ln and (not ln[0].isspace() or ln.startswith("    ") or ln.startswith("\t")):
            indent = "    " if (ln.startswith("    ") or ln.startswith("\t")) else ""
            m_decl = decl_pattern.match(raw_stripped)
            if m_decl:
                _flush_doc(out_lines, curr_doc, 3)
                sig = raw_stripped.split("{")[0].rstrip()
                out_lines.append(f"{indent}{sig} ... (line {idx})")
                continue

            m_func = func_pattern.match(raw_stripped)
            if m_func:
                _flush_doc(out_lines, curr_doc, 2)
                sig = raw_stripped.split("{")[0].split(";")[0].rstrip()
                out_lines.append(f"{indent}{sig} ... (line {idx})")
                continue

        if raw_stripped:
            curr_doc.clear()

    return _finish_skeleton(out_lines, lines)


MAX_VALUE = 60
_SECRET_NAME = re.compile(r"token|secret|passw|key|credential", re.IGNORECASE)


def _short_value(node: ast.expr) -> str:
    text = ast.unparse(node)
    return text if len(text) <= MAX_VALUE and "\n" not in text else "..."


def _python_signature(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    """The `def` line with its types; long default values are shortened."""
    for defaults in (node.args.defaults, node.args.kw_defaults):
        for i, default in enumerate(defaults):
            if default is not None and _short_value(default) == "...":
                defaults[i] = ast.Constant(value=...)
    prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
    returns = f" -> {ast.unparse(node.returns)}" if node.returns else ""
    return f"{prefix} {node.name}({ast.unparse(node.args)}){returns}"


def _python_variable(node: ast.stmt) -> str:
    """`NAME: type = value` for a class field or module constant, or "" for any other statement."""
    if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
        name, kind, value = node.target.id, f": {ast.unparse(node.annotation)}", node.value
    elif isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
        name, kind, value = node.targets[0].id, "", node.value
    else:
        return ""
    if value is None:
        return f"{name}{kind}"
    # The outline is pasted into a chat, so a hard-coded secret must not travel with it
    hidden = _SECRET_NAME.search(name) and any(
        isinstance(part, ast.Constant) and isinstance(part.value, (str, bytes)) and part.value
        for part in ast.walk(value)
    )
    return f"{name}{kind} = {'...' if hidden else _short_value(value)}"


def _instance_attributes(init: ast.FunctionDef | ast.AsyncFunctionDef) -> list[str]:
    """Names `__init__` sets on self, in order."""
    found = [
        (part.lineno, part.col_offset, part.attr) for part in ast.walk(init)
        if isinstance(part, ast.Attribute) and isinstance(part.ctx, ast.Store)
        and isinstance(part.value, ast.Name) and part.value.id == "self"
    ]
    return list(dict.fromkeys(name for *_, name in sorted(found)))


def _extract_python_skeleton(rel_name: str, lines: list[str], content: str) -> str | None:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")  # the project's own SyntaxWarnings are not ours to report
            tree = ast.parse(content)
        skel_lines = _skeleton_header(rel_name, lines, "#")
        doc = ast.get_docstring(tree)
        if doc:
            first_doc = doc.strip().split("\n")[0]
            skel_lines.append(f'"""{first_doc}"""\n')
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                fdoc = ast.get_docstring(node)
                doc_hint = f'  # """{fdoc.strip().splitlines()[0][:50]}..."""' if fdoc else ""
                skel_lines.append(f"{_python_signature(node)}: ... (lines {node.lineno}-{node.end_lineno}){doc_hint}")
            elif isinstance(node, ast.ClassDef):
                bases = [getattr(b, "id", getattr(b, "attr", "...")) for b in node.bases]
                base_str = f"({', '.join(bases)})" if bases else ""
                skel_lines.append(f"class {node.name}{base_str}: ... (lines {node.lineno}-{node.end_lineno})")
                for sub in node.body:
                    if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        if sub.name == "__init__" and (attributes := _instance_attributes(sub)):
                            skel_lines.append(f"    # attributes: {', '.join(attributes)}")
                        skel_lines.append(f"    {_python_signature(sub)}: ... (lines {sub.lineno}-{sub.end_lineno})")
                    elif field := _python_variable(sub):
                        skel_lines.append(f"    {field}")
            elif (constant := _python_variable(node)) and re.match(r"_?[A-Z]", constant):
                skel_lines.append(f"{constant} (line {node.lineno})")
        if len(skel_lines) > 2:
            return "\n".join(skel_lines) + "\n"
    except Exception:
        pass
    return None


# `(() => {`, `(function () {`, `;(async () => {`: one function around the whole script
_JS_WRAPPER = re.compile(r"^[;!]?\(\s*(?:async\s*)?(?:function\b[^(]*)?\([^)]*\)\s*(?:=>)?\s*\{\s*$")


_JS_WRAPPED_DECL = re.compile(
    r"^(?:(?:async\s+)?function\b|class\s|(?:const|let|var)\s+[\w$]+\s*=\s*(?:async\s+)?(?:function\b|\([^)]*\)\s*=>|[\w$]+\s*=>)"
    r"|const\s+[A-Z][A-Z0-9_]+\b)"
)


def _wrapped_js_declarations(lines: list[str]) -> list[str]:
    """Declarations one level inside a wrapper function, which the column-0 scan cannot see."""
    out_lines: list[str] = []
    indent = ""
    inside = False
    for idx, ln in enumerate(lines, 1):
        if not inside:
            inside = bool(_JS_WRAPPER.match(ln))
            indent = ""
            continue
        if ln.startswith("}"):
            inside = False
            continue
        if not indent:
            indent = ln[: len(ln) - len(ln.lstrip())] if ln.strip() else ""
        if not indent or not ln.startswith(indent):
            continue
        statement = ln[len(indent):]
        if _JS_WRAPPED_DECL.match(statement):
            sig = statement.rstrip().rstrip("{;[(").rstrip()
            if "=>" in sig:
                sig = sig.split("=>")[0].rstrip() + " =>"
            elif sig.startswith("const ") and "function" not in sig:
                sig = sig.split("=")[0].rstrip()
            out_lines.append(f"  {sig} ... (line {idx})")
    return out_lines


def _extract_js_skeleton(rel_name: str, lines: list[str]) -> str | None:
    out_lines = _skeleton_header(rel_name, lines)

    # 1. Capture imports and top-level JSDocs
    in_jsdoc = False
    curr_doc: list[str] = []

    # Regex matching ONLY top-level declarations (no leading spaces/tabs)
    top_decl_pattern = re.compile(
        r"^(export\s+)?(default\s+)?(async\s+)?(function\*?|class|interface|type|const|let|var)\s+([A-Za-z0-9_$]+)(\s*:\s*[^=]+)?(\s*=\s*(?:React\.(?:memo|forwardRef)|use[A-Z0-9]\w*|\([^)]*\)\s*=>|\w+))?"
    )
    export_named_pattern = re.compile(r"^export\s+\{([^}]+)\}")

    for idx, ln in enumerate(lines, 1):
        raw_stripped = ln.strip()

        # Track block comments / JSDocs at top level
        if ln.startswith("/**") or (in_jsdoc and ln.startswith(" *")):
            in_jsdoc = True
            curr_doc.append(raw_stripped)
            continue
        if in_jsdoc and (ln.startswith(" */") or raw_stripped.endswith("*/")):
            curr_doc.append(raw_stripped)
            in_jsdoc = False
            continue

        # Capture imports
        if ln.startswith("import ") or ln.startswith("import{"):
            clean_imp = re.sub(r"\s+", " ", raw_stripped)
            out_lines.append(clean_imp)
            curr_doc.clear()
            continue

        # Only inspect statements starting at column 0 (indentation == 0)
        if ln and not ln[0].isspace():
            m = top_decl_pattern.match(ln)
            if m:
                # Append associated doc if present
                _flush_doc(out_lines, curr_doc, 6)

                # Clean signature
                sig = ln.split("{")[0].split(";")[0].rstrip()
                if "=>" in sig:
                    sig = sig.split("=>")[0].strip() + " => ..."
                elif "=" in sig and not ("(" in sig and ")" in sig):
                    sig = sig.split("=")[0].strip()
                else:
                    sig = sig.rstrip()
                out_lines.append(f"{sig} ... (line {idx})")
                continue

            m_exp = export_named_pattern.match(ln)
            if m_exp:
                exported_names = re.sub(r"[ \t\n]+", " ", m_exp.group(1)).strip()
                out_lines.append(f"export {{ {exported_names} }} (line {idx})")
                curr_doc.clear()
                continue

        # Reset doc if normal line encountered
        if not in_jsdoc and raw_stripped:
            curr_doc.clear()

    out_lines.extend(_wrapped_js_declarations(lines))
    return _finish_skeleton(out_lines, lines)


_SKELETON_EXTRACTORS = {
    **dict.fromkeys((".c", ".cpp", ".cc", ".cxx", ".h", ".hpp", ".hxx"), _extract_c_cpp_skeleton),
    **dict.fromkeys((".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"), _extract_js_skeleton),
    ".go": _extract_go_skeleton,
    ".rs": _extract_rust_skeleton,
    ".rb": _extract_ruby_skeleton,
    ".php": _extract_php_skeleton,
}


MAX_OUTLINE_LINE = 500


def _clip_long_lines(text: str) -> str:
    """Shortens data-like lines (embedded images, one-line JSON) that would swamp an outline."""
    if len(text) <= MAX_OUTLINE_LINE:
        return text
    return "\n".join(
        line if len(line) <= MAX_OUTLINE_LINE
        else f"{line[:MAX_OUTLINE_LINE]}... [{len(line) - MAX_OUTLINE_LINE} chars omitted]"
        for line in text.split("\n")
    )


# Files that explain the project are worth more to a model whole than outlined
INSTRUCTION_NAMES = {"claude.md", "agents.md", "gemini.md", ".cursorrules"}


ROOT_GUIDES = {"readme", "readme.md", "readme.rst", "readme.txt", ".github/copilot-instructions.md"}


MAX_GUIDE_CHARS = 20_000
WHOLE_CONFIGS = {"pyproject.toml"}  # whole too, but in their usual place


def is_guide_file(rel_posix: str) -> bool:
    """A root README, or an instruction file for AI agents at any depth."""
    lower = rel_posix.lower()
    return lower in ROOT_GUIDES or lower.rsplit("/", 1)[-1] in INSTRUCTION_NAMES


def _whole_guide(content: str, rel_name: str) -> str:
    """The file itself, cut at a line boundary only when it is unusually large."""
    if len(content) <= MAX_GUIDE_CHARS:
        return content
    head = content[:MAX_GUIDE_CHARS].rsplit("\n", 1)[0]
    shown, total = head.count("\n") + 1, len(content.splitlines())
    return f"{head}\n\n... [{total - shown} lines omitted. Request them with: FETCH {rel_name}:{shown + 1}-{total}]\n"


def _code_fence(body: str) -> str:
    """Backticks longer than any fence inside `body`, so a README's own blocks stay in its block."""
    inner = re.findall(r"^\s*(`{3,})", body, re.MULTILINE)
    return "`" * (max(map(len, inner), default=2) + 1)


MAX_PURPOSE = 100


def file_purpose(path: Path) -> str:
    """What a file says it is for: the first sentence of its docstring or opening comment."""
    suffix = path.suffix.lower()
    if suffix not in {".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"}:
        return ""
    try:
        content = path.read_text(encoding="utf-8", errors="replace")
        if suffix == ".py":
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                text = ast.get_docstring(ast.parse(content)) or ""
        else:
            comment = re.match(r"\s*(?:/\*\*?(.*?)\*/|((?://[^\n]*(?:\n|$))+))", content, re.DOTALL)
            text = "" if not comment else re.sub(r"(?m)^\s*(?://+|\*)", "", comment.group(1) or comment.group(2))
    except (OSError, SyntaxError, ValueError):
        return ""
    text = " ".join(text.strip().split("\n\n")[0].split())
    # "src/pkg/mod.py - Does a thing." repeats the path the index already shows
    text = re.sub(rf"^\S*{re.escape(path.name)}\s*[-–—:]\s*", "", text)
    sentence = re.split(r"(?<=[.!?])\s", text)[0]
    if len(sentence) <= MAX_PURPOSE:
        return sentence
    return sentence[:MAX_PURPOSE].rsplit(" ", 1)[0] + "..."


def project_imports(files: list[str], root: Path) -> dict[str, list[str]]:
    """For each Python file, the modules of this project it imports, without the top package name."""
    modules: dict[str, str] = {}  # dotted import name -> file
    for rel in files:
        if not rel.endswith(".py"):
            continue
        parts = list(PurePosixPath(rel).with_suffix("").parts)
        if parts[-1] == "__init__":
            parts.pop()
        if parts[:1] == ["src"]:
            parts = parts[1:]
        if parts:
            modules[".".join(parts)] = rel

    found: dict[str, list[str]] = {}
    for own_name, rel in modules.items():
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                tree = ast.parse((root / rel).read_text(encoding="utf-8", errors="replace"))
        except (OSError, SyntaxError, ValueError):
            continue
        package = own_name.split(".") if rel.endswith("__init__.py") else own_name.split(".")[:-1]
        targets: list[str] = []
        for node in ast.walk(tree):  # walk: many imports sit inside functions
            if isinstance(node, ast.Import):
                targets.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                base = package[: len(package) - node.level + 1] if node.level else []
                prefix = ".".join([*base, *(node.module.split(".") if node.module else [])])
                for alias in node.names:
                    submodule = f"{prefix}.{alias.name}".lstrip(".")
                    targets.append(submodule if submodule in modules else prefix)
        names = {
            name.split(".", 1)[-1]
            for name in targets
            if name != own_name and modules.get(name, "__init__.py").rsplit("/", 1)[-1] != "__init__.py"
        }
        if names:
            found[rel] = sorted(names)
    return found


def is_binary_file(path: Path) -> bool:
    """A NUL byte near the start means binary data, the same test git uses."""
    try:
        with path.open("rb") as handle:
            return b"\0" in handle.read(8192)
    except OSError:
        return False


def generate_skeleton(
    file_path: Path, max_lines: int = 40, root: Path | None = None, fetch_hint: bool = True
) -> str:
    """
    Outlines a file. With `root`, FETCH hints use the project-relative path.
    `fetch_hint=False` drops the per-file hint when the caller states it once.
    """
    rel_name = file_path.relative_to(root).as_posix() if root else file_path.name
    if is_guide_file(rel_name) or file_path.name.lower() in WHOLE_CONFIGS:
        try:
            return _whole_guide(file_path.read_text(encoding="utf-8", errors="replace"), rel_name)
        except OSError:
            return ""
    skeleton = _clip_long_lines(_build_skeleton(file_path, max_lines, rel_name))
    if not fetch_hint:
        for marker in ("#", "//"):
            hint = f"{marker} Use 'FETCH {rel_name}:<start>-<end>' to inspect full implementation\n"
            skeleton = skeleton.replace(hint, "", 1)
    return skeleton


def _build_skeleton(file_path: Path, max_lines: int, rel_name: str) -> str:
    """Generates a compact structural outline of a file to minimize prompt tokens."""
    try:
        content = file_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""

    lines = content.splitlines()
    if len(lines) <= max_lines:
        return content

    suffix = file_path.suffix.lower()
    if suffix == ".py":
        res = _extract_python_skeleton(rel_name, lines, content)
    elif suffix in {".java", ".kt", ".kts", ".cs"}:
        res = _extract_jvm_csharp_skeleton(rel_name, lines, suffix)
    else:
        extractor = _SKELETON_EXTRACTORS.get(suffix)
        res = extractor(rel_name, lines) if extractor else None
    if res:
        return res

    # Default fallback: keep header lines + truncation hint
    head = lines[:15]
    tail = lines[-3:] if len(lines) > 20 else []
    sep = [f"\n... [{len(lines) - len(head) - len(tail)} lines omitted. Request full content with: FETCH {rel_name}]\n"]
    return "\n".join(head + sep + tail) + "\n"
