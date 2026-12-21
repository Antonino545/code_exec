from __future__ import annotations

import difflib
import io
import re
import tokenize
from dataclasses import dataclass
from pathlib import Path

from typing import Callable

from code_exec_types import FuzzyCandidate, MatchResult, OpError
from code_exec_ui import ui

# Moved to smaller modules; re-exported so existing imports keep working.
from code_exec_similarity import (  # noqa: F401
    MAX_SEARCH_CHARS,
    MAX_SEARCH_LINES,
    _find_closest_match,
    _find_high_similarity_candidates,
    _find_high_similarity_match,
    _get_leading_indent,
    _match_js_tokens,
    _match_line_spans,
    _match_python_tokens,
    _normalize_code_line_for_fuzzy,
    _normalize_jsx_line,
    _semantic_similarity,
    _strip_symbols_and_emojis,
    _tokenize_python_line,
)
from code_exec_patch import (  # noqa: F401
    Hunk,
    apply_unified_patch,
    parse_unified_diff,
)

# Set to True via --verbose to trace which matching tier was used for each SEARCH block.
VERBOSE: bool = False

# Dual-Threshold Activation Zones
CONFIDENT_THRESHOLD: float = 0.90
RESOLVER_THRESHOLD: float = 0.72

# Fuzzy policy: "prompt" (interactive TTY default), "strict" (fail if < 0.90), "auto" (accept >= 0.72)
FUZZY_POLICY: str = "prompt"

# Optional interactive resolver callback hooked by the UI/CLI
# Signature: (target, needle, candidates) -> MatchResult | None
FUZZY_RESOLVER: Callable[[str, str, list[FuzzyCandidate]], MatchResult | None] | None = None


def _verbose_note(msg: str) -> None:
    if VERBOSE:
        ui.warn(f"[matcher] {msg}")



# Blocks larger than this trigger boundary-anchor matching FIRST (head-N + tail-N lines),
# bypassing the slow full-text tiers for an immediate O(n) scan.
BOUNDARY_ANCHOR_THRESHOLD = 30


def _format_spans_error(err_prefix: str, target: str, spans: list[tuple[int, int, int, int]]) -> OpError:
    matches_text = []
    for i, (_, _, s, e) in enumerate(spans[:10], 1):
        if s != e:
            matches_text.append(f"Match {i}: lines {s + 1}-{e + 1}")
        else:
            matches_text.append(f"Match {i}: line {s + 1}")
    if len(spans) > 10:
        matches_text.append(f"... (+{len(spans) - 10} more)")
    match_str = "\n".join(matches_text)
    msg = (
        f"ERR|{err_prefix}_AMBIGUOUS\n\n"
        "CODE_EXEC_ERROR\n"
        "status: error\n"
        "type: DUPLICATE_MATCH\n"
        f"operation: {err_prefix}\n"
        f"file: {target}\n\n"
        "Expected: 1 match\n"
        f"Found: {len(spans)} matches\n\n"
        f"{match_str}\n\n"
        "The requested code is not unique.\n"
        "Choose which match should be edited, or specify that one duplicate should be removed."
    )
    return OpError(msg)


def find_unique(doc: str, needle: str, what: str, target: str) -> MatchResult:
    with ui.searching(target):
        return _find_unique_impl(doc, needle, what, target)


def find_all(doc: str, needle: str, target: str) -> list[tuple[int, int]]:
    """
    Find ALL non-overlapping occurrences of needle in doc using the same
    tolerance tiers as find_unique (trailing whitespace, indentation, whitespace
    collapse, JSX normalization).  Returns spans as (start, end) byte offsets
    sorted in REVERSE order (right-to-left) so callers can splice without offset drift.

    Raises OpError if no match is found at any tier.
    """
    if not needle:
        raise OpError("SEARCH block is empty")

    want_raw = needle.split("\n")
    while want_raw and not want_raw[0].strip():
        want_raw.pop(0)
    while want_raw and not want_raw[-1].strip():
        want_raw.pop()
    if not want_raw:
        raise OpError("SEARCH block is empty")

    capture_nl = needle.endswith("\n")
    doc_lines = doc.split("\n")

    def _spans_to_offsets(spans):
        return [(s, e) for s, e, _, _ in spans]

    # Tier 1: exact
    if doc.count(needle) > 0:
        offsets = []
        start_idx = 0
        while True:
            pos = doc.find(needle, start_idx)
            if pos == -1:
                break
            offsets.append((pos, pos + len(needle)))
            start_idx = pos + len(needle)
        return list(reversed(offsets))

    # Tier 2: trailing whitespace
    want2 = [ln.rstrip("\r ") for ln in want_raw]
    spans = _match_line_spans(doc_lines, want2, mode="trailing", capture_newline=capture_nl)
    if spans:
        return list(reversed(_spans_to_offsets(spans)))

    # Tier 3: indentation
    want3 = [ln.strip() for ln in want_raw]
    spans = _match_line_spans(doc_lines, want3, mode="indent", capture_newline=capture_nl)
    if spans:
        return list(reversed(_spans_to_offsets(spans)))

    # Tier 4: whitespace collapse
    want4 = [re.sub(r"[ \t]+", " ", ln.strip()) for ln in want_raw]
    spans = _match_line_spans(doc_lines, want4, mode="whitespace", capture_newline=capture_nl)
    if spans:
        return list(reversed(_spans_to_offsets(spans)))

    # Tier 5: JSX normalization
    want5 = [_normalize_jsx_line(ln) for ln in want_raw]
    spans = _match_line_spans(doc_lines, want5, mode="jsx", capture_newline=capture_nl)
    if spans:
        return list(reversed(_spans_to_offsets(spans)))

    first = next((ln.strip() for ln in needle.split("\n") if ln.strip()), "")
    preview = first if len(first) <= 60 else first[:57] + "..."
    raise OpError(f"ERR|SEARCH_NOT_FOUND|{target} (REPLACE_ALL, first line: {preview!r})")


def _comparable(line: str, mode: str) -> str:
    """One stripped line, normalised the way the given match mode compares it."""
    if mode == "jsx":
        return _normalize_jsx_line(line)
    if mode == "whitespace":
        return re.sub(r"[ \t]+", " ", line)
    return line


def _same_content(wanted: list[str], actual: list[str]) -> bool:
    """
    True if two blocks differ only in spacing, blank lines or symbols the SEARCH side lost.
    Similarity alone must never write: one differing line would be silently overwritten.
    """
    def code(lines: list[str]) -> list[str]:
        return [ln for ln in lines if ln.strip() and not ln.strip().startswith(("#", "//"))]

    def plain(line: str) -> str:
        # Quote style, a trailing `;` and a comma before a closer do not change the code.
        line = _strip_symbols_and_emojis(line).replace('"', "'")
        return re.sub(r",\s*(?=[\]\)}])", "", line).rstrip("; ")

    def same(want: str, have: str) -> bool:
        invented = {c for c in want if ord(c) > 127} - set(have) - {"\u00a0"}
        return not invented and plain(want) == plain(have)

    wanted, actual = code(wanted), code(actual)
    return len(wanted) == len(actual) and all(map(same, wanted, actual))


def _long_block_hint(doc_lines: list[str], want_raw: list[str], target: str) -> str:
    """When a long block starts where expected, names the first line that differs."""
    if len(want_raw) <= BOUNDARY_ANCHOR_THRESHOLD:
        return ""
    wanted = [ln.strip() for ln in want_raw if ln.strip()]
    for mode in ("indent", "jsx"):
        head = [_comparable(ln.strip(), mode) for ln in want_raw[:4]]
        spans = _match_line_spans(doc_lines, head, mode=mode)
        if len(spans) == 1:
            break
    else:
        return ""
    first = spans[0][2]
    actual = [(number, ln.strip()) for number, ln in enumerate(doc_lines[first:], first + 1) if ln.strip()]
    for (number, have), want in zip(actual, wanted):
        if _comparable(have, mode) != _comparable(want, mode):
            last = min(len(doc_lines), first + len(want_raw) + 10)
            return (f"\nThe block starts at line {first + 1} but line {number} differs: the file has "
                    f"{have[:80]!r}, SEARCH has {want[:80]!r}. FETCH {target}:{first + 1}-{last} "
                    "and replace it with smaller edits.")
    return ""


def _match_boundary_anchors(
    doc_lines: list[str],
    want_raw: list[str],
    target: str,
    what: str,
    tier_label: str = "Tier 0",
) -> MatchResult | None:
    """
    Intelligent boundary-anchor matching for large or oversized SEARCH blocks.
    Tries multiple anchor sizes and normalizations (indent, JSX, whitespace, trailing)
    and resolves ambiguities based on expected block size.
    """
    if len(want_raw) < 4:
        return None

    target_lower = target.lower()
    is_web = target_lower.endswith(
        (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".html", ".htm", ".vue", ".svelte", ".astro")
    )
    # Prefer indent first, then JSX normalization if web file, then whitespace/trailing
    modes = ["indent", "jsx", "whitespace", "trailing"] if is_web else ["indent", "whitespace", "trailing"]

    max_anchor = min(8, max(4, len(want_raw) // 2))
    anchor_sizes = list(range(4, max_anchor + 1))
    for fallback_size in [3, 2]:
        if fallback_size not in anchor_sizes and len(want_raw) >= fallback_size * 2:
            anchor_sizes.append(fallback_size)

    wanted = [ln.strip() for ln in want_raw if ln.strip()]

    def middle_matches(first: int, last: int, mode: str) -> bool:
        # The anchors only locate the block. Every line in between must match too,
        # otherwise the replacement would silently discard what differs.
        actual = [ln.strip() for ln in doc_lines[first:last + 1] if ln.strip()]
        return [_comparable(ln, mode) for ln in actual] == [_comparable(ln, mode) for ln in wanted]

    for mode in modes:
        for anchor_size in anchor_sizes:
            head_lines = [ln.strip() for ln in want_raw[:anchor_size] if ln.strip()]
            tail_lines = [ln.strip() for ln in want_raw[-anchor_size:] if ln.strip()]
            if not head_lines or not tail_lines:
                continue

            head_spans = _match_line_spans(doc_lines, head_lines, mode=mode)
            tail_spans = _match_line_spans(doc_lines, tail_lines, mode=mode)

            if not head_spans or not tail_spans:
                continue

            # Case 1: Unique head and unique tail
            if len(head_spans) == 1 and len(tail_spans) == 1:
                h_start, _, h_sline, _ = head_spans[0]
                _, t_end, _, t_eline = tail_spans[0]
                if h_start < t_end and middle_matches(h_sline, t_eline, mode):
                    ui.warn(
                        f"Large {what} block matched via boundary anchors "
                        f"({anchor_size}+{anchor_size} lines) at lines {h_sline + 1}-{t_eline + 1} in {target}"
                    )
                    _verbose_note(
                        f"{tier_label} (boundary anchors {anchor_size}+{anchor_size}, mode={mode}): "
                        f"matched {target} lines {h_sline + 1}-{t_eline + 1}"
                    )
                    return MatchResult(
                        h_start,
                        t_end,
                        f" (large block matched via {anchor_size}+{anchor_size} boundary anchors)",
                        True,
                        (h_sline, t_eline),
                    )

            # Case 2: Unique head, multiple tails (e.g. repeated closing tags/brackets)
            if len(head_spans) == 1 and len(tail_spans) > 1:
                h_start, _, h_sline, _ = head_spans[0]
                valid_tails = [ts for ts in tail_spans if ts[0] > h_start and middle_matches(h_sline, ts[3], mode)]
                if valid_tails:
                    best_tail = min(valid_tails, key=lambda ts: abs((ts[3] - h_sline + 1) - len(want_raw)))
                    diff = abs((best_tail[3] - h_sline + 1) - len(want_raw))
                    if diff <= max(15, int(len(want_raw) * 0.40)):
                        _, t_end, _, t_eline = best_tail
                        ui.warn(
                            f"Large {what} block matched via boundary anchors "
                            f"({anchor_size}+{anchor_size} lines) at lines {h_sline + 1}-{t_eline + 1} in {target}"
                        )
                        _verbose_note(
                            f"{tier_label} (boundary anchors {anchor_size}+{anchor_size}, mode={mode}, disambiguated tail): "
                            f"matched {target} lines {h_sline + 1}-{t_eline + 1}"
                        )
                        return MatchResult(
                            h_start,
                            t_end,
                            f" (large block matched via {anchor_size}+{anchor_size} boundary anchors)",
                            True,
                            (h_sline, t_eline),
                        )

            # Case 3: Multiple heads, unique tail
            if len(head_spans) > 1 and len(tail_spans) == 1:
                _, t_end, _, t_eline = tail_spans[0]
                valid_heads = [hs for hs in head_spans if hs[1] < t_end and middle_matches(hs[2], t_eline, mode)]
                if valid_heads:
                    best_head = min(valid_heads, key=lambda hs: abs((t_eline - hs[2] + 1) - len(want_raw)))
                    diff = abs((t_eline - best_head[2] + 1) - len(want_raw))
                    if diff <= max(15, int(len(want_raw) * 0.40)):
                        h_start, _, h_sline, _ = best_head
                        ui.warn(
                            f"Large {what} block matched via boundary anchors "
                            f"({anchor_size}+{anchor_size} lines) at lines {h_sline + 1}-{t_eline + 1} in {target}"
                        )
                        _verbose_note(
                            f"{tier_label} (boundary anchors {anchor_size}+{anchor_size}, mode={mode}, disambiguated head): "
                            f"matched {target} lines {h_sline + 1}-{t_eline + 1}"
                        )
                        return MatchResult(
                            h_start,
                            t_end,
                            f" (large block matched via {anchor_size}+{anchor_size} boundary anchors)",
                            True,
                            (h_sline, t_eline),
                        )

    return None


def _find_unique_impl(doc: str, needle: str, what: str, target: str) -> MatchResult:
    """
    Multi-tier intelligent search with strict uniqueness.

    For LARGE blocks (> BOUNDARY_ANCHOR_THRESHOLD lines) the strategy is:
      0. Boundary anchors first  — try head-4 + tail-4, then expand to 5+5 … 8+8
         until a unique pair is found.  This is fast and correct for big blocks.
      If boundary anchors fail (head or tail not unique), fall through to normal tiers.

    For all blocks (including after failed boundary anchors):
      1. Exact byte-for-byte substring.
      2. Trailing whitespace / CRLF tolerant line match.
      3. Indentation-insensitive line match.
      4. Harmless whitespace collapse (tabs→spaces).
      5. JSX-aware line match.
      6. Language token-aware matching (Python / JS / TS).
      7. High-similarity fuzzy match (>= 90%).
      Blocks over BOUNDARY_ANCHOR_THRESHOLD lines skip step 7: every line has to match.
    """
    if needle == "":
        raise OpError(f"{what} block is empty")

    err_prefix = "SEARCH" if what == "SEARCH" else what

    # Guard against oversized search blocks with a warning instead of a hard block
    needle_lines_count = len(needle.split("\n"))
    needle_char_count = len(needle)
    is_oversized = needle_lines_count > MAX_SEARCH_LINES or needle_char_count > MAX_SEARCH_CHARS
    if is_oversized:
        ui.warn(
            f"Oversized {what} block in {target} ({needle_lines_count} lines, {needle_char_count} chars; "
            f"preferred limit is {MAX_SEARCH_LINES} lines). "
            f"Locating it by its first and last lines, then checking every line..."
        )

    doc_lines = doc.split("\n")

    want_raw = needle.split("\n")
    while want_raw and not want_raw[0].strip():
        want_raw.pop(0)
    while want_raw and not want_raw[-1].strip():
        want_raw.pop()

    if not want_raw:
        raise OpError(f"{what} block is empty")

    capture_nl = needle.endswith("\n")

    # ---- Tier 1: Exact match (always first — fast O(n), preserves byte-exact result) ----
    count = doc.count(needle)
    if count == 1:
        start = doc.index(needle)
        _verbose_note(f"Tier 1 (exact): matched {target}")
        return MatchResult(start, start + len(needle), "", False, None)
    if count > 1:
        spans = []
        start_idx = 0
        while True:
            pos = doc.find(needle, start_idx)
            if pos == -1:
                break
            s_line = doc[:pos].count("\n")
            e_line = doc[: pos + len(needle)].count("\n")
            spans.append((pos, pos + len(needle), s_line, e_line))
            start_idx = pos + 1
        raise _format_spans_error(err_prefix, target, spans)

    # ---- Tier 0: Boundary anchors — for large blocks that didn't exact-match ----
    # For large blocks the LLM wrote a huge SEARCH but only the first/last few lines
    # need to anchor the region. Try 4+4 first, then expand until unique.
    # This fires BEFORE the slow full-text tiers (trailing ws, indent, fuzzy...).
    if len(want_raw) > BOUNDARY_ANCHOR_THRESHOLD or is_oversized:
        _verbose_note(f"Tier 0 (boundary anchors, large block {len(want_raw)} lines): trying {target}")
        anchor_match = _match_boundary_anchors(doc_lines, want_raw, target, what, tier_label="Tier 0")
        if anchor_match is not None:
            return anchor_match
        _verbose_note(f"Tier 0 (boundary anchors): failed for {target}, falling through to normal tiers")

    # ---- Tier 2: Trailing whitespace tolerant ----
    want_trailing = [ln.rstrip("\r ") for ln in want_raw]
    spans = _match_line_spans(doc_lines, want_trailing, mode="trailing", capture_newline=capture_nl)
    if len(spans) == 1:
        start, end, i, last = spans[0]
        _verbose_note(f"Tier 2 (trailing whitespace): matched {target} at lines {i + 1}-{last + 1}")
        return MatchResult(start, end, " (matched ignoring trailing whitespace)", True, (i, last))
    if len(spans) > 1:
        raise _format_spans_error(err_prefix, target, spans)
    _verbose_note(f"Tier 2 (trailing whitespace): no match in {target}")

    # ---- Tier 3: Indentation tolerant ----
    want_indent = [ln.strip() for ln in want_raw]
    spans = _match_line_spans(doc_lines, want_indent, mode="indent", capture_newline=capture_nl)
    if len(spans) == 1:
        start, end, i, last = spans[0]
        _verbose_note(f"Tier 3 (indentation): matched {target} at lines {i + 1}-{last + 1}")
        return MatchResult(start, end, " (matched with indentation tolerance)", True, (i, last))
    if len(spans) > 1:
        raise _format_spans_error(err_prefix, target, spans)
    _verbose_note(f"Tier 3 (indentation): no match in {target}")

    # ---- Tier 4: Harmless whitespace normalization (spaces collapsed) ----
    want_ws = [re.sub(r"[ \t]+", " ", ln.strip()) for ln in want_raw]
    spans = _match_line_spans(doc_lines, want_ws, mode="whitespace", capture_newline=capture_nl)
    if len(spans) == 1:
        start, end, i, last = spans[0]
        _verbose_note(f"Tier 4 (whitespace collapse): matched {target} at lines {i + 1}-{last + 1}")
        return MatchResult(start, end, " (matched with whitespace normalization)", True, (i, last))
    if len(spans) > 1:
        raise _format_spans_error(err_prefix, target, spans)
    _verbose_note(f"Tier 4 (whitespace collapse): no match in {target}")

    # ---- Tier 5: JSX-aware line match ----
    want_jsx = [_normalize_jsx_line(ln) for ln in want_raw]
    spans = _match_line_spans(doc_lines, want_jsx, mode="jsx", capture_newline=capture_nl)
    if len(spans) == 1:
        start, end, i, last = spans[0]
        _verbose_note(f"Tier 5 (JSX normalization): matched {target} at lines {i + 1}-{last + 1}")
        return MatchResult(start, end, " (matched with JSX normalization)", True, (i, last))
    if len(spans) > 1:
        raise _format_spans_error(err_prefix, target, spans)
    _verbose_note(f"Tier 5 (JSX): no match in {target}")

    # ---- Tier 6: Language token-aware matching (Python / JS / TS) ----
    target_lower = target.lower()
    # Token matching ignores comments, so it is only safe for short blocks.
    short_block = not is_oversized and len(want_raw) <= BOUNDARY_ANCHOR_THRESHOLD
    if short_block and target_lower.endswith(".py"):
        py_spans = _match_python_tokens(doc, needle)
        if len(py_spans) == 1:
            start, end, i, last = py_spans[0]
            _verbose_note(f"Tier 6a (Python tokens): matched {target} at lines {i + 1}-{last + 1}")
            return MatchResult(start, end, " (matched with Python token normalization)", True, (i, last))
        if len(py_spans) > 1:
            raise _format_spans_error(err_prefix, target, py_spans)
        _verbose_note(f"Tier 6a (Python tokens): no match in {target}")

    if short_block and target_lower.endswith((".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs")):
        js_spans = _match_js_tokens(doc, needle)
        if len(js_spans) == 1:
            start, end, i, last = js_spans[0]
            _verbose_note(f"Tier 6b (JS/TS tokens): matched {target} at lines {i + 1}-{last + 1}")
            return MatchResult(start, end, " (matched with JS/TS token normalization)", True, (i, last))
        if len(js_spans) > 1:
            raise _format_spans_error(err_prefix, target, js_spans)
        _verbose_note(f"Tier 6b (JS/TS tokens): no match in {target}")

    # ---- Long blocks stop here: similarity scoring would hide differing lines ----
    if is_oversized or len(want_raw) > BOUNDARY_ANCHOR_THRESHOLD:
        want_symbols = [_strip_symbols_and_emojis(ln) for ln in want_raw]
        spans = _match_line_spans(doc_lines, want_symbols, mode="symbols", capture_newline=capture_nl)
        if len(spans) == 1:
            start, end, i, last = spans[0]
            return MatchResult(start, end, " (matched ignoring non-standard symbols)", True, (i, last))
        if len(spans) > 1:
            raise _format_spans_error(err_prefix, target, spans)
        anchor_match = _match_boundary_anchors(doc_lines, want_raw, target, what, tier_label="Tier 8")
        if anchor_match is not None:
            return anchor_match
        _verbose_note(f"Long block in {target} failed boundary anchors and normalized tiers; skipping fuzzy scan.")
        # Scoring every window against a 31-60 line block takes tens of seconds on a
        # big file, so those rely on the hint below, which names the differing line.
        diagnostic = _find_closest_match(doc, needle) if is_oversized else ""
        first = next((ln.strip() for ln in needle.split("\n") if ln.strip()), "")
        preview = first if len(first) <= 60 else first[:57] + "..."
        hint = _long_block_hint(doc_lines, want_raw, target)
        raise OpError(f"ERR|{err_prefix}_NOT_FOUND|{target} (first line: {preview!r}){hint}{diagnostic}")

    # ---- Tier 7: Dual-Threshold Fuzzy Matching ----
    candidates_raw = _find_high_similarity_candidates(
        doc, needle, min_threshold=RESOLVER_THRESHOLD, capture_newline=capture_nl
    )
    candidates = [
        FuzzyCandidate(
            similarity=sim,
            start=s_off,
            end=e_off,
            start_line=s_line,
            end_line=e_line,
            preview=prev,
        )
        for sim, s_off, e_off, s_line, e_line, prev in candidates_raw
    ]

    if candidates:
        best = candidates[0]
        pct = int(best.similarity * 100)

        # Disambiguation check: multiple competing candidates
        competing = [
            c for c in candidates[1:]
            if c.similarity >= RESOLVER_THRESHOLD and (best.similarity - c.similarity) < 0.10
        ]
        if competing:
            _verbose_note(f"Tier 7 (fuzzy ambiguity): {len(candidates)} candidates found in {target}")
            if FUZZY_RESOLVER is not None:
                ui.stop_searching()
                resolved = FUZZY_RESOLVER(target, needle, candidates)
                if resolved is not None:
                    return resolved
            cand_locs = ", ".join(f"lines {c.start_line + 1}-{c.end_line + 1} ({int(c.similarity * 100)}%)" for c in candidates[:4])
            raise OpError(f"ERR|{err_prefix}_AMBIGUOUS|{target}|matched {len(candidates)} fuzzy candidates at [{cand_locs}]")

        # Single dominant candidate: Confident Zone vs Resolver Zone
        unchanged = _same_content(want_raw, doc_lines[best.start_line : best.end_line + 1])
        if best.similarity >= CONFIDENT_THRESHOLD and unchanged:
            if pct < 100:
                ui.warn(f"Fuzzy match ({pct}% similarity) accepted for {target} at lines {best.start_line + 1}-{best.end_line + 1}")
                note = f" (fuzzy matched with {pct}% similarity)"
            else:
                note = " (matched ignoring non-standard symbols)"
            _verbose_note(f"Tier 7 (fuzzy confident {pct}%): matched {target} at lines {best.start_line + 1}-{best.end_line + 1}")
            return MatchResult(best.start, best.end, note, True, (best.start_line, best.end_line), similarity=best.similarity, candidates=candidates)

        else:
            # Resolver Zone: borderline score, or the content differs. Needs consent.
            _verbose_note(f"Tier 7 (fuzzy borderline {pct}%): candidate found at lines {best.start_line + 1}-{best.end_line + 1}")
            if FUZZY_RESOLVER is not None:
                ui.stop_searching()
                resolved = FUZZY_RESOLVER(target, needle, [best])
                if resolved is not None:
                    return resolved
                else:
                    raise OpError(f"ERR|{err_prefix}_FUZZY_REJECTED|{target} - rejected candidate at lines {best.start_line + 1}-{best.end_line + 1} ({pct}% similarity)")
            elif FUZZY_POLICY == "auto":
                ui.warn(f"🛡️ Borderline fuzzy match ({pct}% similarity) auto-accepted for {target} at lines {best.start_line + 1}-{best.end_line + 1}")
                note = f" (auto-accepted borderline fuzzy match with {pct}% similarity)"
                return MatchResult(best.start, best.end, note, True, (best.start_line, best.end_line), similarity=best.similarity, candidates=candidates)
            else:
                # Strict / Non-interactive: provide clear diagnostic guidance
                if best.similarity >= CONFIDENT_THRESHOLD:
                    why = "but its content differs from SEARCH"
                else:
                    why = f"below {int(CONFIDENT_THRESHOLD * 100)}% threshold"
                actual = "\n".join(doc_lines[best.start_line : best.end_line + 1])
                raise OpError(
                    f"ERR|{err_prefix}_NOT_FOUND|{target} (candidate found at lines {best.start_line + 1}-{best.end_line + 1} with {pct}% similarity, {why})."
                    f"\n----- current lines {best.start_line + 1}-{best.end_line + 1}, copy exactly into {err_prefix} -----\n"
                    f"{actual}\n----- end of current lines -----"
                )

    _verbose_note(f"Tier 7 (fuzzy): no match in {target}")

    # ---- Diagnostic failure ----
    diagnostic = _find_closest_match(doc, needle)
    first = next((ln.strip() for ln in needle.split("\n") if ln.strip()), "")
    preview = first if len(first) <= 60 else first[:57] + "..."
    hint = _long_block_hint(doc_lines, want_raw, target)
    raise OpError(f"ERR|{err_prefix}_NOT_FOUND|{target} (first line: {preview!r}){hint}{diagnostic}")


def _adjust_indentation(doc: str, line_range: tuple[int, int], search_text: str, replace_text: str, newline: str) -> str:
    """Preserves destination file indentation when replacement block was written with shifted indentation."""
    doc_lines = doc.split("\n")
    if not doc_lines or line_range[0] < 0 or line_range[0] >= len(doc_lines):
        return replace_text
    first_doc_line = doc_lines[line_range[0]]
    doc_indent = _get_leading_indent(first_doc_line)

    search_lines = [ln for ln in search_text.split("\n") if ln.strip()]
    replace_lines = replace_text.split(newline)
    if not search_lines or not [ln for ln in replace_lines if ln.strip()]:
        return replace_text

    search_indent = _get_leading_indent(search_lines[0])
    first_replace_line = next((ln for ln in replace_lines if ln.strip()), "")
    replace_indent = _get_leading_indent(first_replace_line)

    if search_indent == replace_indent and search_indent != doc_indent:
        adjusted = []
        for ln in replace_lines:
            if not ln.strip():
                adjusted.append(ln)
            elif ln.startswith(search_indent):
                adjusted.append(doc_indent + ln[len(search_indent) :])
            else:
                adjusted.append(doc_indent + ln.lstrip(" \t"))
        return newline.join(adjusted)

    return replace_text


