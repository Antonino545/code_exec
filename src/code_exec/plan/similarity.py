"""
src/code_exec/plan/similarity.py - Normalisation and similarity scoring used to locate SEARCH blocks.
"""
from __future__ import annotations

import difflib
import io
import re
import tokenize


def _get_leading_indent(s: str) -> str:
    return s[: len(s) - len(s.lstrip(" \t"))]


def _normalize_jsx_line(line: str) -> str:
    """Normalize quotes, collapse repeated spaces, and format self-closing tags."""
    s = line.strip().replace('"', "'")
    s = re.sub(r"\s+", " ", s)
    s = re.sub(r"\s*/>", " />", s)
    return s


def _strip_symbols_and_emojis(line: str) -> str:
    """
    Strips all emojis, bullets (•), arrows (➜, →), non-breaking spaces (\xa0),
    and non-ASCII symbols that clipboard pipelines or LLM prompts omit or turn to spaces.
    Preserves alphanumeric characters and standard ASCII syntax.
    """
    s = re.sub(r"[^\x20-\x7E\t]", " ", line)
    s = _normalize_jsx_line(s)
    return " ".join(s.split())


def _match_line_spans(
    doc_lines: list[str], want: list[str], mode: str, capture_newline: bool = False
) -> list[tuple[int, int, int, int]]:
    """
    Find matching line spans across various normalization modes.
    Returns list of (start_char_offset, end_char_offset, start_line_idx, end_line_idx).
    """
    if not want:
        return []

    offsets = []
    pos = 0
    for line in doc_lines:
        offsets.append(pos)
        pos += len(line) + 1

    size = len(want)
    spans = []
    for i in range(len(doc_lines) - size + 1):
        matched = False
        if mode == "trailing":
            matched = all(doc_lines[i + j].rstrip("\r ") == want[j] for j in range(size))
        elif mode == "indent":
            matched = all(doc_lines[i + j].strip() == want[j] for j in range(size))
        elif mode == "whitespace":
            matched = all(re.sub(r"[ \t]+", " ", doc_lines[i + j].strip()) == want[j] for j in range(size))
        elif mode == "jsx":
            matched = all(_normalize_jsx_line(doc_lines[i + j]) == want[j] for j in range(size))
        elif mode == "symbols":
            matched = all(_strip_symbols_and_emojis(doc_lines[i + j]) == want[j] for j in range(size))

        if matched:
            last = i + size - 1
            if capture_newline and last + 1 < len(offsets):
                end_pos = offsets[last + 1]
            else:
                tail = doc_lines[last]
                if tail.endswith("\r"):
                    tail = tail[:-1]
                end_pos = offsets[last] + len(tail)
            spans.append((offsets[i], end_pos, i, last))
    return spans


def _normalize_code_line_for_fuzzy(line: str) -> str:
    """Normalize a code line for semantic comparison: strips comments, normalizes quotes/commas/semicolons."""
    s = re.sub(r"#.*$", "", line)
    s = re.sub(r"//.*$", "", s)
    s = s.replace('"', "'").replace("`", "'")
    s = re.sub(r",\s*([\]\}\)])", r"\1", s)
    s = re.sub(r",\s*$", "", s)
    s = re.sub(r";\s*$", "", s)
    s = re.sub(r"\\vert\{\}\s*\\vert\{\}", "||", s)
    s = re.sub(r"\\vert\{\}", "|", s)
    s = re.sub(r"&amp;\s*&amp;", "&&", s)
    s = re.sub(r"\\&\s*\\&", "&&", s)
    s = _strip_symbols_and_emojis(s)
    return s.strip()


def _semantic_similarity(needle_str: str, cand_str: str) -> float:
    """
    Computes a semantic-aware similarity score between 0.0 and 1.0.
    Heavily penalizes identifier and keyword differences, while being tolerant
    to formatting, quotes, comments, trailing commas, and whitespace.
    """
    needle_lines = [_normalize_code_line_for_fuzzy(ln) for ln in needle_str.split("\n")]
    cand_lines = [_normalize_code_line_for_fuzzy(ln) for ln in cand_str.split("\n")]
    needle_norm = "\n".join(ln for ln in needle_lines if ln)
    cand_norm = "\n".join(ln for ln in cand_lines if ln)

    if not needle_norm and not cand_norm:
        return 1.0
    if not needle_norm or not cand_norm:
        return 0.0

    if needle_norm == cand_norm:
        return 1.0

    # 1. Character-level SequenceMatcher ratio
    char_matcher = difflib.SequenceMatcher(None, needle_norm, cand_norm)
    char_ratio = char_matcher.ratio()

    # 2. Token-level SequenceMatcher ratio on identifiers, keywords, numbers
    needle_tokens = re.findall(r"\b[A-Za-z_][A-Za-z0-9_]*\b|\b\d+\b", needle_norm)
    cand_tokens = re.findall(r"\b[A-Za-z_][A-Za-z0-9_]*\b|\b\d+\b", cand_norm)

    if needle_tokens and cand_tokens:
        tok_matcher = difflib.SequenceMatcher(None, needle_tokens, cand_tokens)
        tok_ratio = tok_matcher.ratio()

        # If semantic words/identifiers have diverged, heavily penalize
        if tok_ratio < 0.65:
            return min(char_ratio, tok_ratio) * 0.75
        return 0.55 * tok_ratio + 0.45 * char_ratio
    else:
        return char_ratio


def _find_high_similarity_candidates(
    doc: str,
    needle: str,
    min_threshold: float = 0.72,
    capture_newline: bool = False,
) -> list[tuple[float, int, int, int, int, str]]:
    """
    Scans doc using elastic sliding windows and boundary-constrained matching.
    Returns sorted list of (similarity, start_offset, end_offset, s_line, e_line, preview).
    """
    doc_lines = doc.split("\n")
    needle_lines = [ln for ln in needle.split("\n")]

    while needle_lines and not needle_lines[0].strip():
        needle_lines.pop(0)
    while needle_lines and not needle_lines[-1].strip():
        needle_lines.pop()

    if not needle_lines:
        return []

    k = len(needle_lines)
    needle_raw_str = "\n".join(needle_lines)

    # Oversized blocks (> MAX_SEARCH_LINES or > MAX_SEARCH_CHARS) must NOT run full-text
    # sliding-window SequenceMatcher across every line of the file (takes minutes of CPU time).
    if k > MAX_SEARCH_LINES or len(needle_raw_str) > MAX_SEARCH_CHARS:
        return []

    offsets = []
    pos = 0
    for line in doc_lines:
        offsets.append(pos)
        pos += len(line) + 1

    candidate_windows: set[tuple[int, int]] = set()

    # 1. Elastic sliding window sizes (k - 4 to k + 5) without blind step skipping
    min_w = max(1, k - 4)
    max_w = min(len(doc_lines), k + 5)
    for w in range(min_w, max_w + 1):
        span_count = max(0, len(doc_lines) - w + 1)
        for i in range(span_count):
            candidate_windows.add((i, i + w - 1))

    bounded_windows: set[tuple[int, int]] = set()
    # 2. Boundary-constrained window detection (when head & tail match)
    if k >= 3:
        head_text = _normalize_code_line_for_fuzzy(needle_lines[0])
        tail_text = _normalize_code_line_for_fuzzy(needle_lines[-1])
        if head_text and tail_text:
            head_matches = [
                idx for idx, ln in enumerate(doc_lines)
                if _normalize_code_line_for_fuzzy(ln) == head_text
            ]
            tail_matches = [
                idx for idx, ln in enumerate(doc_lines)
                if _normalize_code_line_for_fuzzy(ln) == tail_text
            ]
            for h_idx in head_matches:
                for t_idx in tail_matches:
                    if t_idx >= h_idx and abs((t_idx - h_idx + 1) - k) <= 8:
                        candidate_windows.add((h_idx, t_idx))
                        bounded_windows.add((h_idx, t_idx))

    # Pre-normalize lines once to avoid millions of regex calls in tight comparison loops
    doc_norm_lines = [_normalize_code_line_for_fuzzy(ln) for ln in doc_lines]
    needle_norm_lines = [_normalize_code_line_for_fuzzy(ln) for ln in needle_lines]
    needle_norm_set = set(ln for ln in needle_norm_lines if ln)

    evaluated: list[tuple[float, int, int]] = []
    seen_spans: set[tuple[int, int]] = set()
    for s_line, e_line in candidate_windows:
        # Trim leading and trailing blank lines so candidate spans wrap code tightly
        while s_line < e_line and not doc_lines[s_line].strip():
            s_line += 1
        while e_line > s_line and not doc_lines[e_line].strip():
            e_line -= 1

        if (s_line, e_line) in seen_spans:
            continue
        seen_spans.add((s_line, e_line))

        # Fast set overlap filter for medium/large blocks:
        # Avoid checking windows sharing almost no lines with needle.
        if k >= 10 and needle_norm_set and (s_line, e_line) not in bounded_windows:
            cand_norm_slice = doc_norm_lines[s_line : e_line + 1]
            overlap = len(needle_norm_set.intersection(cand_norm_slice))
            if overlap / len(needle_norm_set) < 0.20:
                continue

        cand_str = "\n".join(doc_lines[s_line : e_line + 1])
        # Fast length pre-filter
        cand_len = len(cand_str)
        needle_len = len(needle_raw_str)
        if 2 * min(cand_len, needle_len) / max(1, cand_len + needle_len) < min_threshold - 0.20:
            continue

        sm = difflib.SequenceMatcher(None, needle_raw_str, cand_str)
        # Fast pre-filtering with quick_ratio
        if sm.quick_ratio() < min_threshold - 0.15:
            continue
        sim = _semantic_similarity(needle_raw_str, cand_str)
        if (s_line, e_line) in bounded_windows and sim < 1.0:
            sim = min(0.99, sim + 0.06)
        if sim >= min_threshold:
            evaluated.append((sim, s_line, e_line))

    if not evaluated:
        return []

    # Sort descending by similarity, earlier lines in document first
    evaluated.sort(key=lambda x: (-x[0], x[1]))

    # Deduplicate overlapping windows (keep highest similarity for each region)
    deduped: list[tuple[float, int, int]] = []
    occupied_lines: set[int] = set()
    for sim, s, e in evaluated:
        span_range = set(range(s, e + 1))
        overlap = span_range.intersection(occupied_lines)
        if len(overlap) > len(span_range) * 0.4:
            continue
        occupied_lines.update(span_range)
        deduped.append((sim, s, e))

    results: list[tuple[float, int, int, int, int, str]] = []
    for sim, s, e in deduped:
        start_offset = offsets[s]
        if capture_newline and e + 1 < len(offsets):
            end_offset = offsets[e + 1]
        else:
            tail = doc_lines[e]
            if tail.endswith("\r"):
                tail = tail[:-1]
            end_offset = offsets[e] + len(tail)
        preview = doc_lines[s].strip()
        if len(preview) > 60:
            preview = preview[:57] + "..."
        results.append((sim, start_offset, end_offset, s, e, preview))

    return results


def _find_high_similarity_match(
    doc: str, needle: str, threshold: float = 0.88, capture_newline: bool = False
) -> tuple[int, int, int, int, float] | None:
    """
    Locates a uniquely matching line block with >= threshold structural similarity,
    ignoring emojis, symbols, and minor attribute drifts.
    Strictly refuses to match if multiple close candidates exist.
    """
    candidates = _find_high_similarity_candidates(
        doc, needle, min_threshold=threshold, capture_newline=capture_newline
    )
    if not candidates:
        return None

    best_sim, start_offset, end_offset, best_start, best_end, _ = candidates[0]
    best_range = set(range(best_start, best_end + 1))
    for sim, _, _, s, e, _ in candidates[1:]:
        cand_range = set(range(s, e + 1))
        if not cand_range.intersection(best_range) and sim >= threshold - 0.05:
            return None
    return (start_offset, end_offset, best_start, best_end, best_sim)


def _tokenize_python_line(line_str: str) -> list[tuple[int, str]]:
    """Extract semantic tokens from a single Python line, normalizing quotes and trailing commas."""
    stripped = line_str.strip()
    if not stripped or stripped.startswith("#"):
        return []
    try:
        raw_tokens = list(tokenize.tokenize(io.BytesIO(stripped.encode("utf-8")).readline))
    except (tokenize.TokenError, IndentationError, SyntaxError):
        norm = re.sub(r"#.*$", "", stripped)
        norm = re.sub(r",\s*([\]\}\)])", r"\1", norm)
        norm = re.sub(r"^('''|\"\"\"|'|\")|('''|\"\"\"|'|\")$", "", norm)
        return [(tokenize.NAME, norm.strip())]

    tokens: list[tuple[int, str]] = []
    for t in raw_tokens:
        if t.type in (tokenize.ENCODING, tokenize.COMMENT, tokenize.NL, tokenize.NEWLINE, tokenize.ENDMARKER):
            continue
        val = t.string
        if t.type == tokenize.STRING:
            if (val.startswith(("'", '"')) and len(val) >= 2) or (val.startswith(("'''", '"""')) and len(val) >= 6):
                val = re.sub(r"^('''|\"\"\"|'|\")|('''|\"\"\"|'|\")$", "", val)
        tokens.append((t.type, val))

    cleaned: list[tuple[int, str]] = []
    for idx, (ttype, sval) in enumerate(tokens):
        if ttype == tokenize.OP and sval == ",":
            if idx + 1 < len(tokens) and tokens[idx + 1][1] in ("]", "}", ")"):
                continue
        cleaned.append((ttype, sval))
    return cleaned


def _match_python_tokens(doc: str, needle: str) -> list[tuple[int, int, int, int]]:

    want_raw = [ln for ln in needle.split("\n") if ln.strip()]
    if not want_raw:
        return []

    want_toks = [_tokenize_python_line(ln) for ln in want_raw]
    want_toks = [t for t in want_toks if t]
    if not want_toks:
        return []

    doc_lines = doc.split("\n")
    offsets = []
    pos = 0
    for line in doc_lines:
        offsets.append(pos)
        pos += len(line) + 1

    size = len(want_toks)
    spans = []
    for i in range(len(doc_lines) - size + 1):
        window_toks = [_tokenize_python_line(doc_lines[i + j]) for j in range(size)]
        if window_toks == want_toks:
            last = i + size - 1
            tail = doc_lines[last]
            if tail.endswith("\r"):
                tail = tail[:-1]
            end_pos = offsets[last] + len(tail)
            spans.append((offsets[i], end_pos, i, last))

    return spans


def _match_js_tokens(doc: str, needle: str) -> list[tuple[int, int, int, int]]:
    """
    Token-aware lexical normalization for JS/TS code:
    normalizes quotes, ignores optional trailing commas, and collapses operator spacing.
    """
    def js_norm_line(s: str) -> str:
        s = re.sub(r"//.*$", "", s)
        s = re.sub(r"/\*.*?\*/", "", s)
        s = s.replace('"', "'").replace("`", "'")
        s = re.sub(r",\s*([}\]])", r"\1", s)
        s = re.sub(r"\\vert\{\}\s*\\vert\{\}", "||", s)
        s = re.sub(r"\\vert\{\}", "|", s)
        s = re.sub(r"&amp;\s*&amp;", "&&", s)
        s = re.sub(r"\\&\s*\\&", "&&", s)
        s = re.sub(r"\s+", " ", s).strip()
        return s

    doc_lines = doc.split("\n")
    want_raw = [ln for ln in needle.split("\n") if ln.strip()]
    if not want_raw:
        return []

    want_norm = [js_norm_line(ln) for ln in want_raw if js_norm_line(ln)]
    if not want_norm:
        return []

    offsets = []
    pos = 0
    for line in doc_lines:
        offsets.append(pos)
        pos += len(line) + 1

    size = len(want_norm)
    spans = []
    for i in range(len(doc_lines) - size + 1):
        window_norm = [js_norm_line(doc_lines[i + j]) for j in range(size)]
        if window_norm == want_norm:
            last = i + size - 1
            tail = doc_lines[last]
            if tail.endswith("\r"):
                tail = tail[:-1]
            end_pos = offsets[last] + len(tail)
            spans.append((offsets[i], end_pos, i, last))

    return spans


def _find_closest_match(doc: str, needle: str) -> str:
    """Scan file with a sliding window to generate a diagnostic diff for the closest candidate."""
    doc_lines = doc.split("\n")
    needle_lines = [ln for ln in needle.split("\n")]

    while needle_lines and not needle_lines[0].strip():
        needle_lines.pop(0)
    while needle_lines and not needle_lines[-1].strip():
        needle_lines.pop()

    if not needle_lines:
        return ""

    k = len(needle_lines)
    needle_norm = "\n".join(_strip_symbols_and_emojis(ln) for ln in needle_lines)

    best_ratio = 0.0
    best_start = -1
    best_end = -1
    best_candidate_lines = []

    # For oversized blocks, avoid quadratic sliding window across the entire file
    if k > MAX_SEARCH_LINES:
        first_ln = next((ln.strip() for ln in needle_lines if ln.strip()), "")
        first_norm = _strip_symbols_and_emojis(first_ln)
        for i, ln in enumerate(doc_lines):
            if _strip_symbols_and_emojis(ln.strip()) == first_norm:
                best_start = i
                best_end = min(len(doc_lines) - 1, i + k - 1)
                best_candidate_lines = doc_lines[best_start : best_end + 1]
                best_ratio = 0.60
                break
        if best_start == -1:
            step = max(1, k // 4)
            for i in range(0, max(1, len(doc_lines) - k + 1), step):
                candidate = doc_lines[i : i + k]
                candidate_norm = "\n".join(_strip_symbols_and_emojis(ln) for ln in candidate)
                matcher = difflib.SequenceMatcher(None, needle_norm, candidate_norm)
                ratio = matcher.quick_ratio()
                if ratio > best_ratio:
                    best_ratio = ratio
                    best_start = i
                    best_end = min(len(doc_lines) - 1, i + k - 1)
                    best_candidate_lines = candidate
    else:
        window_sizes = {max(1, k - 1), k, k + 1, k + 2}
        for w in window_sizes:
            for i in range(len(doc_lines) - w + 1):
                candidate = doc_lines[i : i + w]
                candidate_norm = "\n".join(_strip_symbols_and_emojis(ln) for ln in candidate)
                matcher = difflib.SequenceMatcher(None, needle_norm, candidate_norm)
                ratio = matcher.quick_ratio()
                if ratio > 0.35:
                    ratio = matcher.ratio()
                    if ratio > best_ratio:
                        best_ratio = ratio
                        best_start = i
                        best_end = i + w - 1
                        best_candidate_lines = candidate

    if best_ratio >= 0.40 and best_start >= 0:
        start_line = best_start + 1
        end_line = best_end + 1
        pct = int(best_ratio * 100)
        diff = list(
            difflib.unified_diff(
                needle_lines,
                best_candidate_lines,
                fromfile="Expected (SEARCH)",
                tofile=f"File candidate (lines {start_line}-{end_line})",
                lineterm="",
            )
        )
        diff_text = "\n".join(diff[:16])
        if len(diff) > 16:
            diff_text += f"\n... ({len(diff) - 16} more diff lines)"
        return (
            f"\n\nClosest candidate found at lines {start_line}-{end_line} ({pct}% similarity):\n"
            f"------------------------------------------------------------\n"
            f"{diff_text}\n"
            f"------------------------------------------------------------\n"
            f"(Note for LLM: Lines starting with '+' show actual file content. Update your SEARCH block to match.)"
        )
    return ""


MAX_SEARCH_LINES = 60


MAX_SEARCH_CHARS = 4000
