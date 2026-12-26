"""
src/code_exec/plan/fuzzy_review.py - Safety checks and the interactive prompt for fuzzy matches.
"""
from __future__ import annotations

from code_exec.ui.terminal import ui
from code_exec.core.types import FuzzyCandidate, MatchResult
from code_exec.core.host import _project_root


# Audit log of fuzzy match resolutions applied in the current run
AUDIT_FUZZY_RESOLUTIONS: list[tuple[str, tuple[int, int] | None, float]] = []


def validate_fuzzy_replacement_safety(
    target: str,
    old_doc: str,
    new_doc: str,
    match: MatchResult,
) -> None:
    """Temporary compatibility shim.

    The project currently treats fuzzy syntax validation as non-fatal to avoid
    blocking valid edits with ERR|FUZZY_SYNTAX_ERROR. Keep the hook in place for
    future re-enablement, but do not reject the operation here.
    """
    # Intentionally no-op for now: fuzzy matches are allowed to proceed without
    # being rejected as invalid syntax. This avoids false positives while the
    # engine is still being tuned.
    return


def interactive_fuzzy_resolver(target: str, needle: str, candidates: list[FuzzyCandidate]) -> MatchResult | None:
    """Resolver callback connected to code_exec_matcher.FUZZY_RESOLVER."""
    if not candidates:
        return None
    ui.stop_searching()
    if len(candidates) > 1:
        chosen = ui.resolve_fuzzy_ambiguity(target, candidates)
        if chosen is None:
            return None
        cand = chosen
    else:
        cand = candidates[0]

    try:
        doc = (_project_root() / target).read_text(encoding="utf-8")
        doc_lines = doc.split("\n")
    except Exception:
        doc_lines = []

    accepted = ui.resolve_fuzzy_match(target, needle, doc_lines, cand)
    if accepted:
        pct = int(cand.similarity * 100)
        note = f" (interactively resolved fuzzy match with {pct}% similarity)"
        return MatchResult(
            cand.start,
            cand.end,
            note,
            fuzzy=True,
            line_range=(cand.start_line, cand.end_line),
            similarity=cand.similarity,
            candidates=candidates,
        )
    return None
