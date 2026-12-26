"""
src/code_exec/plan/patch.py - Parses and applies unified diffs (PATCH).
"""
from __future__ import annotations

import difflib
import re
from dataclasses import dataclass
from code_exec.core.types import OpError
from code_exec.plan.similarity import _find_closest_match, _get_leading_indent, _strip_symbols_and_emojis


@dataclass
class Hunk:
    old_start: int
    old_len: int
    new_start: int
    new_len: int
    lines: list[tuple[str, str]]


def parse_unified_diff(patch_text: str, target: str = "") -> list[Hunk]:
    """Parses standard unified diff text into structured Hunk objects."""
    clean_text = patch_text.replace("\r\n", "\n")
    raw_lines = clean_text.split("\n")
    hunks: list[Hunk] = []
    i = 0
    while i < len(raw_lines):
        line = raw_lines[i]
        m = re.match(r"^@@\s*-(\d+)(?:,(\d+))?\s+\+(\d+)(?:,(\d+))?\s*@@", line)
        if m:
            old_start = int(m.group(1))
            old_len = int(m.group(2)) if m.group(2) is not None else 1
            new_start = int(m.group(3))
            new_len = int(m.group(4)) if m.group(4) is not None else 1
            hunk_lines: list[tuple[str, str]] = []
            i += 1
            while i < len(raw_lines):
                curr = raw_lines[i]
                if curr.startswith("@@"):
                    break
                if curr.startswith("+"):
                    hunk_lines.append(("+", curr[1:]))
                elif curr.startswith("-"):
                    hunk_lines.append(("-", curr[1:]))
                elif curr.startswith(" "):
                    hunk_lines.append((" ", curr[1:]))
                elif curr.startswith("\\"):
                    pass
                elif curr == "":
                    old_count = sum(1 for tag, _ in hunk_lines if tag in {" ", "-"})
                    if old_len > 0 and old_count >= old_len and (i == len(raw_lines) - 1 or raw_lines[i + 1].startswith("@@")):
                        pass
                    else:
                        hunk_lines.append((" ", ""))
                else:
                    hunk_lines.append((" ", curr))
                i += 1
            hunks.append(Hunk(old_start, old_len, new_start, new_len, hunk_lines))
        else:
            i += 1
    if not hunks:
        raise OpError(f"ERR|PATCH_FAILED|{target} - No valid diff hunks (@@ -start,len +start,len @@) found in PATCH content")
    return hunks


def apply_unified_patch(doc: str, patch_text: str, target: str, newline: str = "\n") -> tuple[str, int]:
    """Applies a multi-hunk unified diff with fuzzy line offset and whitespace tolerance."""
    clean_doc = doc.replace("\r\n", "\n")
    doc_lines = clean_doc.split("\n")
    hunks = parse_unified_diff(patch_text, target)
    current_offset = 0
    last_match_end = 0

    for hunk_idx, hunk in enumerate(hunks, 1):
        old_lines = [text for tag, text in hunk.lines if tag in {" ", "-"}]
        new_lines = [text for tag, text in hunk.lines if tag in {" ", "+"}]

        if not old_lines:
            target_idx = max(0, hunk.old_start + current_offset)
            target_idx = max(last_match_end, min(target_idx, len(doc_lines)))
            doc_lines[target_idx:target_idx] = new_lines
            current_offset += len(new_lines)
            last_match_end = target_idx + len(new_lines)
            continue

        k = len(old_lines)
        target_idx = (hunk.old_start - 1) + current_offset
        target_idx = max(last_match_end, min(target_idx, max(0, len(doc_lines) - k)))

        matched_span: tuple[int, int] | None = None
        match_mode = "exact"

        # Tier 1: Exact match
        if target_idx + k <= len(doc_lines) and doc_lines[target_idx : target_idx + k] == old_lines:
            matched_span = (target_idx, target_idx + k)
        else:
            candidates = [
                j for j in range(last_match_end, len(doc_lines) - k + 1)
                if doc_lines[j : j + k] == old_lines
            ]
            if candidates:
                best_j = min(candidates, key=lambda j: abs(j - target_idx))
                matched_span = (best_j, best_j + k)

        # Tier 2: Trailing whitespace tolerance
        if matched_span is None:
            want_trailing = [ln.rstrip("\r ") for ln in old_lines]
            if target_idx + k <= len(doc_lines) and [ln.rstrip("\r ") for ln in doc_lines[target_idx : target_idx + k]] == want_trailing:
                matched_span = (target_idx, target_idx + k)
                match_mode = "trailing"
            else:
                candidates = [
                    j for j in range(last_match_end, len(doc_lines) - k + 1)
                    if [ln.rstrip("\r ") for ln in doc_lines[j : j + k]] == want_trailing
                ]
                if candidates:
                    best_j = min(candidates, key=lambda j: abs(j - target_idx))
                    matched_span = (best_j, best_j + k)
                    match_mode = "trailing"

        # Tier 3: Indentation tolerance
        if matched_span is None:
            want_indent = [ln.strip() for ln in old_lines]
            if target_idx + k <= len(doc_lines) and [ln.strip() for ln in doc_lines[target_idx : target_idx + k]] == want_indent:
                matched_span = (target_idx, target_idx + k)
                match_mode = "indent"
            else:
                candidates = [
                    j for j in range(last_match_end, len(doc_lines) - k + 1)
                    if [ln.strip() for ln in doc_lines[j : j + k]] == want_indent
                ]
                if candidates:
                    best_j = min(candidates, key=lambda j: abs(j - target_idx))
                    matched_span = (best_j, best_j + k)
                    match_mode = "indent"

        # Tier 4: Whitespace collapsed
        if matched_span is None:
            want_ws = [re.sub(r"[ \t]+", " ", ln.strip()) for ln in old_lines]
            if target_idx + k <= len(doc_lines) and [re.sub(r"[ \t]+", " ", ln.strip()) for ln in doc_lines[target_idx : target_idx + k]] == want_ws:
                matched_span = (target_idx, target_idx + k)
                match_mode = "whitespace"
            else:
                candidates = [
                    j for j in range(last_match_end, len(doc_lines) - k + 1)
                    if [re.sub(r"[ \t]+", " ", ln.strip()) for ln in doc_lines[j : j + k]] == want_ws
                ]
                if candidates:
                    best_j = min(candidates, key=lambda j: abs(j - target_idx))
                    matched_span = (best_j, best_j + k)
                    match_mode = "whitespace"

        # Tier 5: High similarity fuzzy match (>= 0.85)
        if matched_span is None:
            needle_str = "\n".join(_strip_symbols_and_emojis(ln) for ln in old_lines)
            best_r = 0.0
            best_cand = None
            window_sizes = {max(1, k - 1), k, k + 1}
            for w in window_sizes:
                for j in range(last_match_end, len(doc_lines) - w + 1):
                    cand_str = "\n".join(_strip_symbols_and_emojis(ln) for ln in doc_lines[j : j + w])
                    sm = difflib.SequenceMatcher(None, needle_str, cand_str)
                    if sm.quick_ratio() >= 0.80:
                        r = sm.ratio()
                        if r >= 0.85:
                            score = (r, -abs(j - target_idx))
                            if best_cand is None or score > (best_r, -abs(best_cand[0] - target_idx)):
                                best_r = r
                                best_cand = (j, j + w)
            if best_cand is not None:
                matched_span = best_cand
                match_mode = "fuzzy"

        if matched_span is None:
            needle_text = "\n".join(old_lines)
            diagnostic = _find_closest_match(clean_doc, needle_text)
            raise OpError(
                f"ERR|PATCH_FAILED|{target} - Hunk #{hunk_idx} at line {hunk.old_start} could not be matched.{diagnostic}"
            )

        start_idx, end_idx = matched_span
        replacement = list(new_lines)
        if match_mode == "indent" and old_lines and replacement:
            doc_indent = _get_leading_indent(doc_lines[start_idx])
            old_indent = _get_leading_indent(old_lines[0])
            if doc_indent != old_indent:
                adj = []
                for ln in replacement:
                    if not ln.strip():
                        adj.append(ln)
                    elif old_indent and ln.startswith(old_indent):
                        adj.append(doc_indent + ln[len(old_indent):])
                    else:
                        adj.append(doc_indent + ln.lstrip(" \t"))
                replacement = adj

        doc_lines[start_idx : end_idx] = replacement
        lines_removed = end_idx - start_idx
        current_offset += len(replacement) - lines_removed
        last_match_end = start_idx + len(replacement)

    new_doc = "\n".join(doc_lines)
    if doc.endswith("\n") and not new_doc.endswith("\n"):
        new_doc += "\n"
    from code_exec.io.fs import with_newlines
    return with_newlines(new_doc, newline), len(hunks)
